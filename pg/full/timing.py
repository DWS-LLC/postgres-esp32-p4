"""Measure validated SQL on each standalone P4 using its own timer."""

import json
import secrets
from statistics import median

from verify import BOARDS, hardware_lock, OUT, live, p4, require


def run(name):
    from measure import workload

    before = live(name)
    host = BOARDS[name][0]

    def query(stmt):
        return p4.query(host, stmt, mac=BOARDS[name][1])

    times = []

    def measure(stmt, expected):
        samples = []
        for _ in range(7):
            require(query(stmt)["rows"] == expected, "bad result")
            b = live(name)
            require(b["boot_id"] == before["boot_id"], "unexpected reset")
            samples.append(b["pg"]["last_us"])
        times.append(
            {"sql": stmt, "samples": samples, "median": median(samples), "expected": expected}
        )
        print(name, stmt, median(samples), "us", flush=True)

    workload(query, measure, "probe_" + secrets.token_hex(4))
    after = live(name)
    require(before["boot_id"] == after["boot_id"], "reset")
    (OUT / (name + "-timing.json")).write_text(
        json.dumps({"before": before, "after": after, "times": times}, indent=2)
    )


if __name__ == "__main__":
    with hardware_lock():
        for name in BOARDS:
            run(name)
