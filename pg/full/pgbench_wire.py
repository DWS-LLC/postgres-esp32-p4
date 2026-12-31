"""Run stock pgbench over private Unix sockets against the signed P4 worker.

Only the two fixed scripts below are supported. The host terminates the frontend
protocol. Every statement, including BEGIN and COMMIT, executes on the board.
"""

import argparse
import asyncio
import json
import os
import re
import struct
import tempfile
import time
from pathlib import Path

import cluster as c
from battery import DDL, TABLES
import p4limits as L
from capacity import close_clients, preflight
from client import Client
from sustain import sample
from verify import BOARDS, OUT, ROOT, VERSION, hardware_lock, live, require

PG = ROOT / ".pg/native/pgsql"
ACCOUNTS = 16000  # Keep room for the entire mixed history and transient WAL.
CLIENTS = 100
# The operations and order follow src/bin/pgbench/pgbench.c (PostgreSQL 16.13,
# see pg/COPYRIGHT). Only the random key ranges and fixed branch differ.
READ = "SELECT abalance FROM pgbench_accounts WHERE aid = :aid"
MIXED = [
    "BEGIN",
    "UPDATE pgbench_accounts SET abalance = abalance + :delta WHERE aid = :aid",
    READ,
    "UPDATE pgbench_tellers SET tbalance = tbalance + :delta WHERE tid = :tid",
    "UPDATE pgbench_branches SET bbalance = bbalance + :delta WHERE bid = 1",
    "INSERT INTO pgbench_history (tid, bid, aid, delta, mtime) VALUES (:tid, 1, :aid, :delta, CURRENT_TIMESTAMP)",
    "COMMIT",
]
RANGES = {"aid": (1, ACCOUNTS), "tid": (1, 10), "delta": (-5000, 5000)}


def script(mixed):
    variables = ["aid", "tid", "delta"] if mixed else ["aid"]
    return "".join(
        f"\\set {k} random({RANGES[k][0]}, {RANGES[k][1]})\n" for k in variables
    ) + "".join(s + ";\n" for s in (MIXED if mixed else [READ]))


def validate(sql, template, values):
    pattern = re.sub(r":(\w+)", r"(?P<\1>-?[0-9]+)", re.escape(template))
    match = re.fullmatch(pattern, sql)
    require(match, "unexpected pgbench statement")
    for key, raw in match.groupdict().items():
        lo, hi = RANGES[key]
        value = int(raw)
        require(lo <= value <= hi and values.setdefault(key, value) == value, "bad parameter")


def packet(tag, body):
    return tag + struct.pack("!I", len(body) + 4) + body


def ready(in_tx):
    return packet(b"Z", b"T" if in_tx else b"I")


async def payload(reader):
    (size,) = struct.unpack("!I", await reader.readexactly(4))
    require(4 <= size <= 2048, "invalid frontend length")
    return await reader.readexactly(size - 4)


def response(result):
    tag = result["command"]
    data = b""
    if tag == "SELECT":
        value = str(result["rows"][0][0]).encode("ascii")
        desc = b"\0\1abalance\0" + struct.pack("!IhIhih", 0, 0, 23, 4, -1, 0)
        data = packet(b"T", desc) + packet(b"D", b"\0\1" + struct.pack("!I", len(value)) + value)
        tag = "SELECT 1"
    elif tag in ("UPDATE", "INSERT"):
        require(result["affected"] == 1, "expected one changed row")
        tag = "UPDATE 1" if tag == "UPDATE" else "INSERT 0 1"
    return data + packet(b"C", tag.encode("ascii") + b"\0")


