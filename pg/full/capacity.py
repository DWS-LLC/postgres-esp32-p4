"""Measure the physical P4 pair. Only disposable tables and signed requests."""

import argparse
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Barrier

import cluster as c
import p4limits as L
import stream
from client import Client
from sustain import sample
from verify import BOARDS, OUT, VERSION, hardware_lock, live, require


def percentile(values, fraction):
    return sorted(values)[ceil(len(values) * fraction) - 1]


def preflight(boot, journal):
    for name in BOARDS:
        sample(name, boot[name])
        c.check(name, journal)
        require(not c.sql(name, "SELECT gid FROM pg_prepared_xacts"), "outstanding transaction")


def close_clients():
    for client in c.clients.values():
        if client:
            client.close()
    c.clients.clear()


def stream_trials(seconds, rounds):
    modes = ["fast", "reconnect", "openssl"]
    results = []
    for i in range(rounds):
        for mode in modes[i % 3 :] + modes[: i % 3]:
            close_clients()
            for name in BOARDS:
                c.clients[name] = None if mode == "openssl" else Client(name, keep=mode == "fast")
            before = set(c.JOURNAL.parent.glob("stream_*.json"))
            (result,) = stream.run(seconds, [32], save=False)
            require(set(result["client"].values()) == {mode}, "unexpected transport")
            require(set(c.JOURNAL.parent.glob("stream_*.json")) == before, "leaked decision")
            results.append(
                {
                    "client": mode,
                    "round": i + 1,
                    "tx": result["tx"],
                    "seconds": result["seconds"],
                    "tps": result["tps"],
                    "median_ms": statistics.median(result["latencies"]) * 1000,
                    "p95_ms": percentile(result["latencies"], 0.95) * 1000,
                }
            )
    for mode in modes:
        group = [r for r in results if r["client"] == mode]
        total = sum(r["tx"] for r in group) / sum(r["seconds"] for r in group)
        print(mode, round(total, 3), "commits/s", flush=True)
    return results


# The pinned IDF's HTTPD_DEFAULT_CONFIG allows seven user sockets. The
# firmware enables least-recently-used eviction. Probe one beyond, once.
HTTP_SLOTS = 7


def check_socket_limit(name, boot):
    import select
    import socket

    sample(name, boot)
    clients = [Client(name, keep=True) for _ in range(HTTP_SLOTS + 1)]
    try:
        sockets = []
        for client in clients:
            status = json.loads(client.request("/status"))
            require(status["boot_id"] == boot and status["mac"] == client.mac, "identity changed")
            sock = client.conn.sock
            require(sock is not None, "server did not keep the connection open")
            sockets.append(sock)
            if len(sockets) == HTTP_SLOTS:
                require(not select.select(sockets, [], [], 0.1)[0], "early socket eviction")
        ended = select.select(sockets, [], [], 1)[0]
        require(len(ended) == 1 and sockets[-1] not in ended, "unexpected HTTP limit")
        try:
            require(ended[0].recv(1, socket.MSG_PEEK) == b"", "unexpected HTTP data")
        except ConnectionResetError:
            pass
        return {"open": len(sockets) - len(ended), "evicted_position": sockets.index(ended[0]) + 1}
    finally:
        for client in clients:
            client.close()


def read_one(client, value):
    require(client.query(f"SELECT {value}")["rows"] == [[value]], "wrong SQL reply")


def serialized(name, count, seconds, gate):
    # Distinct live keep-alive connections taking turns under one coordinator.
    # Only one request can consume the current challenge.
    clients = [Client(name, keep=True) for _ in range(count)]
    try:
        nonce = None
        for i, client in enumerate(clients):
            client.next_nonce = nonce
            read_one(client, i)
            nonce = client.next_nonce
        sockets = [client.conn.sock for client in clients]
        require(None not in sockets and len(set(sockets)) == count, "not distinct sockets")
        gate.wait()
        start = time.monotonic()
        latency = []
        while time.monotonic() - start < seconds:
            i = len(latency) % count
            client = clients[i]
            client.next_nonce = nonce
            begin = time.monotonic()
            read_one(client, len(latency))
            latency.append((time.monotonic() - begin) * 1000)
            nonce = client.next_nonce
            require(client.conn.sock is sockets[i], "server dropped a connection")
        return start, time.monotonic(), latency, 0
    finally:
        for client in clients:
            client.close()


