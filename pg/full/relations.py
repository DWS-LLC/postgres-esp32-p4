"""Generate and validate deterministic relational changes before signing them."""

import json
import re

import p4limits as L

IDENT = re.compile("[a-z][a-z0-9_]{0,30}")
TYPES = {"int", "text", "boolean"}


def ensure(condition, why):
    if not condition:
        raise ValueError(why)


def literal(val, kind):
    if val is None:
        return "NULL"
    if kind == "boolean":
        ensure(type(val) == bool, "expected bool")
        return "true" if val else "false"
    if kind == "int":
        ensure(type(val) == int and -(2**31) <= val < 2**31, "expected int4")
        return str(val)
    ensure(
        type(val) == str and val.isascii() and val.isprintable() and "\\" not in val,
        "expected printable ASCII text without backslashes",
    )
    return "'" + val.replace("'", "''") + "'"


def apply(batch, state):
    """Return SQL and apply the same changes to a temporary verification model."""
    ensure(type(batch) == list and 1 <= len(batch) <= 8, "expected 1..8 table changes")
    statements = []
    for part in batch:
        ensure(set(part) <= {"table", "create", "upsert", "delete"}, "unknown change")
        name = part["table"]
        ensure(
            IDENT.fullmatch(name)
            and name.startswith("p4_")
            and name not in ("p4_kv", "p4_commits"),
            "use a new p4_ name",
        )
        if "create" in part:
            ensure(name not in state and len(state) < 16, "table exists or table budget exceeded")
            cols = part["create"]
            ensure(type(cols) == list and 1 <= len(cols) <= 12, "expected 1..12 column definitions")
            defs = ["id int PRIMARY KEY"]
            seen = {"id"}
            for key, kind in cols:
                ensure(IDENT.fullmatch(key) and key not in seen and kind in TYPES, "invalid column")
                seen.add(key)
                defs.append(f'"{key}" {kind}')
            state[name] = (cols, {})
            statements.append(f"CREATE TABLE public.{name} (" + ",".join(defs) + ")")
        ensure(name in state, "undeclared table")
        cols, rows = state[name]
        for key in part.get("delete", []):
            ensure(key is not None, "invalid deletion")
            statements.append(f"DELETE FROM public.{name} WHERE id=" + literal(key, "int"))
            rows.pop(key, None)
        updates = ",".join(f'"{key}"=excluded."{key}"' for key, _ in cols)
        for row in part.get("upsert", []):
            ensure(
                type(row) == list and len(row) == 1 + len(cols) and row[0] is not None,
                "invalid row",
            )
            vals = [literal(row[0], "int")] + [literal(v, c[1]) for v, c in zip(row[1:], cols)]
            statements.append(
                f"INSERT INTO public.{name} VALUES ("
                + ",".join(vals)
                + ") ON CONFLICT(id) DO UPDATE SET "
                + updates
            )
            rows[row[0]] = row
        ensure(
            len(rows) <= L.MAX_ROWS and len(json.dumps(list(rows.values()))) <= L.MAX_TYPED_JSON,
            "response budget exceeded",
        )
    ensure(
        0 < len(statements) <= L.MAX_TYPED_SQL and all(len(s) <= L.SQL_BYTES for s in statements),
        "SQL request budget exceeded",
    )
    return statements


def plan(log):
    state = {}
    commands = {}
    for t in log:
        if "relations" in t:
            commands[t["gid"]] = apply(t["relations"], state)
    return commands, {name: [rows[k] for k in sorted(rows)] for name, (_, rows) in state.items()}
