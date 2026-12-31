"""One-client PostgreSQL performance battery for signed standalone P4 builds."""

import argparse
import json
import statistics
import time
from pathlib import Path

import p4limits as L
from verify import BOARDS, hardware_lock, OUT, live, p4, require

DDL = Path(__file__).with_name("bench.sql").read_text().splitlines()
TABLES = ["pgbench_history", "pgbench_accounts", "pgbench_branches", "pgbench_tellers"]
MODES = [
    ("fixed", 1),
    ("select-only", 1),
    ("select-only", 16),
    ("simple-update", 1),
    ("tpcb-like", 1),
]


def step(x):
    x ^= (x << 13) & 0xFFFFFFFF
    x ^= x >> 17
    return (x ^ ((x << 5) & 0xFFFFFFFF)) & 0xFFFFFFFF


class Model:
    def __init__(self):
        self.account = [0] * 1001
        self.teller = [0] * 11
        self.history = []

    def verify(self, r, mode, seed, batch):
        n = r["transactions"]
        require(n > 0 and r["workload"] == mode and r["operations"] == n * batch, "wrong workload")
        checksum = 0
        for _ in range(n * batch):
            seed = step(seed)
            aid = 1 + seed % 1000
            seed = step(seed)
            delta = seed % 10001 - 5000
            seed = step(seed)
            tid = 1 + seed % 10
            if mode in ("simple-update", "tpcb-like"):
                self.account[aid] += delta
                self.history.append((aid, tid, delta))
            if mode == "tpcb-like":
                self.teller[tid] += delta
            checksum += 42 if mode == "fixed" else self.account[aid]
        require(
            r["seed"] == seed and r["sum"] == checksum, f"wrong checksum {r} expected {checksum}"
        )
        return seed

    def check_data(self, q):
        actual = q("SELECT aid,abalance FROM pgbench_accounts ORDER BY aid")["rows"]
        require(actual == [[i, v] for i, v in enumerate(self.account) if i], "account mismatch")
        require(
            q("SELECT tbalance FROM pgbench_tellers ORDER BY tid")["rows"]
            == [[v] for v in self.teller[1:]],
            "tellers",
        )
        require(
            q("SELECT bbalance FROM pgbench_branches")["rows"] == [[sum(self.teller)]], "branches"
        )
        hist = q("SELECT count(*),sum(delta),sum(aid),sum(tid) FROM pgbench_history")["rows"]
        require(
            hist
            == [
                [
                    len(self.history),
                    sum(h[2] for h in self.history),
                    sum(h[0] for h in self.history),
                    sum(h[1] for h in self.history),
                ]
            ],
            "history mismatch",
        )
        return hist[0]


def run(name, seconds):
    before = live(name)
    host = BOARDS[name][0]

    def q(statement):
        return p4.query(host, statement, mac=BOARDS[name][1])

    def check():
        b = live(name)
        require(
            b["boot_id"] == before["boot_id"]
            and b["pg"]["pages"] < 3200
            and b["psram_heap"]["free"] > 900000
            and b["internal_heap"]["free"] > 60000,
            "resource guard",
        )
        return b

    model = Model()
    report = {"board": name, "before": before, "runs": []}
    for table in TABLES:
        require(
            q(f"SELECT to_regclass('public.{table}')")["rows"] == [[None]], "existing pgbench table"
        )
    created = []
    try:
        for statement in DDL:
            q(statement)
            if statement.startswith("CREATE TABLE"):
                created.append(statement.split()[2])
        print(name, "setup", check()["pg"], flush=True)
        plan = q("EXPLAIN (COSTS OFF) SELECT abalance FROM pgbench_accounts WHERE aid=42")["rows"]
        require("Index Scan" in str(plan), plan)
        report["plan"] = plan
        q("PREPARE bench_point(int) AS SELECT abalance FROM pgbench_accounts WHERE aid=$1")
        report["http"] = {}
        for label, stmt in [
            ("simple", "SELECT abalance FROM pgbench_accounts WHERE aid=42"),
            ("prepared", "EXECUTE bench_point(42)"),
        ]:
            wall, worker = [], []
            for i in range(13):
                start = time.perf_counter_ns()
                require(q(stmt)["rows"] == [[0]], "point read")
                wall.append((time.perf_counter_ns() - start) // 1000)
                worker.append(check()["pg"]["last_us"])
            report["http"][label] = {"wall": wall[1:], "worker": worker[1:]}
            print(
                name,
                label,
                "signed median us",
                statistics.median(wall[1:]),
                "worker",
                statistics.median(worker[1:]),
                flush=True,
            )
        q("DEALLOCATE bench_point")
        seed = 10101
        for mode, batch in MODES:
            # Reads have no side effects. Warm writes are part of the checked ledger.
            warm = q(f":bench {mode} 2 {seed} {batch}")
            seed = model.verify(warm, mode, seed, batch)
            chunks = []
            total = tx = 0
            cap = L.BENCH_WRITE if mode in ("simple-update", "tpcb-like") else L.BENCH_READ
            while total < seconds * 1000000 or len(chunks) < 3:
                check()
                start = time.perf_counter_ns()
                r = q(f":bench {mode} {cap} {seed} {batch}")
                r["wall_us"] = (time.perf_counter_ns() - start) // 1000
                seed = model.verify(r, mode, seed, batch)
                tx += r["transactions"]
                total += r["us"]
                chunks.append(r)
            tps = tx * 1000000 / total
            report["runs"].append(
                {
                    "mode": mode,
                    "batch": batch,
                    "tps": tps,
                    "ops_s": tps * batch,
                    "signed_tps": tx * 1000000 / sum(r["wall_us"] for r in chunks),
                    "tx": tx,
                    "us": total,
                    "chunks": chunks,
                }
            )
            print(
                name,
                mode,
                batch,
                tx,
                "tx",
                total,
                "us",
                round(tps, 2),
                "TPS",
                round(tps * batch, 2),
                "ops/s",
                flush=True,
            )
        report["history"] = model.check_data(q)
        report["tested"] = check()
        print(
            name,
            "verified",
            report["history"],
            "pages",
            report["tested"]["pg"]["pages"],
            flush=True,
        )
    finally:
        if live(name)["boot_id"] == before["boot_id"]:
            for table in reversed(created):
                q("DROP TABLE " + table)
    report["after"] = check()
    (OUT / (name + "-battery.json")).write_text(json.dumps(report, indent=2))
    print("PASS", name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("board", choices=list(BOARDS))
    ap.add_argument("--seconds", type=int, choices=range(1, 11), default=3)
    args = ap.parse_args()
    with hardware_lock():
        run(args.board, args.seconds)
