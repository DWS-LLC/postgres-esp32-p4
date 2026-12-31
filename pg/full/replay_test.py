"""Replay 400 full-sized key transactions into isolated relations without manual checkpoints."""

import fcntl
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor

import cluster as c
import p4limits as L
from sustain import sample
from verify import live


def test(n):
    before = live(n)
    boot = before["boot_id"]
    prefix = "wal_" + secrets.token_hex(5)
    created = []
    history = []
    peak = before["pg"]["pages"]

    def rows():
        nonlocal peak
        for i in range(1, L.MAX_COMMITS + 1):
            if i % 8 == 1:
                stat = sample(n, boot)
                peak = max(peak, stat["pages"])
                if i % 80 == 1:
                    print(n, i - 1, stat["pages"], "pages", flush=True)
            gid = "p4c_" + secrets.token_hex(16)
            history.append([i, gid])
            yield {
                "gid": gid,
                "seq": i,
                "mutations": {f"k{j:03d}": i + j for j in range(L.MAX_KV_CHANGES)},
            }

    try:
        for suffix, ddl in [
            ("commits", "seq int PRIMARY KEY,gid text UNIQUE NOT NULL"),
            ("kv", "k text PRIMARY KEY,v int NOT NULL"),
        ]:
            table = prefix + "_" + suffix
            c.sql(n, f"CREATE TABLE {table} ({ddl})")
            created.append(table)
        start = time.monotonic()
        c.replay(n, rows(), {}, prefix=prefix)
        seconds = time.monotonic() - start
        c.require(c.sql(n, f"SELECT * FROM {prefix}_commits ORDER BY seq") == history, "history")
        c.require(
            c.sql(n, f"SELECT * FROM {prefix}_kv ORDER BY k")
            == [[f"k{j:03d}", L.MAX_COMMITS + j] for j in range(L.MAX_KV_CHANGES)],
            "key mismatch",
        )
        after = live(n)
        auto = after["pg"]["auto_checkpoints"] - before["pg"]["auto_checkpoints"]
        c.require(boot == after["boot_id"] and auto > 1, "reset or missing checkpoints")
        result = {
            "transactions": len(history),
            "changes": len(history) * L.MAX_KV_CHANGES,
            "seconds": seconds,
            "auto_checkpoints": auto,
            "sampled_peak_pages": max(peak, after["pg"]["pages"]),
        }
        print("PASS", n, result, flush=True)
        return result
    finally:
        if live(n)["boot_id"] == boot:
            c.sql(n, "ROLLBACK")
            for table in created:
                c.sql(n, f"DROP TABLE {table}")


if __name__ == "__main__":
    with (c.OUT / "cluster.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with ThreadPoolExecutor(max_workers=2) as pool:
            data = dict(zip(c.BOARDS, pool.map(test, c.BOARDS)))
        (c.OUT / "replay.json").write_text(json.dumps(data, indent=2))
        for n in c.BOARDS:
            c.check(n, c.load())
        print("PASS replay and managed data")
