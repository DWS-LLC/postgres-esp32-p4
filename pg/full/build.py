"""Compile upstream PostgreSQL server objects for the P4 using the IDF ABI."""

import json
from functools import cache
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

src = Path(".pg/postgresql-16.13/src")
out = Path(".pg/full")
out.mkdir(exist_ok=True)
here = Path("pg/full")
record = next(
    x
    for x in json.loads(Path("build/compile_commands.json").read_text())
    if x["file"].endswith("/main/main.c")
)
flags = shlex.split(record["command"])
prefix = flags[0].removesuffix("gcc")
flags = [x for x in flags[: flags.index("-o")] if x != "-Werror=all"] + [
    "-DP4_SERVER",
    "-DHAVE_COMPUTED_GOTO=1",
    "-fdiagnostics-color=never",
    "-Os",
    "-g1",
    "-fno-strict-aliasing",
    "-fwrapv",
    "-fstack-usage",
    "-Wno-error=all",
    "-Wno-missing-field-initializers",
    "-Wno-error=implicit-function-declaration",
    "-I.pg/full",
    "-Ipg/full/include",
    "-Ipg",
    "-I.pg/port/include",
    "-I" + str(src / "port"),
    "-I" + str(src / "common"),
    "-include",
    "pg/full/include/platform.h",
    "-c",
]
names = sorted(
    {
        str(Path(o).relative_to("src").with_suffix(""))
        for manifest in (src / "backend").glob("*/objfiles.txt")
        for o in manifest.read_text().split()
    }
)
if len(names) < 700:
    sys.exit("Run pg/prepare.sh and pg/reference.sh first")
names = [
    n
    for n in names
    if n
    not in {
        "backend/main/main",
        "backend/port/pg_shmem",
        "backend/port/pg_sema",
        "backend/storage/ipc/dsm_impl",
        "backend/storage/ipc/latch",
    }
]
names += [
    str(p.relative_to(src)).removesuffix("_srv.o")
    for d in ["port", "common"]
    for p in sorted((src / d).glob("*_srv.o"))
    if not p.name.startswith(("pg_crc", "pthread", "pqsignal", "explicit_bzero"))
]
names += [
    "port/pg_crc32c_sb8",
    "port/preadv",
    "port/pwritev",
    "timezone/localtime",
    "timezone/pgtz",
    "timezone/strftime",
]
names += ["local/" + p.stem for p in sorted(here.glob("*.c"))]

admin = Path(".pg/port/include/miscadmin.h").read_text()
marker = "#define CHECK_FOR_INTERRUPTS() " + chr(92) + "\ndo { " + chr(92)
assert marker in admin
admin = admin.replace(
    marker, "extern void p4_poll(void);\n" + marker + "\n    p4_poll(); " + chr(92)
)
admin_path = out / "miscadmin.h"
if not admin_path.exists() or admin_path.read_text() != admin:
    admin_path.write_text(admin)


@cache
def mtime(name):
    return Path(name).stat().st_mtime_ns


def current(dest, dep, opts):
    if "--force" in sys.argv:
        return False
    try:
        built = dest.stat().st_mtime_ns
        if built <= max(mtime(__file__), mtime(opts[0])):
            return False
        flags_line, rule = dep.read_text().split("\n", 1)
        if json.loads(flags_line) != opts:
            return False
        if any(mtime(opt[1:]) >= built for opt in opts if opt.startswith("@")):
            return False
        # GCC escapes whitespace and wraps Make dependencies with backslash-LF.
        deps = rule.replace("\\\n", " ").split(":", 1)[1]
        paths = shlex.split(deps) if "\\" in deps else deps.split()
        return bool(paths) and all(mtime(p) < built for p in paths)
    except (OSError, IndexError, ValueError):
        return False