class Bridge:
    def __init__(self, client, mixed, progress):
        self.client = client
        self.mixed = mixed
        self.progress = progress
        self.queue = asyncio.Queue()
        self.transaction = asyncio.Lock()
        self.verified = self.delta = self.batches = self.accounts = 0
        self.balance = [0] * (ACCOUNTS + 1)
        self.errors = []
        self.connected = self.peak = 0

    async def dispatch(self):
        while True:
            group = [await self.queue.get()]
            # Accept the next wave of client requests while the P4 executes.
            # No SQL rewriting or use of saved plans.
            if not self.mixed:
                await asyncio.sleep(0.001)
            while not self.queue.empty() and len(group) < min(CLIENTS, L.BATCH_COUNT):
                group.append(self.queue.get_nowait())
            try:
                answers = await asyncio.to_thread(self.client.batch, [q for q, _ in group])
                require(len(answers) == len(group), "lost SQL response")
                self.batches += 1
                self.progress()
                for (_, waiter), answer in zip(group, answers, strict=True):
                    waiter.set_result(answer)
            except Exception as exc:
                self.errors.append(str(exc))
                for _, waiter in group:
                    if not waiter.done():
                        waiter.set_exception(exc)

    async def serve(self, reader, writer):
        locked = False
        at = 0
        values = {}
        self.connected += 1
        self.peak = max(self.peak, self.connected)
        try:
            require((await payload(reader))[:4] == b"\0\3\0\0", "expected protocol 3")
            writer.write(
                packet(b"R", bytes(4))
                + packet(b"S", b"server_version\x0016.13\0")
                + packet(b"S", b"client_encoding\0SQL_ASCII\0")
                + ready(False)
            )
            await writer.drain()
            while True:
                tag = await reader.readexactly(1)
                data = await payload(reader)
                if tag == b"X":
                    require(not locked, "client left open transaction")
                    return
                require(tag == b"Q" and data.endswith(b"\0"), "simple queries only")
                sql = data[:-1].decode("ascii").strip().removesuffix(";")
                template = MIXED[at] if self.mixed else READ
                validate(sql, template, values)
                if self.mixed and not locked:
                    await self.transaction.acquire()
                    locked = True
                require(not self.errors, "stopping after first error")
                waiter = asyncio.get_running_loop().create_future()
                self.queue.put_nowait((sql, waiter))
                result = await waiter
                require(result["command"] == template.split()[0], "command mismatch")
                if template == READ:
                    aid = values["aid"]
                    expected = self.balance[aid] + values["delta"] if self.mixed else aid
                    require(result["rows"] == [[expected]], "incorrect account balance")
                if self.mixed:
                    at = (at + 1) % len(MIXED)
                    if not at:
                        self.balance[values["aid"]] += values["delta"]
                        self.delta += values["delta"]
                        self.accounts += values["aid"]
                        locked = False
                        self.transaction.release()
                if not at:
                    self.verified += 1
                    values.clear()
                writer.write(response(result) + ready(locked))
                await writer.drain()
        except Exception as exc:
            self.errors.append(str(exc))
        finally:
            if locked:
                self.transaction.release()
            self.connected -= 1
            writer.close()


