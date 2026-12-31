"""Single coordinator for synchronous two-board replication of managed tables.

The only commit decision is durable inclusion of the GID and its mutations in
the journal. No write is acknowledged until both participants are checked.
The journal is also the source of data after PSRAM loss.
"""

import argparse
import fcntl
import http.client
import json
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import p4limits as L
from client import Client, batches, encode
from relations import plan
from verify import BOARDS, hardware_lock, OUT, p4, require
from verify import healthy as live

JOURNAL = p4.STATE / "cluster.json"
KEY = re.compile(r"[a-zA-Z0-9_.-]{1,48}")
GID = re.compile(r"p4c_[a-f0-9]{32}")
READ = "SELECT k,v FROM p4_kv ORDER BY k"
HISTORY = "SELECT seq,gid FROM p4_commits ORDER BY seq"
PREPARED = "SELECT gid FROM pg_prepared_xacts WHERE left(gid,4)='p4c_' ORDER BY gid"
SCHEMA = [
    "CREATE TABLE IF NOT EXISTS p4_commits(seq int PRIMARY KEY,gid text UNIQUE NOT NULL)",
    "CREATE TABLE IF NOT EXISTS p4_kv(k text PRIMARY KEY,v int NOT NULL)",
]


clients = {}


def request_group(name, statements):
    if name not in clients:
        try:
            clients[name] = Client(name, keep=True)
        except ModuleNotFoundError as exc:
            if not exc.name.startswith("cryptography"):
                raise
            clients[name] = None
    client = clients[name]
    if client:
        results = client.batch(statements)
    else:
        host, mac = BOARDS[name]
        body = encode(statements)
        results = json.loads(
            p4.request(host, "/batch", body, p4.sign(host, "/batch", body, p4.KEY, mac=mac))
        )
    require(len(results) == len(statements), "incomplete batch")
    return results


def issue(name, statements):
    return [r for group in batches(statements) for r in request_group(name, group)]


def sql(name, statement):
    return request_group(name, [statement])[0]["rows"]


def changes(mutations, table="p4_kv"):
    require(re.fullmatch(r"[a-z][a-z0-9_]{1,32}_kv", table), "bad key table")
    require(
        isinstance(mutations, dict) and 0 < len(mutations) <= L.MAX_KV_CHANGES,
        f"use 1..{L.MAX_KV_CHANGES} keys",
    )
    inserts, deletes = [], []
    for key, val in mutations.items():
        require(KEY.fullmatch(key), "invalid key")
        if val is None:
            deletes.append(f"'{key}'")
        else:
            require(type(val) == int and -(2**31) <= val < 2**31, "value must be int4 or null")
            inserts.append(f"('{key}',{val})")
    for prefix, values, suffix in [
        (f"INSERT INTO {table} VALUES ", inserts, " ON CONFLICT(k) DO UPDATE SET v=EXCLUDED.v"),
        (f"DELETE FROM {table} WHERE k IN (", deletes, ")"),
    ]:
        batch = []
        for value in values:
            if len(prefix) + len(",".join(batch + [value])) + len(suffix) > L.SQL_BYTES:
                yield prefix + ",".join(batch) + suffix
                batch = []
            batch.append(value)
        if batch:
            yield prefix + ",".join(batch) + suffix


def expected(log):
    state = {}
    for row in log:
        for k, v in row["mutations"].items():
            if v is None:
                state.pop(k, None)
            else:
                state[k] = v
    return [[k, v] for k, v in sorted(state.items())]


def load():
    if not JOURNAL.exists() and JOURNAL.with_suffix(".previous.json").exists():
        raise RuntimeError("Current journal missing. Restore it from backup before continuing.")
    log = json.loads(JOURNAL.read_text()) if JOURNAL.exists() else []
    require(len(log) <= L.MAX_COMMITS, "journal limit")
    for i, t in enumerate(log, 1):
        require(i == t["seq"] and GID.fullmatch(t["gid"]), "invalid journal")
        if t["mutations"] or ("relations" not in t and not (i == 1 and t.get("snapshot"))):
            list(changes(t["mutations"]))
    plan(log)
    require(len({t["gid"] for t in log}) == len(log), "duplicate GID")
    return log


