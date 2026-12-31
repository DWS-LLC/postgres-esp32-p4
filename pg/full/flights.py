"""Load January 2013 NYC flights and compare P4 SQL results against native PostgreSQL."""

import argparse
import csv
import hashlib
import json
import os
import re
import secrets
import statistics
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext

import p4limits as L
from client import Client, batches
from sustain import sample
from verify import BOARDS, hardware_lock, OUT, ROOT, live, require

CACHE = ROOT / ".pg/flights"
URL = "https://vincentarelbundock.github.io/Rdatasets/csv/nycflights13/"
DIGEST = {
    "airlines": "5c9f0c947dca4a2b7e009c9dc86b96fc637e45bf39a034bffb413e84b98b08f6",
    "flights": "b791a2590c9167aa0bd3cb45af3f64101180878cf088c183eae4011e3a654f42",
}
FIELDS = ["rownames", "day", "carrier", "origin", "dest", "dep_delay", "arr_delay", "distance"]
SCHEMA = {
    "airlines": "carrier text PRIMARY KEY, name text NOT NULL",
    "flights": "id int PRIMARY KEY,day int,carrier text,origin text,dest text,dep_delay int,arr_delay int,distance int",
}
QUERIES = {
    "lookup": "SELECT id,origin,dest,carrier,arr_delay FROM flights WHERE id=42",
    "totals": "SELECT count(*),count(arr_delay),sum(distance),sum(arr_delay),count(*) FILTER (WHERE arr_delay>=60) FROM flights",
    "route": "SELECT count(*),count(arr_delay),max(arr_delay),sum(distance) FROM flights WHERE origin='JFK' AND dest='LAX'",
    "airlines": "SELECT a.name,count(*) AS n,count(f.arr_delay),sum(f.arr_delay) FROM flights f JOIN airlines a USING(carrier) GROUP BY a.name ORDER BY n DESC, a.name",
    "delays": "SELECT day,origin,count(*) AS n FROM flights WHERE arr_delay>=60 GROUP BY day,origin ORDER BY n DESC,day,origin LIMIT 5",
    "top": "SELECT id,day,origin,dest,arr_delay FROM flights WHERE arr_delay IS NOT NULL ORDER BY arr_delay DESC,id LIMIT 5",
}


def data():
    CACHE.mkdir(parents=True, exist_ok=True)
    tables = {}
    for name, digest in DIGEST.items():
        path = CACHE / (name + ".csv")
        if not path.exists():
            subprocess.run(
                ["curl", "-fLsS", "--retry", "2", URL + path.name, "-o", path], check=True
            )
        require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, "changed source " + name)
        with path.open() as f:
            reader = csv.DictReader(f)
            if name == "airlines":
                tables[name] = [(r["carrier"], r["name"]) for r in reader]
            else:

                def field(r, k):
                    if k in ("carrier", "origin", "dest"):
                        return r[k]
                    return int(r[k]) if r[k] else None

                tables[name] = [
                    tuple(field(r, k) for k in FIELDS)
                    for r in reader
                    if r["year"] == "2013" and r["month"] == "1"
                ]
    require(len(tables["airlines"]) == 16 and len(tables["flights"]) == 27004, "source row counts")
    return tables


def native(tables):
    pg = ROOT / ".pg/native/pgsql"
    with tempfile.TemporaryDirectory(prefix="flights-", dir="/tmp") as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env.update(
            DYLD_LIBRARY_PATH=str(pg / "lib"),
            LD_LIBRARY_PATH=str(pg / "lib"),
            PGHOST=tmp,
            PGDATABASE="postgres",
            LC_ALL="C",
        )

        def cmd(exe, *args, stdin=None):
            return subprocess.check_output(
                [pg / "bin" / exe, *args], text=True, input=stdin, cwd=tmp, env=env
            )

        def sql(query, stdin=None):
            return cmd("psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", query, stdin=stdin)

        cmd("initdb", "-D", "db", "-N", "--locale=C", "--no-instructions")
        cmd(
            "pg_ctl",
            "-D",
            "db",
            "-l",
            "db.log",
            "-o",
            f"-k {tmp} -c listen_addresses=''",
            "-w",
            "start",
        )
        try:
            for name, rows in tables.items():
                sql(f"CREATE TABLE {name} ({SCHEMA[name]})")
                body = "".join(
                    "\t".join(r"\N" if v is None else str(v) for v in row) + "\n" for row in rows
                )
                sql(f"COPY {name} FROM STDIN", body)

            def result(stmt):
                return [
                    [int(v) if re.fullmatch("-?[0-9]+", v) else v or None for v in line.split("|")]
                    for line in sql(stmt).splitlines()
                ]

            return {name: result(q) for name, q in QUERIES.items()}
        finally:
            cmd("pg_ctl", "-D", "db", "-w", "-m", "fast", "stop")


def literal(v):
    if v is None:
        return "NULL"
    if type(v) is int:
        return str(v)
    require(v.isascii() and v.isprintable() and "\\" not in v, "bad text")
    return "'" + v.replace("'", "''") + "'"


def inserts(table, rows):
    head = f"INSERT INTO {table} VALUES "
    stmt = head
    for row in rows:
        values = "(" + ",".join(map(literal, row)) + ")"
        if len(stmt) + 1 + len(values) > L.SQL_BYTES:
            yield stmt
            stmt = head
        stmt += ("," if stmt != head else "") + values
    if stmt != head:
        yield stmt


