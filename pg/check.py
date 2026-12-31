#!/usr/bin/env python3
"""One regression suite for a local executable, emulator or signed hardware."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import p4

# Identity checks always use the operator's own untracked inventory.
inventory = p4.STATE / "boards.json"
BOARDS = json.loads(inventory.read_text()) if inventory.is_file() else {
    "A": ("unconfigured-a.invalid", ""),
    "B": ("unconfigured-b.invalid", ""),
}
if tuple(sorted(BOARDS)) != ("A", "B"):
    raise ValueError("Expected two boards named A and B in the state directory boards.json")
BOARDS = {name: tuple(BOARDS[name]) for name in ("A","B")}
if inventory.is_file():
    import ipaddress
    for ip, mac in BOARDS.values():
        ipaddress.IPv4Address(ip)
        if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
            raise ValueError("Use lowercase Ethernet MACs in the state directory boards.json")
    if any(len(set(pair))!=2 for pair in zip(*BOARDS.values())):
        raise ValueError("Board addresses and MACs must be distinct")
VERSION = "3.0.0-pg16.13-sub"

# ESP-IDF encodes the silicon revision as major * 100 + minor.
REV_MIN, REV_MAX = 301, 399


def supported_revision(revision):
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9]\.[0-9]{1,2}", revision):
        return False
    major, minor = map(int, revision.split("."))
    return REV_MIN <= major * 100 + minor <= REV_MAX


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def suite(query, marker):
    def expect(sql, rows=None, affected=None, error=None):
        try:
            answer = query(sql)
        except RuntimeError as exc:
            if error and error in str(exc):
                return
            raise
        require(not error, f"unexpected success for {sql}")
        if rows is not None:
            require(answer["rows"] == rows, f"{sql} returned {answer}, expected {rows}")
        if affected is not None:
            require(answer["affected"] == affected, f"{sql} returned {answer}")
        if rows is not None or affected is not None:
            print(sql[:80], "=>", json.dumps(answer, separators=(",", ":"))[:180], flush=True)

    expect("SELECT 6 * 7 AS answer", [[42]])
    expect(f"SELECT {marker}*7 + 3 AS challenge", [[marker*7+3]])
    expect("SELECT NULL IS NULL, false AND 1/0=0, NULL OR true, abs(-9), gcd(21,9)",
           [[True, False, True, 9, 3]])
    expect("SELECT length('ESP32'), 'P' || '4', 'a' < 'b', 17 % 5, 7 / 2",
           [[5, "P4", True, 2, 3]])
    expect("SELECT 1 WHERE false", [])
    expect("SELECT 1/0", error="division by zero")
    expect("SELECT 2147483647 + 1", error="out of range")
    expect("SELECT from;", error="syntax error")
    expect("SELECT 1; SELECT 2", error="one statement")
    expect("SELECT pg_sleep(2)", error="unsupported")
    expect("SELECT " + "abs(" * 30 + "2" + ")" * 30, error="deeply nested")
    expect("CREATE TABLE readings (id int, v integer, label text, ok boolean)", affected=0)
    expect("CREATE TABLE readings (a int)", error="duplicate table")
    expect("INSERT INTO readings VALUES (1,12,'a',true),(2,24,'bb',false),(3,NULL,'cc',true)", affected=3)
    expect("INSERT INTO readings (id,ok) VALUES (4,true)", affected=1)
    expect("INSERT INTO readings (id) VALUES (5), ('bad')", error="type mismatch")
    expect("UPDATE readings SET v = 12/(id-2)", error="division by zero")
    expect("SELECT * FROM readings ORDER BY id", [[1,12,"a",True],[2,24,"bb",False],[3,None,"cc",True],[4,None,None,True]])
    expect("SELECT id,v*2 AS doubled,coalesce(v,11) FROM readings WHERE ok AND (v>10 OR v IS NULL) ORDER BY id",
           [[1,24,12],[3,None,11],[4,None,11]])
    expect("CREATE TABLE devices (id int, name text)", affected=0)
    expect("INSERT INTO devices VALUES (3,'third'),(1,'first')", affected=2)
    expect("SELECT r.id,name,r.v FROM readings r JOIN devices d ON r.id=d.id ORDER BY 1",
           [[1,"first",12],[3,"third",None]])
    expect("SELECT r.id,name,r.v FROM readings r LEFT JOIN devices d ON r.id=d.id ORDER BY 1",
           [[1,"first",12],[2,None,24],[3,"third",None],[4,None,None]])
    expect("SELECT ok,count(*),count(v),sum(v),min(v),max(v) FROM readings GROUP BY ok ORDER BY 1",
           [[False,1,1,24,24,24],[True,3,1,12,12,12]])
    expect("UPDATE readings SET v=v+1,label=label||'x' WHERE id>=2", affected=3)
    expect("DELETE FROM readings WHERE label='a'", affected=1)
    expect("SELECT * FROM readings ORDER BY id DESC LIMIT 1 OFFSET 2", [[2,25,"bbx",False]])
    expect("SELECT sum(v),count(*) FROM readings WHERE id<0", [[None,0]])
    expect("CREATE TABLE samples (x int, y int)", affected=0)
    for group in range(16):
        values = ",".join(f"({i},{i*i})" for i in range(group*16, group*16+16))
        require(query("INSERT INTO samples VALUES "+values)["affected"] == 16, "batch insert")
    expect("SELECT count(*),sum(y),min(x),max(x) FROM samples", [[256,5559680,0,255]])
    expect("SELECT x,y FROM samples WHERE x%17=0 ORDER BY x DESC LIMIT 3",
           [[255,65025],[238,56644],[221,48841]])
    expect("SELECT sum(y) FROM samples WHERE x>=250", [[sum(i*i for i in range(250,256))]])
    expect("INSERT INTO samples VALUES (500,2147483647),(501,2147483647)", affected=2)
    expect("SELECT sum(y) FROM samples WHERE x>=500", [[4294967294]])
    expect("DROP TABLE devices", affected=0)
    expect("SELECT * FROM devices", error="unknown table")
    expect("SELECT 42 AS still_running", [[42]])


def local(command, test=suite):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        def query(sql):
            print(sql, file=proc.stdin, flush=True)
            result = proc.stdout.readline()
            require(result, f"backend exited during {sql}")
            if result.startswith("ERROR "):
                raise RuntimeError(result)
            return json.loads(result)
        try:
            test(query, 257)
        finally:
            proc.stdin.close()
        require(proc.wait() == 0, "local backend failed")
    print("PASS", command)


def status(name, version=VERSION):
    host, mac = BOARDS[name]
    board = p4.status(host)
    require(board["mac"] == mac and board["base_mac"] == mac and board["ip"] == host, "wrong board")
    require(board["version"] == version and board["chip"] == "esp32p4" and supported_revision(board["revision"])
            and board["idf"] == "v5.5.7" and board["psram_bytes"] == 33554432
            and board["flash_bytes"] == 33554432, "unexpected hardware or firmware")
    if version == VERSION:
        require(board["slot"] == "ota_0" and p4.recovery_spare(board) and board["pg"]["ready"] and not board["pending"],
                f"experiment or recovery mismatch {board}")
    else:
        require(p4.confirmed_recovery(board, legacy=version == p4.LEGACY), "unconfirmed recovery")
    print(name, json.dumps(board, separators=(",", ":")), flush=True)
    return board


def rejected(host, path, body, headers, code):
    try:
        p4.request(host, path, body, headers)
    except RuntimeError as exc:
        require(str(exc).startswith("HTTP " + str(code)), f"unexpected response {exc}")
    else:
        raise RuntimeError(f"unexpected acceptance of {path}")


def hardware(name, deploy, legacy_v3=False):
    host, mac = BOARDS[name]
    report = ROOT / f".pg/check-{name}.json"
    if deploy:
        image = p4.IMAGE.read_bytes()
        if not legacy_v3:
            p4.check_recovery_support(image)
        require(hashlib.sha256(image).hexdigest() == deploy and 0 < len(image) < 8*1024**2,
                "wrong image digest or size")
        if name == "B":
            gate = json.loads((ROOT / ".pg/check-A.json").read_text())
            require(gate["sha256"] == deploy and gate["after"]["boot_id"] == status("A")["boot_id"],
                    "A has not passed this image or has since rebooted")
        before = status(name, p4.LEGACY if legacy_v3 else p4.RECOVERY)
        headers = p4.sign(host, "/update", image, p4.KEY, mac=mac, legacy=legacy_v3)
        print("Signed OTA", name, len(image), deploy, flush=True)
        p4.request(host, "/update", image, headers)
        p4.wait_boot(host, before, "update")
    first = status(name)
    query = lambda sql: p4.query(host, sql, mac=mac)
    # No authorized /update in rejection tests. Keep the spare slot intact.
    for path in ("/update", "/reboot", "/sql", "/recover"):
        rejected(host, path, b"", {}, 403)
    body = b"SELECT 6*7"
    headers = p4.sign(host, "/sql", body, p4.KEY, mac=mac)
    rejected(host, "/sql", b"SELECT 6*8", headers, 400)
    rejected(host, "/sql", body, headers, 403)
    require(p4.status(host)["pg"]["queries"] == first["pg"]["queries"], "rejected SQL executed")
    print("PASS unsigned management, SQL tamper and replay checks", flush=True)
    suite(query, first["boot_id"] % 100000)
    tested = status(name)
    require(tested["boot_id"] == first["boot_id"] and tested["pg"]["pages"] >= 4,
            "unexpected reset or page count")
    print("Signed reboot", name, flush=True)
    p4.request(host, "/reboot", b"", p4.sign(host, "/reboot", b"", p4.KEY, mac=mac))
    p4.wait_boot(host, tested, "reboot")
    fresh = status(name)
    require(fresh["boot_id"] != tested["boot_id"] and fresh["pg"]["pages"] == 0, "reboot check")
    try:
        query("SELECT * FROM samples")
    except RuntimeError as exc:
        require("unknown table" in str(exc), "expected volatile table")
    else:
        raise RuntimeError("table survived reboot")
    require(query("SELECT 7*6 AS answer")["rows"] == [[42]], "reboot SELECT")
    query("CREATE TABLE p4_demo (board text, sample int, value int)")
    values = ",".join(f"('{name}',{i},{i*(10 if name=='A' else 20)})" for i in (1,2,3))
    query("INSERT INTO p4_demo VALUES "+values)
    demo = query("SELECT board,count(*),sum(value) AS total FROM p4_demo GROUP BY board")
    require(demo["rows"] == [[name, 3, 60 if name == "A" else 120]], "demo mismatch")
    after = status(name)
    require(after["boot_id"] == fresh["boot_id"], "unexpected reset")
    report.write_text(json.dumps(dict(sha256=deploy, first=first, tested=tested, after=after, demo=demo), indent=2))
    print("PASS", name, demo, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--board", choices=list(BOARDS), help="run signed tests and reboot one experiment board")
    ap.add_argument("--deploy", metavar="SHA256", help="first install this tested binary from recovery on ota_1")
    ap.add_argument("--legacy-v3", action="store_true", help="use original v3 recovery")
    ap.add_argument("command", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    if args.board:
        with p4.cluster_lock():
            hardware(args.board, args.deploy, args.legacy_v3)
    elif args.deploy:
        ap.error("choose a board")
    else:
        local(args.command or [str(ROOT / ".pg/host/pg")])
