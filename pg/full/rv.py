"""Build a physical catalog using target postgres --boot and exercise --single."""

import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import unicorn as u
from unicorn import riscv_const as r

out = Path(".pg/full")
src = Path(".pg/postgresql-16.13/src")
prefix = json.loads(Path("build/compile_commands.json").read_text())[0]["command"].split()[0][:-3]
elf = out / "emu.elf"
symbols = {}
for line in subprocess.check_output([prefix + "nm", elf], text=True).splitlines():
    parts = line.split()
    if len(parts) == 3:
        symbols[parts[2]] = int(parts[0], 16)
base = 0x3000000
buf = 0x2800000
stop = 0x2700000
sp = 0x2600000
a0 = r.UC_RISCV_REG_A0
pc = r.UC_RISCV_REG_PC
ra = r.UC_RISCV_REG_RA


def run(mode, data, disk=None, *, instrument=None):
    cpu = u.Uc(u.UC_ARCH_RISCV, u.UC_MODE_RISCV32)
    if instrument:
        instrument(cpu)
    cpu.mem_map(0x1000, 0x4400000)
    raw = elf.read_bytes()
    for i in range(struct.unpack_from("<H", raw, 44)[0]):
        typ, off, addr, _, n = struct.unpack_from(
            "<5I", raw, struct.unpack_from("<I", raw, 28)[0] + 32 * i
        )
        if typ == 1 and n:
            cpu.mem_write(addr, raw[off : off + n])
    cpu.reg_write(r.UC_RISCV_REG_GP, symbols["__global_pointer$"])
    cpu.reg_write(r.UC_RISCV_REG_TP, 0x2680000)
    cpu.reg_write(r.UC_RISCV_REG_MSTATUS, 0x6000)

    def hook(name, fn):
        if name in symbols:
            cpu.hook_add(u.UC_HOOK_CODE, fn, begin=symbols[name], end=symbols[name])

    code = None

    def finish(c, addr, *_):
        nonlocal code
        code = c.reg_read(a0) if addr != symbols.get("ram_abort") else 127
        c.emu_stop()

    for name in ["ram_exit", "ram__exit", "ram_abort", "abort", "_exit"]:
        hook(name, finish)
    hook(
        "pg_console",
        lambda c, *_: print(
            bytes(c.mem_read(c.reg_read(a0), c.reg_read(a0 + 1))).decode(errors="replace"),
            end="",
            flush=True,
        ),
    )
    hook("pg_random", lambda c, *_: c.mem_write(c.reg_read(a0), os.urandom(c.reg_read(a0 + 1))))
    for name in os.getenv("TRACE", "").split():

        def trace(c, addr, *_, name=name):
            p = c.reg_read(a0)
            s = bytes(c.mem_read(p, 130)).split(b"\0")[0] if 4096 <= p < 0x4400000 else b""
            print(name, hex(p), s[:90], hex(c.reg_read(a0 + 1)), hex(c.reg_read(ra)), flush=True)

        hook(name, trace)

    def state():
        addrs = [hex(cpu.reg_read(x)) for x in [pc, ra, r.UC_RISCV_REG_SP, a0, a0 + 1]]
        print("pc,ra,sp,a0,a1", *addrs, flush=True)
        subprocess.run([prefix + "addr2line", "-f", "-e", elf, *addrs[:2]], check=False)

    def call(name, *args):
        for i, arg in enumerate(args):
            cpu.reg_write(a0 + i, arg)
        cpu.reg_write(ra, stop)
        cpu.reg_write(r.UC_RISCV_REG_SP, sp)
        try:
            cpu.emu_start(symbols[name], stop, timeout=int(os.getenv("LIMIT", "90")) * 1000000)
        except Exception:
            state()
            raise
        if code is None and cpu.reg_read(pc) != stop:
            state()
            sys.exit("timeout")
        return cpu.reg_read(a0)

    def seed(path, contents=None):
        cpu.mem_write(buf - 1024, path.encode() + b"\0")
        if contents:
            cpu.mem_write(buf, contents)
        if call("ram_seed", buf - 1024, buf, 0xFFFFFFFF if contents is None else len(contents)):
            sys.exit("seed failed " + path)

    size = call("ram_bytes")
    call("ram_init", base, buf, len(data))
    if disk:
        assert len(disk) == size
        cpu.mem_write(base, disk)
    else:
        for path in [
            "/",
            "/data",
            "/dev",
            "/pg",
            "/pg/share",
            "/pg/share/timezonesets",
            "/pg/share/timezone",
            "/data/pg_wal",
        ]:
            seed(path)
        init = (src / "bin/initdb/initdb.c").read_text().split("subdirs[] = {")[1].split("};")[0]
        for path in init.split('"')[1::2]:
            seed("/data/" + path)
        for path in ["/data/PG_VERSION", "/data/base/1/PG_VERSION"]:
            seed(path, b"16\n")
        seed("/dev/urandom", b"")
        seed("/data/postgresql.conf", Path("pg/full/postgresql.conf").read_bytes())
        seed("/pg/share/timezonesets/Default", b"UTC 0\nGMT 0\n")
        seed("/pg/share/timezone/GMT", Path(".pg/reference/pgsql/share/timezone/GMT").read_bytes())
    cpu.mem_write(buf, data)
    print(mode, "input", len(data), flush=True)
    call(mode)
    if code != 0:
        state()
        sys.exit(f"exit {code}")
    print("exit", code, "pages", call("ram_used"), "disk", size, flush=True)
    return bytes(cpu.mem_read(base, size))