def independent(name, index, seconds, gate):
    # Independent clients fetch their own challenge on every attempt. No
    # mutation, retry or counting a rejected signature as completed work.
    client = Client(name, keep=True)
    try:
        gate.wait()
        start = time.monotonic()
        latency = []
        conflicts = 0
        while time.monotonic() - start < seconds:
            begin = time.monotonic()
            client.next_nonce = None
            try:
                read_one(client, index * 1000000 + len(latency) + conflicts)
            except RuntimeError as exc:
                if not str(exc).startswith("HTTP 403 Invalid signature"):
                    raise
                conflicts += 1
            else:
                latency.append((time.monotonic() - begin) * 1000)
        return start, time.monotonic(), latency, conflicts
    finally:
        client.close()


def client_trials(boot, seconds):
    limits = {n: check_socket_limit(n, boot[n]) for n in BOARDS}
    print("HTTP limit", limits, flush=True)
    results = []
    for mode in ("serialized", "independent"):
        for count in (1, 2, 4, HTTP_SLOTS):
            for n in BOARDS:
                sample(n, boot[n])
            threads = count if mode == "independent" else 1
            gate = Barrier(len(BOARDS) * threads, timeout=15)
            with ThreadPoolExecutor(max_workers=gate.parties) as pool:
                jobs = {
                    n: [
                        pool.submit(independent, n, i, seconds, gate)
                        if mode == "independent"
                        else pool.submit(serialized, n, count, seconds, gate)
                        for i in range(threads)
                    ]
                    for n in BOARDS
                }
                runs = {n: [job.result() for job in jobs[n]] for n in BOARDS}
            nodes = {}
            for n, group in runs.items():
                sample(n, boot[n])
                ok = [ms for _, _, latencies, _ in group for ms in latencies]
                require(ok, "no successful reads")
                nodes[n] = {
                    "verified": len(ok),
                    "rejected": sum(r[3] for r in group),
                    "seconds": max(r[1] for r in group) - min(r[0] for r in group),
                    "p95_ms": percentile(ok, 0.95),
                }
            flat = [r for group in runs.values() for r in group]
            elapsed = max(r[1] for r in flat) - min(r[0] for r in flat)
            good = sum(r["verified"] for r in nodes.values())
            denied = sum(r["rejected"] for r in nodes.values())
            results.append(
                dict(
                    mode=mode,
                    clients_per_board=count,
                    nodes=nodes,
                    seconds=elapsed,
                    verified_s=good / elapsed,
                    rejected=denied,
                )
            )
            print(
                mode,
                count,
                "per board",
                good,
                "verified",
                denied,
                "rejected",
                round(good / elapsed, 2),
                "reads/s",
                flush=True,
            )
    return {"sockets": limits, "runs": results}


async def queued_reads(client, table, count, seconds, gate):
    """One outstanding lookup per host task, served FIFO on one board connection."""
    import asyncio
    from collections import deque

    loop = asyncio.get_running_loop()
    queue = deque()
    samples = []
    completed = [0] * count

    async def reader(index):
        while time.monotonic() - start < seconds:
            key = 1 + (index * 173 + completed[index] * 71) % 1000
            wait = loop.create_future()
            begin = time.monotonic()
            queue.append((key, wait))
            rows = await wait
            require(rows == [[key * key]], "queued reply delivered to wrong reader")
            samples.append((time.monotonic() - begin) * 1000)
            completed[index] += 1

    async with asyncio.TaskGroup() as tasks:
        for i in range(count):
            tasks.create_task(reader(i))
        gate.wait()
        start = time.monotonic()
        while True:
            # All readers with a completed answer run before the next dispatch.
            await asyncio.sleep(0)
            if not queue:
                break
            group = [queue.popleft() for _ in range(min(L.BATCH_COUNT, len(queue)))]
            results = client.batch([f"EXECUTE {table}({key})" for key, _ in group])
            for (_, waiter), result in zip(group, results, strict=True):
                waiter.set_result(result["rows"])
    end = time.monotonic()
    require(min(completed) > 0 and max(completed) - min(completed) <= 1, "unfair queue")
    return start, end, samples, min(completed)