def decide(log, *, path=JOURNAL):
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(log, f, sort_keys=True, indent=2)
        f.flush()
        os.fsync(f.fileno())
        if hasattr(fcntl, "F_FULLFSYNC"):
            fcntl.fcntl(f, fcntl.F_FULLFSYNC)
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def phase1(name, t, commands, prepare=True, *, prefix="p4"):
    require(re.fullmatch(r"[a-z][a-z0-9_]{1,32}", prefix), "bad table prefix")
    entries = ["BEGIN"]
    if t["mutations"]:
        entries.extend(changes(t["mutations"], prefix + "_kv"))
    entries.extend(commands.get(t["gid"], []))
    entries.append(f"INSERT INTO {prefix}_commits VALUES ({t['seq']},'{t['gid']}')")
    if prepare:
        entries.extend([f"PREPARE TRANSACTION '{t['gid']}'", PREPARED])
    else:
        entries.append("COMMIT")
    try:
        result = issue(name, entries)
        if prepare:
            require(
                result[-2]["command"] == "PREPARE TRANSACTION"
                and result[-1]["rows"] == [[t["gid"]]],
                "missing prepare",
            )
        else:
            require(result[-1]["command"] == "COMMIT", "missing commit")
    except Exception:
        sql(name, "ROLLBACK")
        raise


def proof(log):
    expected_data = [(HISTORY, [[t["seq"], t["gid"]] for t in log]), (READ, expected(log))]
    for table, rows in plan(log)[1].items():
        expected_data.append((f"SELECT * FROM public.{table} ORDER BY id", rows))
    return expected_data


def check(name, log, prefix=(), *, preflight=False):
    data = proof(log)
    commands = list(prefix)
    answers = []
    # Account for receiver metadata and stop before the 64 KiB reply bound.
    length = 2048
    for stmt, rows in data:
        need = len(json.dumps(rows)) + L.SQL_BYTES
        if length + need > L.BATCH_REPLY - 3500:
            answers.extend(issue(name, commands))
            commands = []
            length = 0
        commands.append(stmt)
        length += need
    answers.extend(issue(name, commands))
    if preflight and answers[1]["rows"]:
        return None
    if prefix and not preflight:
        require(answers[0]["command"] == "COMMIT PREPARED", "missing prepared commit")
    for (stmt, want), got in zip(data, answers[len(prefix) :], strict=True):
        require(got["rows"] == want, f"{name} mismatch in {stmt}")
    return data[1][1]


def sync(name, log):
    live(name)
    try:
        result = check(name, log, ["ROLLBACK", PREPARED], preflight=True)
        if result is not None:
            return result
    except RuntimeError as exc:
        # A fresh board has no relations, and an earlier decision may have
        # committed on only one participant. Recovery validates the prefix.
        if "does not exist" not in str(exc) and "mismatch in" not in str(exc):
            raise
    return recover(name, log)


def replay(name, rows, commands, *, prefix="p4"):
    written = 0
    for row in rows:
        phase1(name, row, commands, False, prefix=prefix)
        written += len(row["mutations"])
        if written >= 4096:
            # Reuse dead tuple space on a long catch-up without autovacuum.
            sql(name, f"VACUUM {prefix}_kv")
            written = 0


def recover(name, log):
    board = live(name)
    # Reserve each board's one session for this coordinator.
    sql(name, "ROLLBACK")
    committed = {row["gid"] for row in log}
    for (gid,) in sql(name, PREPARED):
        require(GID.fullmatch(gid), "unexpected GID")
        action = "COMMIT" if gid in committed else "ROLLBACK"
        print(name, action, "PREPARED", gid, flush=True)
        sql(name, f"{action} PREPARED '{gid}'")
    issue(name, SCHEMA)
    history = sql(name, HISTORY)
    require(len(history) <= len(log), "journal behind participant")
    if len(history) == len(log):
        return check(name, log)
    check(name, log[: len(history)])
    commands, _ = plan(log)
    replay(name, log[len(history) :], commands)
    if len(history) != len(log):
        print(name, "replayed", len(log) - len(history), "after boot", board["boot_id"], flush=True)
    return check(name, log)


