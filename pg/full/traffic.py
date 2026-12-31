"""Time two simultaneous streams of signed ordinary SQL with checked results."""

import argparse
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from contextlib import contextmanager

from client import Client
from p4limits import BATCH_COUNT
from verify import BOARDS, hardware_lock, cleanup_all, OUT, live, require


@contextmanager
def fixture():
    clients = {name: Client(name, keep=True) for name in BOARDS}
    boot = {name: live(name)["boot_id"] for name in BOARDS}
    created = []
    prepared = set()
    table = "traffic_" + secrets.token_hex(4)
    try:
        for name, client in clients.items():
            client.query(f"CREATE TABLE {table}(id int PRIMARY KEY,v int NOT NULL)")
            created.append(name)
            client.batch(
                [
                    f"INSERT INTO {table} SELECT i,i*i FROM generate_series(1,1000) i",
                    f"ANALYZE {table}",
                    f"PREPARE {table}(int) AS SELECT v FROM {table} WHERE id=$1",
                ]
            )
            prepared.add(name)
            require(client.query(f"EXECUTE {table}(73)")["rows"] == [[5329]], "warmup")
        yield clients, table
    finally:

        def cleanup(name):
            client = clients[name]
            try:
                client.close()
                if name in created:
                    require(live(name)["boot_id"] == boot[name], "reset")
                    client.query(f"DROP TABLE {table}")
                    if name in prepared:
                        client.query(f"DEALLOCATE {table}")
            finally:
                client.close()

        cleanup_all(clients, cleanup)
    for n in BOARDS:
        require(live(n)["boot_id"] == boot[n], "reset")


def run(long=False, sweep=False, *, seconds=None, save=True):
    workloads = [("separate", 1, 1), ("batch", 32, 1), ("set", 32, 32)]
    if long:
        workloads = [("batch", BATCH_COUNT, 1), ("scan", 6, 1000)]
    if sweep:
        workloads = [(f"points-{n}", n, 1) for n in [1, 2, 4, 8, 16, 32, 64, 96, BATCH_COUNT]]
    if seconds is None:
        seconds = 30 if long else 3
    results = []
    with fixture() as (clients, table):
        with ThreadPoolExecutor(max_workers=2) as workers:
            for label, width, per_query in workloads:
                gate = Barrier(2, timeout=10)

                def stream(name, width=width, per_query=per_query, gate=gate):
                    c = clients[name]
                    tx = 0
                    gate.wait()
                    start = time.monotonic_ns()
                    while time.monotonic_ns() - start < seconds * 1000000000:
                        statements = []
                        expected = []
                        for i in range(width):
                            if per_query == 1000:
                                statements.append(f"SELECT v FROM {table}")
                                expected.append([[v * v] for v in range(1, 1001)])
                                continue
                            ids = [
                                1 + ((tx + i) * per_query + j) * 173 % 1000
                                for j in range(per_query)
                            ]
                            if per_query == 1:
                                statements.append(f"EXECUTE {table}({ids[0]})")
                            else:
                                clause = ",".join(map(str, ids))
                                statements.append(
                                    f"SELECT v FROM {table} WHERE id IN ({clause}) ORDER BY id"
                                )
                            expected.append([[v * v] for v in sorted(ids)])
                        got = [c.query(statements[0])] if width == 1 else c.batch(statements)
                        rows = [x["rows"] for x in got]
                        if per_query == 1000:
                            # Full scans have no SQL ordering guarantee.
                            for values in rows:
                                values.sort()
                        require(rows == expected, "result mismatch")
                        tx += width
                    return {"tx": tx, "begin": start, "end": time.monotonic_ns()}

                nodes = dict(zip(BOARDS, workers.map(stream, BOARDS)))
                total = sum(row["tx"] for row in nodes.values())
                duration = (
                    max(row["end"] for row in nodes.values())
                    - min(row["begin"] for row in nodes.values())
                ) / 1e9
                results.append(
                    {
                        "type": label,
                        "queries": width,
                        "rows_per_query": per_query,
                        "nodes": nodes,
                        "seconds": duration,
                        "tx": total,
                        "tps": total / duration,
                        "rows_s": total * per_query / duration,
                    }
                )
                print(
                    label,
                    total,
                    "transactions",
                    round(duration, 3),
                    "seconds",
                    round(total / duration, 2),
                    "TPS",
                    round(total * per_query / duration, 2),
                    "verified rows/s",
                    flush=True,
                )
    path = OUT / ("sweep.json" if sweep else "traffic-long.json" if long else "traffic.json")
    if save:
        path.write_text(json.dumps(results, indent=2))
    print("PASS verified signed SQL streams")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--long", action="store_true", help="30 seconds each of point batches and full scans"
    )
    parser.add_argument("--sweep", action="store_true", help="1 to 128 statements per signature")
    args = parser.parse_args()
    with hardware_lock():
        run(**vars(args))