def compile_one(name):
    f = (here / (name[6:] + ".c")) if name.startswith("local/") else src / (name + ".c")
    if not f.is_file():
        print("missing", name)
        return None
    dest = out / (name + ".o")
    dest.parent.mkdir(parents=True, exist_ok=True)
    opts = list(flags)
    if name.startswith(
        (
            "backend/executor/",
            "backend/access/heap/",
            "backend/access/nbtree/",
            "backend/utils/mmgr/",
            "backend/utils/hash/",
            "backend/utils/cache/",
            "backend/storage/buffer/",
            "backend/storage/lmgr/",
            "backend/access/transam/",
            "backend/utils/sort/",
            "backend/utils/resowner/",
            "backend/utils/time/",
            "backend/utils/adt/numutils",
            "backend/utils/adt/int",
            "backend/nodes/",
            "backend/tcop/",
            "backend/storage/ipc/",
            "backend/catalog/indexing",
            "common/hashfn",
            "local/",
        )
    ):
        opts.extend(["-O2", "-fno-unroll-loops"])
    if name in {
        "backend/utils/mmgr/aset",
        "backend/utils/mmgr/mcxt",
        "backend/utils/hash/dynahash",
        "backend/executor/execTuples",
        "backend/executor/spi",
        "backend/executor/execScan",
        "backend/executor/nodeIndexscan",
        "backend/access/common/heaptuple",
        "backend/utils/resowner/resowner",
        "local/session",
        "local/bench",
    }:
        opts.extend(["-O3", "-fno-unroll-loops"])
    if name == "backend/tcop/postgres":
        code = f.read_text()
        a = code.index("long\nget_stack_depth_rlimit(void)")
        b = code.index("\n/*", code.index("pfree(str.data);", a))
        code = (
            code[:a]
            + """long get_stack_depth_rlimit(void) { return -1; }
void ResetUsage(void) {}
void ShowUsage(const char *title) {}
"""
            + code[b:]
        )
        marker = "exec_simple_query(const char *query_string)\n{"
        assert code.count(marker) == 1
        code = code.replace(
            marker,
            marker
            + """
    { extern bool serving; extern void p4_benchmark(const char *);
      if (serving && !strncmp(query_string, ":bench ", 7)) {
          p4_benchmark(query_string+7);
          return;
      }
      if (serving && !strcmp(query_string, ":checkpoint")) {
          extern void p4_checkpoint(void);
          p4_checkpoint();
          return;
      } }
""",
        )
        marker = "InteractiveBackend(StringInfo inBuf)\n{"
        assert code.count(marker) == 1
        code = code.replace(
            marker,
            marker
            + """
    extern bool serving;
    extern int pg_request(StringInfo);
    if (serving) return pg_request(inBuf);
""",
        )
        # The extended protocol has the same parse call. Only patch the
        # simple-query path, and fail closed if its allowlist hook moves.
        start = code.index("exec_simple_query(const char *query_string)\n{")
        end = code.index("\n}", start)
        marker = "parsetree_list = pg_parse_query(query_string);"
        if code.count(marker, start, end) != 1:
            raise RuntimeError("missing or ambiguous pg_filter insertion point")
        code = (
            code[:start]
            + code[start:end].replace(
                marker,
                marker
                + """
    { extern bool serving; extern void pg_filter(List *);
      if (serving) pg_filter(parsetree_list); }
""",
            )
            + code[end:]
        )
        f = out / "postgres.c"
        if not f.exists() or f.read_text() != code:
            f.write_text(code)
    if name == "backend/tcop/dest":
        code = f.read_text()
        marker = "return unconstify(DestReceiver *, &debugtupDR);"
        assert code.count(marker) == 1
        code = code.replace(
            marker,
            """{ extern bool serving; extern DestReceiver pg_receiver;
            if (serving) return &pg_receiver; }
            """
            + marker,
        )
        marker = "char\t\tcompletionTag[COMPLETION_TAG_BUFSIZE];"
        assert marker in code
        code = code.replace(
            marker,
            """{ extern bool serving; extern void pg_end(const QueryCompletion *);
        if (serving && dest==DestDebug) { pg_end(qc); return; } }
        """
            + marker,
            1,
        )
        f = out / "dest.c"
        if not f.exists() or f.read_text() != code:
            f.write_text(code)
    if name == "backend/storage/file/fd":
        code = (
            f.read_text()
            .replace("#ifdef HAVE_GETRLIMIT", "#if 0")
            .replace("#if defined(HAVE_GETRLIMIT)", "#if 0")
        )
        f = out / "fd.c"
        if not f.exists() or f.read_text() != code:
            f.write_text(code)
    dep = dest.with_suffix(".deps")
    if current(dest, dep, opts):
        return dest
    dep.unlink(missing_ok=True)
    rule = dest.with_suffix(".d")
    result = subprocess.run(
        opts + ["-MD", "-MF", rule, str(f), "-o", dest], capture_output=True, text=True
    )
    dest.with_suffix(".log").write_text(result.stderr)
    if result.returncode:
        print(
            name,
            "\n".join(x for x in result.stderr.splitlines() if "error:" in x)[:750],
            flush=True,
        )
        return None
    dep.write_text(json.dumps(opts) + "\n" + rule.read_text())
    rule.unlink()
    return dest


