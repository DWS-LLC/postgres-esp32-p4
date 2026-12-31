"""RV32 and per-board regression and gated signed deployment."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import subprocess
import sys
import zlib
from pathlib import Path

import p4limits as L

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "pg")]
import check
from check import BOARDS, require

import p4

VERSION = "3.0.0-pg16.13-bound"
PREVIOUS = "3.0.0-pg16.13-wal"
IMAGE = ROOT / "build-fast/dwsespp4.bin"
OUT = ROOT / ".pg/full"


@contextmanager
def hardware_lock():
    with p4.cluster_lock():
        OUT.mkdir(parents=True, exist_ok=True)
        if (OUT / "cluster.json").exists() or (ROOT / ".pg/boards.json").exists():
            raise RuntimeError("Run python3 pg/full/migrate.py before using hardware tools")
        yield


def cleanup_all(names, cleanup):
    errors = []
    for name in names:
        try:
            cleanup(name)
        except Exception as exc:
            exc.add_note(f"cleaning up board {name}")
            errors.append(exc)
    if errors:
        raise ExceptionGroup("board cleanup failed", errors)


def healthy(name, *, timeout=30):
    host, mac = BOARDS[name]
    b = p4.status(host, timeout=timeout)
    require(
        b["mac"] == b["base_mac"] == mac
        and b["ip"] == host
        and b["idf"] == "v5.5.7"
        and b["chip"] == "esp32p4"
        and check.supported_revision(b["revision"])
        and b["psram_bytes"] == b["flash_bytes"] == 33554432,
        f"wrong board {name}",
    )
    require(
        b["slot"] == "ota_0"
        and p4.recovery_spare(b)
        and not b["pending"]
        and b["pg"]["ready"]
        and b["pg"]["upstream"] == "16.13"
        and b["pg"]["mode"] == "standalone",
        str(b),
    )
    return b


def live(name, *, timeout=30, version=VERSION):
    b = healthy(name, timeout=timeout)
    require(b["version"] == version, "unexpected firmware " + b["version"])
    return b


def cases(marker):
    yield "SELECT 6*7 AS answer,current_user,current_setting('is_superuser')", [[42, "p4", "off"]]
    yield f"SELECT {marker}*7 + 3", [[marker * 7 + 3]]
    yield (
        "SELECT version(),current_database(),current_setting('shared_memory_size')",
        [["PostgreSQL 16.13 (ESP32-P4 RV32 standalone)", "template1", "2MB"]],
    )
    yield "SELECT count(*)>300 FROM pg_catalog.pg_class", [[True]]
    yield "SELECT 1;SELECT 2", "one statement"
    yield "SELECT pg_sleep(2)", "permission denied"
    yield "SELECT pg_read_file('PG_VERSION')", "permission denied"
    yield "COPY (SELECT 42) TO STDOUT", "disabled"
    yield "SELECT 1/0", "division by zero"
    yield "CREATE TABLE events(id integer PRIMARY KEY, value text NOT NULL)", 0
    yield "INSERT INTO events SELECT i,'p4-'||i FROM generate_series(1,256) i", 256
    yield "INSERT INTO events VALUES (1,'duplicate')", "duplicate key"
    yield "SELECT count(*),sum(id),min(id),max(id) FROM events", [[256, 32896, 1, 256]]
    yield "CREATE VIEW first_ten AS SELECT * FROM events WHERE id<=10", 0
    yield (
        "SELECT a.id%3,count(*),sum(a.id) FROM first_ten a JOIN events b USING(id) GROUP BY 1 ORDER BY 1",
        [[0, 3, 18], [1, 4, 22], [2, 3, 15]],
    )
    yield (
        "WITH t AS (SELECT id,row_number() OVER(ORDER BY id DESC) n FROM events) SELECT * FROM t WHERE n<=2 ORDER BY n",
        [[256, 1], [255, 2]],
    )
    yield "BEGIN", 0
    yield "UPDATE events SET value=upper(value) WHERE id=1 RETURNING id,value", [[1, "P4-1"]]
    yield "SAVEPOINT before_delete", 0
    yield "DELETE FROM events WHERE id>10", 246
    yield "ROLLBACK TO before_delete", 0
    yield "COMMIT", 0
    yield "SELECT count(*),min(value) FROM events", [[256, "P4-1"]]
    yield "BEGIN", 0
    yield "INSERT INTO events VALUES (257,'p4')", 1
    yield "PREPARE TRANSACTION 'p4_test'", 0
    yield "SELECT gid FROM pg_prepared_xacts", [["p4_test"]]
    yield "SELECT count(*) FROM events", [[256]]
    yield "COMMIT PREPARED 'p4_test'", 0
    yield "SELECT count(*) FROM events", [[257]]
    yield "BEGIN", 0
    yield "DELETE FROM events", 257
    yield "PREPARE TRANSACTION 'p4_abort'", 0
    yield "ROLLBACK PREPARED 'p4_abort'", 0
    yield "SELECT count(*) FROM events", [[257]]
    yield "SELECT generate_series(1,10000)", "response limit"
    yield (
        "INSERT INTO events VALUES (501,'tail') RETURNING repeat('x',32710) AS a",
        "response limit",
    )
    yield "SELECT count(*) FROM events WHERE id=501", [[0]]
    yield "CREATE TABLE wal_test (i int, t text)", 0
    yield "BEGIN", 0
    yield "INSERT INTO wal_test SELECT i, repeat('x',480) FROM generate_series(1,3000) i", 3000
    yield "COMMIT", 0
    yield "SELECT count(*),sum(i) FROM wal_test", [[3000, 4501500]]
    yield "DROP TABLE wal_test", 0
    yield "BEGIN", 0
    yield "CREATE TABLE oversized(i int, t text)", 0
    yield "INSERT INTO oversized SELECT i,repeat('x',480) FROM generate_series(1,16000) i", "space"
    yield "ROLLBACK", 0
    yield "SELECT 42, to_regclass('public.oversized')", [[42, None]]
    yield (
        "SELECT '-32768'::int2,'-2147483648'::int4,'-9223372036854775808'::int8,'4294967295'::oid",
        [[-32768, -2147483648, -9223372036854775808, 4294967295]],
    )
    yield (
        """SELECT 'a"b'::text, 'c' || chr(10) || 'd', 'e'::varchar, NULL""",
        [['a"b', "c\nd", "e", None]],
    )
    yield "BEGIN", 0
    yield ":checkpoint", "finish the transaction"
    yield "ROLLBACK", 0
    yield ":checkpoint", []
    yield "SELECT count(*) FROM events", [[257]]
    yield "SELECT 42", [[42]]


def validate(sql, want, answer):
    got = answer
    if isinstance(answer, dict):
        got = answer["affected" if isinstance(want, int) else "rows"]
    require(
        (isinstance(want, str) and isinstance(got, str) and want in got) or want == got,
        f"{sql}: expected {want} got {str(got)[:180]}",
    )
    print(sql[:70], "=>", str(got)[:125], flush=True)


def digest():
    image = IMAGE.read_bytes()
    require(
        0 < len(image) < 8388608 and image[48:80].rstrip(b"\0") == VERSION.encode(),
        "wrong app size or version",
    )
    p4.check_recovery_support(image)
    require(
        (ROOT / "build/partition_table/partition-table.bin").read_bytes()
        == (ROOT / "build-fast/partition_table/partition-table.bin").read_bytes(),
        "partition change",
    )
    packed = (OUT / "catalog.deflate").read_bytes()
    require(
        packed in image and zlib.decompress(packed, -15) == (OUT / "ready.disk").read_bytes(),
        "emulated disk and embedded catalog differ",
    )
    require(
        IMAGE.stat().st_mtime_ns >= (OUT / "libserver.a").stat().st_mtime_ns,
        "relink the application against the new backend",
    )
    return hashlib.sha256(image).hexdigest()


def local():
    subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=ROOT / "pg/full",
        check=True,
    )
    for name in ("batch_test", "dispatch_test", "ram_fuzz"):
        subprocess.run(
            [
                "cc",
                "-g",
                "-O1",
                "-Wall",
                "-Werror",
                "-Ipg",
                "-Ipg/full",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                "-fno-omit-frame-pointer",
                f"pg/full/tests/{name}.c",
                "-o",
                OUT / name,
            ],
            check=True,
        )
        subprocess.run([OUT / name], check=True)
    tests = list(cases(12345))
    command = [
        "uv",
        "run",
        "--no-project",
        "--with",
        "unicorn==2.1.4",
        "python",
        "pg/full/rv.py",
        "ready",
        "serve",
    ]
    result = subprocess.run(
        command,
        input="".join(sql + "\n" for sql, _ in tests),
        text=True,
        capture_output=True,
        check=False,
    )
    (OUT / "local.log").write_text(result.stdout + result.stderr)
    result.check_returncode()
    replies = [
        json.loads(s) if s.startswith("{") else s[6:]
        for s in result.stdout.splitlines()
        if s.startswith(("{", "ERROR "))
    ]
    require(len(replies) == len(tests), "incomplete results, see .pg/full/local.log")
    for (sql, want), answer in zip(tests, replies):
        validate(sql, want, answer)
    fixture = (Path(__file__).with_name("bench.sql")).read_text()
    names = ["fixed", "select-only", "simple-update", "tpcb-like"]
    trace = fixture + "".join(f":bench {mode} 10 10901 1\n" for mode in names)
    trace += "SELECT count(*),sum(delta) FROM pgbench_history\n"
    bench = subprocess.run(command, input=trace, text=True, capture_output=True, check=True)
    (OUT / "bench-local.log").write_text(bench.stdout)
    require("ERROR" not in bench.stdout, "local SPI test failed")
    results = [json.loads(line) for line in bench.stdout.splitlines() if line.startswith("{")]
    measurements = [r for r in results if r["command"] == "BENCH"]
    require(
        [r["workload"] for r in measurements] == names
        and [r["sum"] for r in measurements] == [420, 0, 2418, 4836]
        and results[-1]["rows"] == [[20, 4836]],
        "local SPI verification failed",
    )
    print("PASS SPI workloads, synthetic emulator time excluded")
    sha = digest()
    (OUT / "verified").write_text(sha)
    print("PASS RV32", len(tests), "application", IMAGE.stat().st_size, sha)


def deploy(name, sha, from_legacy=False, legacy_v3=False):
    require(sha == digest() == (OUT / "verified").read_text(), "unverified image")
    if name == "B":
        a = json.loads((OUT / "A.json").read_text())
        require(
            a["sha256"] == sha and live("A")["boot_id"] == a["after"]["boot_id"], "A gate failed"
        )
    host, mac = BOARDS[name]
    b = p4.status(host)
    if (b["version"] == PREVIOUS) != from_legacy:
        raise RuntimeError("--from-legacy is required only for the pre-binding -wal firmware")
    recovery = p4.LEGACY if legacy_v3 else p4.RECOVERY
    if b["version"] in (check.VERSION, PREVIOUS, VERSION):
        prev = (
            check.status(name)
            if b["version"] == check.VERSION
            else live(name, version=b["version"])
        )
        require(prev["spare_version"] == recovery, "unexpected recovery, check --legacy-v3")
        print("Selecting recovery", name, prev["boot_id"], flush=True)
        p4.request(
            host,
            "/recover",
            b"",
            p4.sign(host, "/recover", b"", p4.KEY, mac=mac, legacy=from_legacy),
        )
        p4.wait_boot(host, prev, "recover")
    before = check.status(name, recovery)
    image = IMAGE.read_bytes()
    require(hashlib.sha256(image).hexdigest() == sha, "file changed")
    print("Signed OTA", name, sha, len(image), flush=True)
    p4.request(
        host, "/update", image, p4.sign(host, "/update", image, p4.KEY, mac=mac, legacy=legacy_v3)
    )
    p4.wait_boot(host, before, "update")
    return before


def hardware(name, sha, from_legacy=False, legacy_v3=False):
    before = deploy(name, sha, from_legacy, legacy_v3) if sha else None
    verify_running(name, sha, before)


def slow_query(name, query, size, *, allow_oom=False):
    sql = f"SELECT max(md5(repeat('x',{size})||g)) FROM generate_series(1,1000) g"
    try:
        query(sql)
    except RuntimeError as exc:
        # After the full suite the 1 MB expression can exhaust memory before
        # its deadline. The smaller case and fresh boot must actually cancel.
        error = str(exc)
        require(
            error.startswith("HTTP 400 canceling statement")
            or (allow_oom and error.startswith("HTTP 400 out of memory")),
            f"unexpected slow query response: {error}",
        )
    else:
        raise RuntimeError("slow query escaped the statement deadline")
    us = live(name)["pg"]["last_us"]
    print("PASS", size, error, us, "us", flush=True)
    return {"error": error, "elapsed_us": us}


def fresh_probe(name, query):
    boot = live(name)["boot_id"]
    query("CREATE TABLE probe_slow(x int)")
    try:
        query("INSERT INTO probe_slow VALUES(42)")
        timing = slow_query(name, query, 1000000)
        require(query("SELECT x FROM probe_slow")["rows"] == [[42]], "lost probe row")
        require(live(name)["boot_id"] == boot, "reset during probe")
        return timing
    finally:
        if live(name)["boot_id"] == boot:
            query("DROP TABLE probe_slow")


def verify_running(name, sha, before):
    host, mac = BOARDS[name]
    first = live(name)

    def query(sql):
        return p4.query(host, sql, mac=mac)

    # Empty body cannot start a flash write, even on a build missing the guard.
    check.rejected(host, "/update", b"", p4.sign(host, "/update", b"", p4.KEY, mac=mac), 403)
    print(name, json.dumps(first), flush=True)
    for path in ("/reboot", "/recover", "/sql", "/update", "/batch"):
        check.rejected(host, path, b"", {}, 403)
    body = b"SELECT 42"
    nonce = p4.request(host, "/challenge")
    other = BOARDS["B" if name == "A" else "A"][1]
    check.rejected(host, "/sql", body, p4.sign(host, "/sql", body, p4.KEY, mac=other), 403)
    check.rejected(
        host, "/sql", body, p4.sign(host, "/sql", body, p4.KEY, mac=mac, legacy=True), 403
    )
    require(p4.request(host, "/challenge") == nonce, "failed signature consumed challenge")
    print("PASS wrong-board and legacy signature rejection", flush=True)
    sig = p4.sign(host, "/sql", body, p4.KEY, mac=mac)
    check.rejected(host, "/sql", b"SELECT 43", sig, 400)
    require(p4.request(host, "/challenge") != nonce, "verified signature left challenge valid")
    check.rejected(host, "/sql", body, sig, 403)
    require(live(name)["pg"]["queries"] == first["pg"]["queries"], "unauthorized execution")
    sig = p4.sign(host, "/batch", body, p4.KEY, mac=mac)
    check.rejected(host, "/sql", body, sig, 403)
    check.rejected(host, "/batch", b"SELECT 43", sig, 400)
    check.rejected(host, "/batch", body, sig, 403)
    for bad in [
        b"SELECT 42\n",
        b"SELECT 1\n:bench fixed 1 1 1",
        b"\n".join([body] * (L.BATCH_COUNT + 1)),
    ]:
        check.rejected(host, "/batch", bad, p4.sign(host, "/batch", bad, p4.KEY, mac=mac), 400)
    require(live(name)["pg"]["queries"] == first["pg"]["queries"], "invalid batch executed")
    batch = b"\n".join(f"SELECT {i} + 7".encode() for i in range(L.BATCH_COUNT))
    got = json.loads(
        p4.request(host, "/batch", batch, p4.sign(host, "/batch", batch, p4.KEY, mac=mac))
    )
    require(
        [r["rows"] for r in got] == [[[7 + i]] for i in range(L.BATCH_COUNT)], "batch result order"
    )
    fail = b"BEGIN\nSELECT 1/0\nCOMMIT"
    check.rejected(host, "/batch", fail, p4.sign(host, "/batch", fail, p4.KEY, mac=mac), 400)
    require(query("ROLLBACK")["command"] == "ROLLBACK", "rollback after failed batch")
    require(
        live(name)["pg"]["queries"] == first["pg"]["queries"] + L.BATCH_COUNT + 3,
        "batch did not stop on error",
    )
    print("PASS signed batch framing, order and error stop")
    print("PASS management tamper, unsigned and replay rejection", flush=True)
    answers = []
    for sql, want in cases(first["boot_id"] % 100000):
        try:
            answer = query(sql)
        except RuntimeError as e:
            answer = str(e)
        validate(sql, want, answer)
        answers.append([sql, answer])
    require(live(name)["pg"]["auto_checkpoints"] > 0, "automatic checkpoint missing")
    overflow = b"\n".join(
        [b"SELECT repeat('x',32500)"] * 2
        + [b"INSERT INTO events VALUES (502,'batch') RETURNING repeat('y',900)"]
    )
    check.rejected(
        host, "/batch", overflow, p4.sign(host, "/batch", overflow, p4.KEY, mac=mac), 400
    )
    require(
        query("SELECT count(*) FROM events WHERE id=502")["rows"] == [[0]],
        "batch overflow committed",
    )
    plan = query("EXPLAIN (COSTS OFF) SELECT * FROM events WHERE id=29")["rows"]
    require(any("Scan" in row[0] for row in plan), "missing execution plan")
    print("EXPLAIN", plan, flush=True)
    slow_queries = {}
    for size in (1000000, 256000):
        slow_queries[size] = slow_query(name, query, size, allow_oom=size == 1000000)
        require(
            query("SELECT 42,count(*) FROM events")["rows"] == [[42, 257]],
            "session or data lost after slow query",
        )
    tested = live(name)
    require(tested["boot_id"] == first["boot_id"], "reset during test")
    print("Signed reboot", name, flush=True)
    p4.request(host, "/reboot", b"", p4.sign(host, "/reboot", b"", p4.KEY, mac=mac))
    p4.wait_boot(host, tested, "reboot")
    after = live(name)
    require(after["boot_id"] != tested["boot_id"], "no reset")
    require(
        query("SELECT 6*7,to_regclass('public.events')")["rows"] == [[42, None]],
        "reboot test",
    )
    slow_queries["fresh"] = fresh_probe(name, query)
    after = live(name)
    print("PASS", name, json.dumps(after), flush=True)
    (OUT / (name + ".json")).write_text(
        json.dumps(
            {
                "sha256": sha,
                "before": before,
                "first": first,
                "tested": tested,
                "slow_queries": slow_queries,
                "after": after,
                "results": answers,
                "plan": plan,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--board", choices=list(BOARDS))
    p.add_argument("--deploy")
    p.add_argument("--legacy-v3", action="store_true", help="allow original v3 recovery only")
    p.add_argument(
        "--from-legacy",
        action="store_true",
        help="allow one unbound /recover from the previous -wal build",
    )
    args = p.parse_args()
    if (args.from_legacy or args.legacy_v3) and not args.deploy:
        p.error("legacy flags require --deploy")
    if args.board:
        with hardware_lock():
            hardware(args.board, args.deploy, args.from_legacy, args.legacy_v3)
    elif args.deploy:
        p.error("choose board")
    else:
        local()