async def trial(bridge, seconds):
    with tempfile.TemporaryDirectory(prefix="p4bench-", dir="/tmp") as tmp:
        Path(tmp, "work.sql").write_text(script(bridge.mixed))
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env.update(
            PGHOST=tmp,
            PGPORT="5432",
            PGDATABASE="postgres",
            PGSSLMODE="disable",
            PGGSSENCMODE="disable",
            LC_ALL="C",
            DYLD_LIBRARY_PATH=str(PG / "lib"),
            LD_LIBRARY_PATH=str(PG / "lib"),
        )
        server = await asyncio.start_unix_server(
            bridge.serve, str(Path(tmp, ".s.PGSQL.5432")), backlog=CLIENTS + 8
        )
        task = asyncio.create_task(bridge.dispatch())
        try:
            async with server:
                process = await asyncio.create_subprocess_exec(
                    PG / "bin/pgbench",
                    "-n",
                    "-M",
                    "simple",
                    "-j",
                    "2",
                    "-c",
                    str(CLIENTS),
                    "-T",
                    str(seconds),
                    "--random-seed=10901",
                    "-f",
                    "work.sql",
                    cwd=tmp,
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                try:
                    output, _ = await asyncio.wait_for(process.communicate(), seconds + 60)
                finally:
                    if process.returncode is None:
                        process.terminate()
                        await process.wait()
            text = output.decode()
            require(
                not bridge.errors and process.returncode == 0, str(bridge.errors[:2]) + text[:500]
            )
            require("number of failed transactions: 0" in text, text)
            require(bridge.peak == CLIENTS, "missing pgbench clients")
            tx = int(re.search(r"actually processed: (\d+)", text)[1])
            require(bridge.verified == tx and tx, "pgbench/board count mismatch")
            return {
                "duration_target_s": seconds,
                "clients": bridge.peak,
                "threads": 2,
                "transactions": tx,
                "verified": bridge.verified,
                "requests": bridge.batches,
                "failed": 0,
                "mean_ms": float(re.search(r"latency average = ([0-9.]+)", text)[1]),
                "tps": float(re.search(r"tps = ([0-9.]+)", text)[1]),
            }
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def measure(name, seconds):
    mixed = name == "B"
    boot = live(name)["boot_id"]
    client = Client(name, keep=True)
    q = client.query
    created = []
    samples = []
    last = 0
    started = time.monotonic()

    def progress():
        nonlocal last
        now = time.monotonic()
        if now - last >= 30:
            stats = sample(name, boot)
            samples.append(dict(seconds=now - started, pages=stats["pages"], die_c=stats["die_c"]))
            print(name, round(now - started, 1), "s", samples[-1], flush=True)
            last = now

    try:
        for table in TABLES:
            require(q(f"SELECT to_regclass('public.{table}')")["rows"] == [[None]], "table in use")
        for stmt in DDL[:6]:
            q(stmt)
            if stmt.startswith("CREATE TABLE"):
                created.append(stmt.split()[2])
        for start in range(1, ACCOUNTS + 1, 1000):
            result = q(
                f"INSERT INTO pgbench_accounts SELECT i,1,{'0' if mixed else 'i'},'' "
                f"FROM generate_series({start},{start + 999}) i"
            )
            require(result["affected"] == 1000, "incomplete data load")
            sample(name, boot)
        q(":checkpoint")
        plan = q("EXPLAIN (COSTS OFF) " + READ.replace(":aid", "42"))["rows"]
        require("Index Scan" in str(plan), "expected primary key lookup")
        print(name, "fixture ready", plan, flush=True)
        warm = Bridge(client, mixed, progress)
        warmup = asyncio.run(trial(warm, 2))
        bridge = Bridge(client, mixed, progress)
        bridge.balance = warm.balance
        started = time.monotonic()
        last = 0
        samples.clear()
        result = asyncio.run(trial(bridge, seconds))
        if mixed:
            expected = warm.delta + bridge.delta
            require(
                q("SELECT count(*),sum(delta),sum(aid) FROM pgbench_history")["rows"]
                == [[warm.verified + bridge.verified, expected, warm.accounts + bridge.accounts]],
                "history mismatch",
            )
            for table, column in [
                ("accounts", "abalance"),
                ("branches", "bbalance"),
                ("tellers", "tbalance"),
            ]:
                require(
                    q(f"SELECT sum({column}) FROM pgbench_{table}")["rows"] == [[expected]],
                    "ledger mismatch",
                )
        else:
            require(
                q("SELECT count(*),sum(abalance) FROM pgbench_accounts")["rows"]
                == [[ACCOUNTS, ACCOUNTS * (ACCOUNTS + 1) // 2]],
                "read fixture changed",
            )
        require(live(name)["boot_id"] == boot, "board reset")
        print(name, "PASS", result, flush=True)
        return dict(
            workload="mixed" if mixed else "read",
            warmup_tx=warmup["verified"],
            samples=samples,
            **result,
        )
    finally:
        client.close()
        try:
            if created and live(name)["boot_id"] == boot:
                q("ROLLBACK")
                for table in reversed(created):
                    q(f"DROP TABLE {table}")
                q(":checkpoint")
        finally:
            client.close()


def run(seconds):
    from concurrent.futures import ThreadPoolExecutor

    boot = {n: live(n)["boot_id"] for n in BOARDS}
    journal = c.load()
    try:
        preflight(boot, journal)
        close_clients()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(zip(BOARDS, pool.map(measure, BOARDS, [seconds] * len(BOARDS))))
        preflight(boot, journal)
        require(c.load() == journal, "managed journal changed")
        report = dict(version=VERSION, accounts=ACCOUNTS, nodes=results)
        (OUT / f"pgbench-{seconds}.json").write_text(json.dumps(report, indent=2) + "\n")
        print("PASS pgbench both boards, original boots and managed data verified")
    finally:
        close_clients()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, choices=range(1, 601), metavar="1..600", default=600)
    args = parser.parse_args()
    with hardware_lock():
        run(args.seconds)