with ThreadPoolExecutor(max_workers=10) as pool:
    objects = []
    for i, obj in enumerate(pool.map(compile_one, names), 1):
        if i % 100 == 0:
            print(i, "/", len(names), flush=True)
        if obj:
            objects.append(obj)
print(len(objects), "of", len(names), "objects")
subprocess.run(
    [prefix + "ld", "-m", "elf32lriscv", "-r", "-o", out / "server.o", *objects], check=True
)

if len(objects) != len(names):
    sys.exit(1)


def port_object(name):
    dest = out / (name + ".o")
    subprocess.run(flags + [here / "os" / (name + ".c"), "-o", dest], check=True)
    return dest


redirect = {}
aliases = []


def bind(names, target=None):
    for name in names.split():
        redirect[name] = "pg_os_" + name if target else "ram_" + name
        if target:
            aliases.append(f'__asm__(".global pg_os_{name}\\n.set pg_os_{name},ram_{target}");')


bind("""access chdir clearerr close closedir fclose feof ferror fgets fileno fopen fputc fread
fscanf fseek fstat ftell ftruncate fwrite getc getcwd kill lseek mkdir open opendir pread puts
pwrite read readdir readlink realpath rename setlocale stat truncate unlink write environ
exit abort malloc realloc calloc free strdup""")
bind("explicit_bzero", "bzero")
bind("_exit")
bind("fgetc", "getc")
bind("fseeko", "fseek")
bind("rmdir", "unlink")
bind("getrusage", "rusage")
bind("geteuid getegid", "uid")
bind("getpid", "pid")
bind(
    """atexit chmod chown fcntl fdatasync fflush fsync getppid isatty setenv setitimer
setvbuf sigprocmask umask utime perror""",
    "ok",
)
bind(
    """dup dup2 fork getnameinfo getpeereid getpwuid_r pclose pipe select setsid symlink system
waitpid lwip_accept lwip_bind lwip_connect lwip_getaddrinfo lwip_getsockname lwip_getsockopt
lwip_listen lwip_recv lwip_recvfrom lwip_send lwip_sendto lwip_setsockopt lwip_socket""",
    "no",
)
bind("getenv getgrnam getpwuid popen freopen lwip_freeaddrinfo", "null")
(out / "map").write_text("".join(f"{s} {d}\n" for s, d in redirect.items()))
subprocess.run(
    [
        prefix + "objcopy",
        "--redefine-syms=" + str(out / "map"),
        out / "server.o",
        out / "renamed.o",
    ],
    check=True,
)
(out / "aliases.h").write_text("\n".join(aliases) + "\n")
ram = port_object("ram")
# Keep identical machine code for the emulator. IDF places selected sections
# in SRAM using its normal .iram1.* linker rules.
hot = out / "hot"
hot.mkdir(exist_ok=True)
sections = [
    "--rename-section=.text." + fn + "=.iram1.pg." + fn
    for fn in (here / "iram.txt").read_text().splitlines()
]
subprocess.run([prefix + "objcopy", *sections, out / "renamed.o", hot / "renamed.o"], check=True)
subprocess.run([prefix + "ar", "rcs", out / "libserver.a", hot / "renamed.o", ram], check=True)
emu = port_object("emu")
with (out / "link.log").open("w") as log:
    status = subprocess.run(
        [
            flags[0],
            "@build/toolchain/cflags",
            "-nostartfiles",
            "--specs=nosys.specs",
            "-Wl,--no-relax,--gc-sections,-e,full_boot,-u,full_serve,-u,full_start,-u,full_setup,-u,ram_seed,-u,ram_init,-u,ram_bytes,-u,ram_used,-Ttext=0x10000",
            out / "renamed.o",
            ram,
            emu,
            "-lm",
            "-o",
            out / "emu.elf",
        ],
        stderr=log,
        check=False,
    )
if status.returncode:
    sys.exit("emulator link failed, see .pg/full/link.log")
subprocess.run([prefix + "size", out / "emu.elf"], check=True)
