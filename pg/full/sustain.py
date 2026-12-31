"""Wall-clock load, verified per chunk. Record the whole run including housekeeping."""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import p4limits as L
from battery import DDL, TABLES, Model
from client import Client
from verify import BOARDS, hardware_lock, OUT, live, require


def sample(name, boot):
    b = live(name)
    temp = b.get("die_c")
    require(
        b["boot_id"] == boot
        and b["pg"]["pages"] < 3300
        and b["psram_heap"]["free"] > 900000
        and b["internal_heap"]["free"] > 55000,
        "resource guard or reset",
    )
    require(temp is None or temp < 80, "stop at 80 C die reading")
    return {
        "die_c": temp,
        "pages": b["pg"]["pages"],
        "auto_checkpoints": b["pg"]["auto_checkpoints"],
        "free": b["psram_heap"]["free"],
        "internal": b["internal_heap"]["free"],
        "uptime": b["uptime_s"],
    }


def run(mode, seconds, names, *, batch=1, save=True):
    write = mode in ("tpcb-like", "simple-update")
    require(not write or batch == 1, "write workloads need one operation per transaction")
    gate = Barrier(len(names), timeout=25)

    def worker(name):
        boot = live(name)["boot_id"]
        c = Client(name, keep=True)
        q = c.query
        seed = 303012 if name == "A" else 303113
        created = []
        chunks = []
        model = Model()

        def checkpoint():
            require(q(":checkpoint")["command"] == "CHECKPOINT", "checkpoint failed")

        def verify_epoch():
            if model.history:
                model.check_data(q)

        try:
            for table in TABLES:
                require(
                    q(f"SELECT to_regclass('public.{table}')")["rows"] == [[None]], "existing table"
                )
            for stmt in DDL:
                q(stmt)
                if stmt.startswith("CREATE TABLE"):
                    created.append(stmt.split()[2])
            if not write:
                q("UPDATE pgbench_accounts SET abalance=aid")
                model.account = list(range(1001))
            checkpoint()
            stats = sample(name, boot)
            print(name, "start", stats, flush=True)
            gate.wait()
            start = last = time.monotonic()
            tx = us = prev = epochs = 0
            series = [dict(seconds=0, tx=0, **stats)]
            while time.monotonic() - start < seconds:
                r = q(f":bench {mode} {L.BENCH_WRITE if write else L.BENCH_READ} {seed} {batch}")
                seed = model.verify(r, mode, seed, batch)
                tx += r["transactions"]
                us += r["us"]
                chunks.append(
                    [time.monotonic() - start, r["transactions"], r["us"], r["p95_us"], r["max_us"]]
                )
                if write and len(model.history) >= 2048:
                    verify_epoch()
                    # Reclaim the bounded history only after reconciling every table.
                    q("TRUNCATE pgbench_history")
                    q("VACUUM pgbench_accounts, pgbench_tellers, pgbench_branches")
                    model.history.clear()
                    epochs += 1
                if write or time.monotonic() - last >= 5:
                    stats = sample(name, boot)
                now = time.monotonic()
                if now - last >= 10 or now - start >= seconds:
                    series.append(
                        dict(
                            seconds=now - start, tx=tx, wall_tps=(tx - prev) / (now - last), **stats
                        )
                    )
                    print(
                        name,
                        round(now - start, 1),
                        tx,
                        round(series[-1]["wall_tps"], 2),
                        "TPS",
                        stats,
                        flush=True,
                    )
                    last = now
                    prev = tx
            end = time.monotonic()
            verify_epoch()
            if not write:
                require(
                    q("SELECT count(*),sum(abalance) FROM pgbench_accounts")["rows"]
                    == [[1000, 500500]],
                    "read fixture changed",
                )
            return {
                "board": name,
                "tx": tx,
                "start": start,
                "end": end,
                "wall_tps": tx / (end - start),
                "local_tps": tx * 1e6 / us,
                "series": series,
                "epochs": epochs,
                "chunks": chunks,
                "after": sample(name, boot),
            }
        finally:
            c.close()
            if live(name)["boot_id"] == boot:
                for table in reversed(created):
                    q("DROP TABLE " + table)
            c.close()

    with ThreadPoolExecutor(max_workers=len(names)) as workers:
        result = dict(zip(names, workers.map(worker, names)))
    duration = max(r["end"] for r in result.values()) - min(r["start"] for r in result.values())
    total = sum(r["tx"] for r in result.values())
    if save:
        (OUT / f"sustain-{mode}-{seconds}.json").write_text(json.dumps(result, indent=2))
    print(
        "PASS",
        mode,
        round(duration, 3),
        total,
        round(total / duration, 2),
        "independent wall TPS",
        flush=True,
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["select-only", "tpcb-like"])
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--board", choices=BOARDS)
    args = parser.parse_args()
    with hardware_lock():
        run(args.mode, args.seconds, [args.board] if args.board else list(BOARDS))
