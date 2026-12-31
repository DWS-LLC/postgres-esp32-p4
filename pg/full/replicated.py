"""Time verified two-phase writes including the coordinator and journal."""

import fcntl
import json
from time import monotonic_ns

import cluster as c
import p4limits as L


def run():
    log = c.reserve(10)
    keys = [f"batch_test_{n}" for n in range(L.MAX_KV_CHANGES)]
    existing = dict(c.expected(log))
    c.require(not set(keys).intersection(existing), "existing benchmark keys")
    # Reserve room for all nine measurements and the final deletion before writing.
    c.require(
        len(existing) + len(keys) <= L.MAX_ROWS,
        "benchmark exceeds limits",
    )
    results = []
    for count in (1, 32, 256):
        times = []
        for rep in range(3):
            values = {key: rep + i for i, key in enumerate(keys[:count])}
            start = monotonic_ns()
            c.write(values)
            times.append((monotonic_ns() - start) / 1e9)
        result = {
            "rows": count,
            "seconds": times,
            "tps": len(times) / sum(times),
            "rows_s": count * len(times) / sum(times),
        }
        print(result, flush=True)
        results.append(result)
    final = c.write(dict.fromkeys(keys))
    c.require(c.expected(final) == c.expected(log), "cleanup mismatch")
    (c.OUT / "replicated.json").write_text(json.dumps(results, indent=2))
    print("PASS replicated writes", flush=True)


if __name__ == "__main__":
    with (c.OUT / "cluster.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run()