def snapshot(log):
    """Create bounded replay transactions with fresh GIDs for the current state."""
    keys = expected(log)
    current = plan(log)[1]
    base = []

    def add(mutations=None, relations=None):
        entry = {
            "seq": len(base) + 1,
            "gid": "p4c_" + uuid.uuid4().hex,
            "mutations": mutations or {},
        }
        if relations:
            entry["relations"] = relations
        base.append(entry)

    for i in range(0, len(keys), L.MAX_KV_CHANGES):
        add(dict(keys[i : i + L.MAX_KV_CHANGES]))
    for entry in log:
        for part in entry.get("relations", []):
            if "create" not in part:
                continue
            table = part["table"]
            rows = current[table]
            width = L.MAX_TYPED_SQL - 1
            for i in range(0, max(1, len(rows)), width):
                create = {"table": table, "upsert": rows[i : i + width]}
                if not i:
                    create["create"] = part["create"]
                add(relations=[create])
    if not base:
        add()
    base[0]["snapshot"] = True
    require(expected(base) == keys and plan(base)[1] == current, "snapshot mismatch")
    return base


def compact(log):
    """Switch to a new replay prefix using the normal prepared decision rule."""
    require(log == load(), "journal changed")
    base = snapshot(log)
    if len(base) >= len(log):
        return log
    for name in BOARDS:
        sync(name, log)
    # Keep the previous valid history until the next successful compaction.
    decide(log, path=JOURNAL.with_suffix(".previous.json"))
    last = base[-1]
    marker = {"seq": last["seq"], "gid": last["gid"], "mutations": {}}
    # Existing replicas already hold the correct rows. Replace only their
    # markers. A fresh board will instead replay the entire compacted prefix.
    prefix = ["DELETE FROM p4_commits"] + [
        f"INSERT INTO p4_commits VALUES ({row['seq']},'{row['gid']}')" for row in base[:-1]
    ]
    try:
        for name in BOARDS:
            phase1(name, marker, {last["gid"]: prefix})
    except Exception:
        for name in BOARDS:
            recover(name, log)
        raise
    # A crash either side of this rename is resolved by ordinary recover().
    decide(base)
    for name in BOARDS:
        check(name, base, [f"COMMIT PREPARED '{last['gid']}'"])
    print("compacted", len(log), "entries into", len(base), flush=True)
    return base


def reserve(count):
    log = load()
    if len(log) + count > L.MAX_COMMITS:
        log = compact(log)
    require(len(log) + count <= L.MAX_COMMITS, "journal full after compaction")
    return log


def write(mutations, fault=None, relations=None):
    if mutations or relations is None:
        list(changes(mutations))
    log = reserve(1)
    t = {"seq": len(log) + 1, "gid": "p4c_" + uuid.uuid4().hex, "mutations": mutations}
    if relations is not None:
        t["relations"] = relations
    next_log = log + [t]
    commands, _ = plan(next_log)
    require(
        len(next_log) <= L.MAX_COMMITS and len(expected(next_log)) <= L.MAX_ROWS,
        "bounded demo log or key limit",
    )

    def prepare(name):
        phase1(name, t, commands)
        print(name, "prepared", t["gid"], flush=True)
        if fault:
            fault("prepare", name, t)

    def finish(name):
        commit = f"COMMIT PREPARED '{t['gid']}'"
        if fault:
            sql(name, commit)
            fault("commit", name, t)
            check(name, next_log)
        else:
            check(name, next_log, [commit])

    # Separate one-use challenges on A and B allow one outstanding request
    # per board. Join both participants before changing the decision.
    with ThreadPoolExecutor(max_workers=2) as pool:

        def both(fn):
            if fault:  # fixed order for tests stopping after just A
                for name in BOARDS:
                    fn(name)
            else:
                futures = [pool.submit(fn, name) for name in BOARDS]
                wait(futures)
                for future in futures:
                    future.result()

        both(lambda n: sync(n, log))
        try:
            both(prepare)
        except Exception:
            both(lambda n: recover(n, log))
            raise
        decide(next_log)
        both(finish)
    print("both committed", t["seq"], t["gid"], flush=True)
    return next_log