def queue_trials(boot, seconds):
    import asyncio
    import traffic

    rows = []
    with traffic.fixture() as (clients, table), ThreadPoolExecutor(max_workers=len(BOARDS)) as pool:
        for count in (1, 8, 32, 64, 128, 256, 512, 1024):
            gate = Barrier(len(BOARDS), timeout=10)
            jobs = [
                pool.submit(asyncio.run, queued_reads(clients[n], table, count, seconds, gate))
                for n in BOARDS
            ]
            runs = [job.result() for job in jobs]
            elapsed = max(r[1] for r in runs) - min(r[0] for r in runs)
            times = [ms for r in runs for ms in r[2]]
            for name in BOARDS:
                sample(name, boot[name])
            rows.append(
                {
                    "tasks_per_board": count,
                    "verified": len(times),
                    "seconds": elapsed,
                    "reads_s": len(times) / elapsed,
                    "p50_ms": statistics.median(times),
                    "p95_ms": percentile(times, 0.95),
                    "min_reads_per_task": min(r[3] for r in runs),
                }
            )
            print(
                count,
                "tasks/board",
                round(rows[-1]["reads_s"], 2),
                "reads/s",
                round(rows[-1]["p95_ms"], 2),
                "ms p95 including queue",
                flush=True,
            )
    return rows


def throughput(boot, seconds):
    import sustain
    import traffic
    from battery import MODES

    engine = []
    for mode, width in [*MODES, ("fixed", 16)]:
        nodes = sustain.run(mode, seconds, list(BOARDS), batch=width, save=False)
        elapsed = max(r["end"] for r in nodes.values()) - min(r["start"] for r in nodes.values())
        total = sum(r["tx"] for r in nodes.values())
        row = {
            "mode": mode,
            "operations_per_tx": width,
            "tx": total,
            "seconds": elapsed,
            "wall_tps": total / elapsed,
            "operations_s": width * total / elapsed,
            "nodes": {
                n: {
                    "transactions": r["tx"],
                    "worker_tps": r["local_tps"],
                    "wall_tps": r["wall_tps"],
                    "worker_us": sum(p[2] for p in r["chunks"]),
                    "best_chunk_tps": max(p[1] * 1e6 / p[2] for p in r["chunks"]),
                }
                for n, r in nodes.items()
            },
        }
        engine.append(row)
        print(
            mode,
            width,
            "operations/tx",
            round(row["operations_s"], 2),
            "pair operations/s",
            flush=True,
        )
        for name in BOARDS:
            sample(name, boot[name])
    wire = traffic.run(long=True, seconds=seconds, save=False)
    for row in wire:
        for node in row["nodes"].values():
            node["seconds"] = (node.pop("end") - node.pop("begin")) / 1e9
    return {"engine": engine, "wire": wire}


def replication(seconds):
    sizes = [1, 32, 128, 256, 512, 1024, 1536, 2048, 2560]
    # At most 12 bytes per [id,generation] with a four-digit generation.
    require(max(sizes) * 12 + 256 <= L.SQL_REPLY_BYTES, "replica read exceeds reply budget")
    results = stream.run(seconds, sizes, save=False)
    return [
        {k: r[k] for k in ("rows", "tx", "seconds", "tps", "rows_s", "client")} for r in results
    ]


def run(test, seconds, rounds):
    boot = {n: live(n)["boot_id"] for n in BOARDS}
    journal = c.load()
    try:
        preflight(boot, journal)
        close_clients()
        if test == "stream":
            result = stream_trials(seconds, rounds)
        elif test == "clients":
            result = client_trials(boot, seconds)
        elif test == "queue":
            result = queue_trials(boot, seconds)
        elif test == "throughput":
            result = throughput(boot, seconds)
        elif test == "replication":
            result = replication(seconds)
        close_clients()
        preflight(boot, journal)
        require(c.load() == journal, "managed history changed")
    finally:
        close_clients()
    report = dict(version=VERSION, test=test, target_seconds=seconds, results=result)
    (OUT / f"capacity-{test}.json").write_text(json.dumps(report, indent=2) + "\n")
    print("PASS", test, "both boards, same boots, journal reconciled", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("test", choices=["stream", "clients", "queue", "throughput", "replication"])
    parser.add_argument("--seconds", type=int, choices=range(1, 121), metavar="1..120", default=5)
    parser.add_argument("--rounds", type=int, choices=range(1, 10), default=3)
    args = parser.parse_args()
    with hardware_lock():
        run(**vars(args))
