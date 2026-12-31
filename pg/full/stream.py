"""Measure two-phase updates to a disposable table with a separate synced decision file."""

import argparse
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor, wait

import cluster as c
from sustain import sample


def cleanup(created, boot, gid, decision, table):
    # A failure on either board must never skip the other prepared participant.
    errors = []
    for n in created:
        try:
            client = c.clients.get(n)
            if client:
                client.close()
            c.require(c.live(n)["boot_id"] == boot[n], "reset")
            if gid:
                c.sql(n, "ROLLBACK")
                if c.sql(n, f"SELECT gid FROM pg_prepared_xacts WHERE gid='{gid}'"):
                    action = (
                        "COMMIT"
                        if decision.exists() and json.loads(decision.read_text())["gid"] == gid
                        else "ROLLBACK"
                    )
                    c.sql(n, f"{action} PREPARED '{gid}'")
            c.sql(n, f"DROP TABLE {table}")
            if client:
                client.query(":checkpoint")
            else:
                host, mac = c.BOARDS[n]
                c.p4.query(host, ":checkpoint", mac=mac)
        except Exception as exc:  # noqa: BLE001 - resolve every other participant first
            exc.add_note(f"cleaning up {table} on board {n}")
            errors.append(exc)
    if errors:
        raise ExceptionGroup("stream cleanup failed", errors)
    # Until every participant is resolved the file is the only durable decision.
    decision.unlink(missing_ok=True)


def run(seconds, sizes, *, save=True):
    boot = {n: c.live(n)["boot_id"] for n in c.BOARDS}
    journal = c.load()
    for n in c.BOARDS:
        c.check(n, journal)
        c.require(not c.sql(n, "SELECT gid FROM pg_prepared_xacts"), "outstanding transaction")
    transport = {}
    for n in c.BOARDS:
        client = c.clients[n]
        transport[n] = ("fast" if client.keep else "reconnect") if client else "openssl"
    print("client", transport, flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=2) as pool:

        def both(fn, *args):
            jobs = {n: pool.submit(fn, n, *args) for n in c.BOARDS}
            wait(jobs.values())
            return {n: f.result() for n, f in jobs.items()}

        def maintain(n):
            c.sql(n, f"VACUUM {table}")
            return sample(n, boot[n])

        def status():
            return both(lambda n: sample(n, boot[n]))

        for size in sizes:
            table = "stream_" + secrets.token_hex(6)
            read = f"SELECT i,v FROM {table} ORDER BY i"
            decision = c.JOURNAL.parent / (table + ".json")
            c.require(not decision.exists(), "existing stream decision")
            created = []
            gid = None
            try:
                for n in c.BOARDS:
                    c.sql(
                        n,
                        f"CREATE TABLE {table} (i int PRIMARY KEY,v int NOT NULL) WITH (fillfactor=70)",
                    )
                    created.append(n)
                    c.sql(n, f"INSERT INTO {table} SELECT i,0 FROM generate_series(1,{size}) i")
                stats = both(maintain)
                series = [{"seconds": 0, "tx": 0, "stats": stats}]

                def phase1(n, table, size, gid, tx):
                    updates = c.issue(
                        n,
                        [
                            "BEGIN",
                            f"UPDATE {table} SET v=v+1 WHERE v={tx}",
                            f"PREPARE TRANSACTION '{gid}'",
                            f"SELECT gid FROM pg_prepared_xacts WHERE gid='{gid}'",
                        ],
                    )
                    c.require(
                        updates[1]["affected"] == size
                        and updates[2]["command"] == "PREPARE TRANSACTION"
                        and updates[3]["rows"] == [[gid]],
                        "prepare mismatch",
                    )

                def finish(n, gid, read, expected):
                    done, rows = c.issue(n, [f"COMMIT PREPARED '{gid}'", read])
                    c.require(
                        done["command"] == "COMMIT PREPARED" and rows["rows"] == expected,
                        "commit or replica mismatch",
                    )

                tx = since = prev = 0
                start = last = checked = time.monotonic()
                latencies = []
                while time.monotonic() - start < seconds:
                    t0 = time.monotonic()
                    gid = f"{table}_{tx + 1}"
                    expected = [[i, tx + 1] for i in range(1, size + 1)]
                    both(phase1, table, size, gid, tx)
                    # The experiment only increments every row once per commit. A high
                    # water mark plus row count reproduces the entire expected table.
                    c.decide(
                        {"gid": gid, "table": table, "rows": size, "value": tx + 1}, path=decision
                    )
                    both(finish, gid, read, expected)
                    gid = None
                    tx += 1
                    since += size
                    latencies.append(time.monotonic() - t0)
                    if since >= 4096 or tx % 128 == 0:
                        stats = both(maintain)
                        since = 0
                        checked = time.monotonic()
                    if time.monotonic() - checked >= 3:
                        stats = status()
                        checked = time.monotonic()
                    now = time.monotonic()
                    if now - last >= 10 or now - start >= seconds:
                        stats = status()
                        now = time.monotonic()
                        series.append(
                            {
                                "seconds": now - start,
                                "tx": tx,
                                "tps": (tx - prev) / (now - last),
                                "stats": stats,
                            }
                        )
                        print(
                            size,
                            "rows",
                            round(now - start, 2),
                            "s",
                            tx,
                            "commits",
                            round((tx - prev) * size / (now - last), 2),
                            "rows/s",
                            [round(s["die_c"], 1) if s["die_c"] else None for s in stats.values()],
                            flush=True,
                        )
                        last = now
                        prev = tx
                elapsed = time.monotonic() - start
                c.require(json.loads(decision.read_text())["value"] == tx, "decision mismatch")
                result = {
                    "rows": size,
                    "client": transport,
                    "tx": tx,
                    "seconds": elapsed,
                    "tps": tx / elapsed,
                    "rows_s": tx * size / elapsed,
                    "series": series,
                    "latencies": latencies,
                }
                results.append(result)
                print(
                    "verified",
                    size,
                    round(result["tps"], 3),
                    "commits/s",
                    round(result["rows_s"], 2),
                    "rows/s",
                    flush=True,
                )
                if save:
                    (c.OUT / f"stream-{seconds}.json").write_text(json.dumps(results, indent=2))
            finally:
                cleanup(created, boot, gid, decision, table)
    for n in c.BOARDS:
        c.require(not c.sql(n, "SELECT gid FROM pg_prepared_xacts"), "pending prepared work")
        c.check(n, journal)
    print("PASS synchronized stream", flush=True)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, choices=range(1, 301), metavar="1..300", default=120)
    parser.add_argument(
        "--sizes", nargs="+", type=int, choices=(1, 32, 128, 256, 512, 1024), default=[256]
    )
    args = parser.parse_args()
    with c.hardware_lock():
        run(args.seconds, args.sizes)
