"""Try compiling stock backend units for RV32, separate from the shipped subset."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shlex
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--all", action="store_true", help="use the object inventory from pg/reference.sh")
args = parser.parse_args()
record = next(x for x in json.loads(Path("build/compile_commands.json").read_text())
              if x["file"].endswith("/main/main.c"))
flags = shlex.split(record["command"])
flags = flags[:flags.index("-o")] + [
    "-fdiagnostics-color=never", "-Os", "-g0", "-fno-strict-aliasing", "-fwrapv",
    "-w", '-DDLSUFFIX=".so"', "-Ipg", "-I.pg/port/include", "-I.pg/port", "-c",
]
src = Path(".pg/postgresql-16.13/src/backend")
out = Path(".pg/probe")
out.mkdir(exist_ok=True)
names = ["main/main", "tcop/postgres", "storage/ipc/ipc", "storage/ipc/ipci",
         "port/sysv_shmem", "port/sysv_sema", "port/posix_sema", "storage/file/fd",
         "postmaster/postmaster", "utils/init/miscinit", "access/transam/xlog"]
if args.all:
    # Use the actual server link manifests, excluding separately built
    # extensions like snowball and the frontend/server support libraries.
    names = sorted({str(Path(o).relative_to("src/backend").with_suffix(""))
                    for manifest in src.glob("*/objfiles.txt")
                    for o in manifest.read_text().split()})
    if not names:
        parser.error("run pg/reference.sh first")


def try_compile(name):
    c = src / (name + ".c")
    if not c.exists():
        return name, None, "no C file"
    obj = out / (name + ".o")
    obj.parent.mkdir(parents=True, exist_ok=True)
    run = subprocess.run(flags + [str(c), "-o", str(obj)], capture_output=True, text=True)
    if run.returncode:
        (out / (name + ".log")).write_text(run.stderr)
        reason = next((line for line in run.stderr.splitlines() if "error:" in line), run.stderr[:160])
        return name, None, reason
    return name, str(obj), "OK"


with ThreadPoolExecutor(max_workers=8) as pool:
    results = []
    for i, row in enumerate(pool.map(try_compile, names), 1):
        results.append(row)
        if not row[1] or not args.all:
            print(row[0], row[2], flush=True)
        if i % 100 == 0:
            print(i, "of", len(names), flush=True)

objects = [o for _, o, _ in results if o]
print("Compiled", len(objects), "of", len(names), "translation units. No link attempted.")
if objects:
    size = flags[0].removesuffix("gcc") + "size"
    summary = subprocess.check_output([size, "-t", *objects], text=True).splitlines()
    print(summary[0], summary[-1], sep="\n")