class Board:
    def __init__(self, n):
        self.name = n
        self.boot = live(n)["boot_id"]
        self.prefix = "nyc_" + secrets.token_hex(4) + "_"
        self.client = Client(n, keep=True)
        self.created = []

    def query(self, stmt):
        sql = re.sub(r"\b(flights|airlines)\b", lambda m: self.prefix + m[1], stmt)
        return self.client.query(sql)["rows"]

    def load(self, tables):
        n = self.name
        before = sample(n, self.boot)
        for name, ddl in SCHEMA.items():
            self.query(f"CREATE TABLE {name} ({ddl})")
            self.created.append(name)
        start = time.monotonic()
        for name, rows in tables.items():
            affected = 0
            for i, group in enumerate(batches(inserts(self.prefix + name, rows))):
                if i % 12 == 0:
                    sample(n, self.boot)
                replies = self.client.batch(group)
                require(len(replies) == len(group), "partial insert")
                affected += sum(r["affected"] for r in replies)
                if i % 40 == 0:
                    print(n, name, affected, flush=True)
            require(affected == len(rows), "row count")
        elapsed = time.monotonic() - start
        # The default statistics sample can include the entire month and
        # exhaust the worker's heap. Refresh the row estimate without sampling.
        self.query("VACUUM flights")
        self.query("ANALYZE airlines")
        plan = self.query("EXPLAIN (COSTS OFF) " + QUERIES["lookup"])
        require("Index Scan" in str(plan), plan)
        loaded = sample(n, self.boot)
        return {
            "flights": len(tables["flights"]),
            "seconds": elapsed,
            "pages_added": loaded["pages"] - before["pages"],
            "pages_loaded": loaded["pages"],
        }

    def measure(self, expected):
        times = {}
        for name, stmt in QUERIES.items():
            wall = []
            worker = []
            for _ in range(6):
                start = time.monotonic_ns()
                actual = self.query(stmt)
                wall.append((time.monotonic_ns() - start) / 1e6)
                require(actual == expected[name], f"mismatch {self.name} {name} {actual}")
                b = live(self.name)
                require(b["boot_id"] == self.boot, "reset")
                worker.append(b["pg"]["last_us"] / 1000)
            times[name] = {
                "worker_ms": statistics.median(worker[1:]),
                "wall_ms": statistics.median(wall[1:]),
            }
            print(self.name, name, times[name], flush=True)
        return times

    def close(self):
        self.client.close()
        try:
            require(live(self.name)["boot_id"] == self.boot, "reset")
            for table in reversed(self.created):
                self.query(f"DROP TABLE {table}")
            sample(self.name, self.boot)
        finally:
            self.client.close()


# Each shard must return ALL day/origin counts before we can select the global top five.
PARTIAL = dict(QUERIES, delays=QUERIES["delays"].split(" ORDER BY")[0])


def merge(name, partials):
    rows = [row for result in partials for row in result]
    if name == "lookup":
        return rows
    if name == "top":
        return sorted(rows, key=lambda r: (-r[4], r[0]))[:5]

    def combine(values, func=sum):
        present = [v for v in values if v is not None]
        return func(present) if present else None

    if name in ("totals", "route"):
        return [
            [
                combine(col, max if name == "route" and i == 2 else sum)
                for i, col in enumerate(zip(*rows, strict=True))
            ]
        ]
    keys = 1 if name == "airlines" else 2
    groups = {}
    for row in rows:
        groups.setdefault(tuple(row[:keys]), []).append(row[keys:])
    result = [
        [*key, *(combine(col) for col in zip(*values, strict=True))]
        for key, values in groups.items()
    ]
    result.sort(key=lambda row: (-row[keys], *row[:keys]))
    return result if name == "airlines" else result[:5]


def experiment(tables, expected, split):
    with ExitStack() as stack:
        boards = {}
        for n in BOARDS:
            boards[n] = Board(n)
            stack.callback(boards[n].close)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=2))

        def both(fn):
            jobs = {n: pool.submit(fn, b) for n, b in boards.items()}
            return {n: job.result() for n, job in jobs.items()}

        def load(b):
            if not split:
                return b.load(tables)
            rows = [r for r in tables["flights"] if r[0] % 2 == (b.name == "B")]
            return b.load(dict(tables, flights=rows))

        nodes = both(load)
        if not split:
            for n, times in both(lambda b: b.measure(expected)).items():
                nodes[n]["times"] = times
            return nodes

        times = {}
        for name, stmt in PARTIAL.items():
            wall = []
            for _ in range(6):
                start = time.monotonic_ns()
                partials = both(lambda b, stmt=stmt: b.query(stmt))
                actual = merge(name, partials.values())
                wall.append((time.monotonic_ns() - start) / 1e6)
                require(actual == expected[name], f"shard mismatch {name} {actual}")
            times[name] = statistics.median(wall[1:])
            print("split", name, times[name], flush=True)
        return {"loads": nodes, "queries": PARTIAL, "wall_ms": times}


def run(host_only):
    # Fail before downloading the fixture or building the native reference
    # when another operator already owns the board sessions.
    with nullcontext() if host_only else hardware_lock():
        run_test(host_only)


def run_test(host_only):
    tables = data()
    expected = native(tables)
    print("Native SQL", json.dumps(expected), flush=True)
    if host_only:
        return
    OUT.mkdir(parents=True, exist_ok=True)
    nodes = experiment(tables, expected, False)
    split = experiment(tables, expected, True)
    report = {
        "source": URL,
        "sha256": DIGEST,
        "queries": QUERIES,
        "rows": expected,
        "nodes": nodes,
        "split": split,
    }
    (OUT / "flights.json").write_text(json.dumps(report, indent=2) + "\n")
    print("PASS NYC flights", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-only", action="store_true")
    run(**vars(parser.parse_args()))