def bootstrap():
    bki = (src / "backend/catalog/postgres.bki").read_text()
    for name, value in {
        "NAMEDATALEN": "64",
        "SIZEOF_POINTER": "4",
        "ALIGNOF_POINTER": "i",
        "FLOAT8PASSBYVAL": "false",
        "POSTGRES": "postgres",
        "ENCODING": "0",
        "LC_COLLATE": "C",
        "LC_CTYPE": "C",
        "ICU_LOCALE": "_null_",
        "ICU_RULES": "_null_",
        "LOCALE_PROVIDER": "c",
    }.items():
        bki = bki.replace(name, value)
    disk = run("full_boot", bki.encode())
    (out / "boot.disk").write_bytes(disk)
    print("deflated", len(zlib.compress(disk, 9)))
    return disk


if __name__ == "__main__":
    disk = bootstrap() if "boot" in sys.argv else (out / "boot.disk").read_bytes()
    if "setup" in sys.argv:
        share = Path(".pg/reference/pgsql/share")
        commands = [
            "REVOKE ALL ON pg_authid FROM public;",
            (share / "system_constraints.sql").read_text(),
            (share / "system_functions.sql").read_text(),
            "SELECT pg_stop_making_pinned_objects();",
            (share / "system_views.sql").read_text(),
            "CREATE ROLE p4;",
            "GRANT USAGE,CREATE ON SCHEMA public TO p4;",
            "GRANT USAGE ON SCHEMA pg_catalog TO p4;",
            "GRANT SELECT ON pg_class,pg_namespace,pg_attribute,pg_type,pg_index,pg_proc,pg_database,pg_tables,pg_indexes,pg_prepared_xacts TO p4;",
            "REVOKE EXECUTE ON FUNCTION pg_sleep(float8),pg_sleep_for(interval),pg_sleep_until(timestamptz),set_config(text,text,bool) FROM PUBLIC;",
            "VACUUM FREEZE;",
        ]
        disk = run("full_setup", ("\n\n".join(commands) + "\n\n").encode(), disk)
        (out / "ready.disk").write_bytes(disk)
        packed = zlib.compress(disk, 9)[2:-4]
        print("ready packed", len(packed))
        (out / "catalog.deflate").write_bytes(packed)
    if "ready" in sys.argv:
        disk = (out / "ready.disk").read_bytes()
    if "single" in sys.argv:
        run("full_start", sys.stdin.buffer.read() or b"SELECT 6 * 7;\n", disk)

    if "serve" in sys.argv:
        run("full_serve", sys.stdin.buffer.read() or b"SELECT 6 * 7;\n", disk)
