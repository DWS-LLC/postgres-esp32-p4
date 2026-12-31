"""Rank PG functions by executed RV32 block bytes per byte of code, not wall time."""

import bisect
import collections
import subprocess
from pathlib import Path

import rv

hits = collections.Counter()


def instrument(cpu):
    active = False
    enter = rv.symbols["p4_benchmark"]
    leave = rv.symbols["p4_bench_reply"]

    def block(cpu, addr, n, ctx):
        nonlocal active
        if addr == enter:
            active = True
        if addr == leave:
            active = False
        if active:
            hits[addr] += n

    cpu.hook_add(rv.u.UC_HOOK_BLOCK, block)


data = (
    Path("pg/full/bench.sql").read_text()
    + """:bench select-only 75 10471 1
:bench simple-update 14 10471 1
:bench tpcb-like 15 10471 1
"""
)
rv.run("full_serve", data.encode(), (rv.out / "ready.disk").read_bytes(), instrument=instrument)
funcs = []
for line in subprocess.check_output([rv.prefix + "nm", "-nS", rv.elf], text=True).splitlines():
    parts = line.split()
    if len(parts) == 4 and parts[2] in ("t", "T"):
        funcs.append((int(parts[0], 16), int(parts[1], 16), parts[3]))
starts = [row[0] for row in funcs]
cost = collections.Counter()
for pc, count in hits.items():
    ix = bisect.bisect_right(starts, pc) - 1
    if ix >= 0 and pc < starts[ix] + funcs[ix][1]:
        cost[ix] += count
rows = sorted(
    [(val / (funcs[i][1] + 16), val, funcs[i][1], funcs[i][2]) for i, val in cost.items()],
    reverse=True,
)
with (rv.out / "hotspots.tsv").open("w") as f:
    for score, count, size, name in rows:
        print(round(score, 1), count, size, name, file=f)
print("total RV32 block bytes", sum(hits.values()), len(rows), "functions")

# Keep recommendations separate from the section list used for a tested image.
# Size all same-named local functions together, since objcopy moves them together.
sections = collections.Counter()
for line in subprocess.check_output(
    [rv.prefix + "objdump", "-h", rv.out / "renamed.o"], text=True
).splitlines():
    fields = line.split()
    if len(fields) > 2 and fields[1].startswith(".text."):
        sections[fields[1][6:]] += int(fields[2], 16)
selected = []
free = 38 * 1024
for _, count, _, name in rows:
    if count >= 8500 and name not in selected and 0 < sections[name] <= free:
        selected.append(name)
        free -= sections[name]
(rv.out / "iram.suggested").write_text("".join(name + "\n" for name in selected))
print(len(selected), "sections suggested,", free, "unused bytes before final linking")
