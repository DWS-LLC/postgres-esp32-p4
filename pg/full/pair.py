"""Concurrent independent P4 workloads. Includes signed round trips in wall TPS."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import p4limits as L
from verify import cleanup_all, hardware_lock
from battery import BOARDS, DDL, OUT, TABLES, Model, live, p4, require


def run():
    starts = {name: live(name)["boot_id"] for name in BOARDS}
    created = {name: [] for name in BOARDS}
    models = {name: Model() for name in BOARDS}
    seeds = {"A": 2401, "B": 8056}
    results = []

    def q(name, stmt):
        return p4.query(BOARDS[name][0], stmt, mac=BOARDS[name][1])

    def healthy(name):
        b = live(name)
        require(
            b["boot_id"] == starts[name]
            and b["pg"]["pages"] < 3200
            and b["psram_heap"]["free"] > 900000,
            "reset or memory guard",
        )

    try:
        for name in BOARDS:
            for table in TABLES:
                require(
                    q(name, f"SELECT to_regclass('public.{table}')")["rows"] == [[None]],
                    "existing table",
                )
            for stmt in DDL:
                q(name, stmt)
                if stmt.startswith("CREATE TABLE"):
                    created[name].append(stmt.split()[2])
        with ThreadPoolExecutor(max_workers=2) as pool:
            for mode in ["individual", "select-only", "simple-update", "tpcb-like"]:
                gate = Barrier(2, timeout=10)

                def worker(name, mode=mode, gate=gate):
                    healthy(name)
                    gate.wait()
                    begin = time.monotonic_ns()
                    tx = 0
                    while time.monotonic_ns() - begin < 3000000000:
                        if mode == "individual":
                            require(
                                q(name, "SELECT abalance FROM pgbench_accounts WHERE aid=42")[
                                    "rows"
                                ]
                                == [[0]],
                                "read",
                            )
                            tx += 1
                        else:
                            cap = L.BENCH_READ if mode == "select-only" else L.BENCH_WRITE
                            r = q(name, f":bench {mode} {cap} {seeds[name]} 1")
                            seeds[name] = models[name].verify(r, mode, seeds[name], 1)
                            tx += r["transactions"]
                    return {"start_ns": begin, "end_ns": time.monotonic_ns(), "tx": tx}

                tests = dict(zip(BOARDS, pool.map(worker, BOARDS)))
                elapsed = (
                    max(v["end_ns"] for v in tests.values())
                    - min(v["start_ns"] for v in tests.values())
                ) / 1e9
                total = sum(v["tx"] for v in tests.values())
                results.append(
                    {"mode": mode, "nodes": tests, "seconds": elapsed, "wall_tps": total / elapsed}
                )
                print(
                    mode,
                    total,
                    round(elapsed, 3),
                    round(total / elapsed, 2),
                    "combined independent TPS",
                    flush=True,
                )
        for name in BOARDS:
            print(
                name,
                "verified",
                models[name].check_data(lambda stmt, name=name: q(name, stmt)),
                flush=True,
            )
            healthy(name)
    finally:

        def cleanup(name):
            require(live(name)["boot_id"] == starts[name], "reset")
            for table in reversed(created[name]):
                q(name, "DROP TABLE " + table)

        cleanup_all(BOARDS, cleanup)
    (OUT / "pair.json").write_text(json.dumps(results, indent=2))
    print("PASS both independent streams")


if __name__ == "__main__":
    with hardware_lock():
        run()