def read(preferred="A", table=None):
    log = load()
    if table:
        require(table in plan(log)[1], "unknown managed table")
    for name in (preferred, "B" if preferred == "A" else "A"):
        try:
            live(name, timeout=0.75)
            rows = check(name, log)
            if table:
                rows = sql(name, f"SELECT * FROM public.{table} ORDER BY id")
                require(rows == plan(log)[1][table], "read verification")
            return name, rows
        except (OSError, RuntimeError, http.client.HTTPException) as exc:
            print("skipping", name, str(exc)[:120], flush=True)
    raise RuntimeError("no synchronized participant")


class Interruption(BaseException):
    """Bypass exception cleanup to emulate coordinator loss."""


def exercise():
    # Use reserved sample keys only. Additional application keys are preserved.
    reserve(3)
    log = write({"A.1": 10, "A.2": 20, "A.3": 30, "B.1": 20, "B.2": 40, "B.3": 60, "temporary": 1})

    def before(stage, node, t):
        if stage == "prepare" and node == "A":
            raise Interruption()

    try:
        write({"A.1": 999}, before)
    except Interruption:
        pass
    require(load() == log and len(sql("A", PREPARED)) == 1, "missing undecided prepare")
    for name in BOARDS:
        recover(name, log)

    def after(stage, node, t):
        if stage == "commit" and node == "A":
            raise Interruption()

    try:
        write({"temporary": None, "A.2": 22}, after)
    except Interruption:
        pass
    log = load()
    require(sql("B", PREPARED) == [[log[-1]["gid"]]], "missing pending commit")
    require(check("A", log) != check("B", log[:-1]), "injection did not separate participants")
    for name in BOARDS:
        recover(name, log)
    log = write({"A.2": 20})
    report = {"seq": len(log), "rows": expected(log), "nodes": {}}
    for name in BOARDS:
        old = live(name)
        host, mac = BOARDS[name]
        p4.request(host, "/reboot", b"", p4.sign(host, "/reboot", b"", p4.KEY, mac=mac))
        time.sleep(0.5)  # Firmware waits 250 ms before resetting
        source, rows = read(name)
        require(source != name and rows == expected(log), "failover read")
        p4.wait_boot(host, old, "reboot")
        fresh = live(name)
        if clients.get(name):
            clients.pop(name).close()
        require(
            sql(name, "SELECT to_regclass('public.p4_kv')") == [[None]], "expected volatile loss"
        )
        require(recover(name, log) == rows, "failed catchup")
        print(
            "reboot",
            name,
            old["boot_id"],
            "->",
            fresh["boot_id"],
            "failover read from",
            source,
            flush=True,
        )
        report["nodes"][name] = {
            "before": old["boot_id"],
            "after": fresh["boot_id"],
            "read": source,
        }
    for name in BOARDS:
        require(not sql(name, PREPARED), "in-doubt transaction")
        check(name, log)
        totals = sql(
            name,
            "SELECT left(k,1),count(*),sum(v) FROM p4_kv WHERE k IN "
            "('A.1','A.2','A.3','B.1','B.2','B.3') GROUP BY 1 ORDER BY 1",
        )
        require(totals == [["A", 3, 60], ["B", 3, 120]], "aggregate mismatch")
        print(name, totals)
        report["nodes"][name]["totals"] = totals
        if {"p4_boards", "p4_demo"}.issubset(plan(log)[1]):
            join = sql(
                name,
                "SELECT b.board,count(*),sum(d.value) FROM p4_boards b "
                "JOIN p4_demo d USING(board) WHERE b.online GROUP BY b.board ORDER BY 1",
            )
            require(join == totals, "replicated join")
            print(name, "typed join", join)
            report["nodes"][name]["join"] = join
    (OUT / "cluster-test.json").write_text(json.dumps(report, indent=2))
    print("PASS two-phase commit, presumed abort, decided commit, read failover and replay")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["read", "write", "recover", "test", "apply", "compact"])
    ap.add_argument("mutations", nargs="?")
    args = ap.parse_args()
    with hardware_lock():
        if args.command == "test":
            exercise()
        elif args.command == "compact":
            compact(load())
        elif args.command == "read":
            print(read(table=args.mutations))
        elif args.command == "recover":
            for name in BOARDS:
                print(name, recover(name, load()))
        elif args.command == "apply":
            write({}, relations=json.loads(Path(args.mutations).read_text()))
        else:
            write(json.loads(args.mutations))
