"""Run the port's small fixture through native pgbench on an isolated Unix socket."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
pg = root / ".pg/native/pgsql"
data = root / "pg/full/bench.sql"
results = []
scripts = {
    "point": r"""\set aid random(1, 1000)
SELECT abalance FROM pgbench_accounts WHERE aid=:aid;
""",
    "mixed": r"""\set aid random(1, 1000)
\set tid random(1, 10)
\set delta random(-5000, 5000)
BEGIN;
UPDATE pgbench_accounts SET abalance=abalance+:delta WHERE aid=:aid;
SELECT abalance FROM pgbench_accounts WHERE aid=:aid;
UPDATE pgbench_tellers SET tbalance=tbalance+:delta WHERE tid=:tid;
UPDATE pgbench_branches SET bbalance=bbalance+:delta WHERE bid=1;
INSERT INTO pgbench_history(tid,bid,aid,delta,mtime) VALUES (:tid,1,:aid,:delta,CURRENT_TIMESTAMP);
COMMIT;
""",
}


def run():
    with tempfile.TemporaryDirectory(prefix="pgp4-", dir="/tmp") as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env.update(
            DYLD_LIBRARY_PATH=str(pg / "lib"),
            LD_LIBRARY_PATH=str(pg / "lib"),
            PGHOST=tmp,
            PGDATABASE="postgres",
            LC_ALL="C",
        )

        def cmd(exe, *args):
            return subprocess.check_output(
                [pg / "bin" / exe, *args], text=True, cwd=tmp, env=env, stderr=subprocess.STDOUT
            )

        def sql(query):
            return cmd("psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", query).strip()

        print(cmd("pgbench", "--version").strip(), flush=True)
        cmd("initdb", "-D", "db", "-N", "--locale=C", "--no-instructions")
        for fsync in ["off", "on"]:
            opts = f"-k {tmp} -c listen_addresses='' -c shared_buffers=32MB -c fsync={fsync} -c synchronous_commit=on -c autovacuum=off"
            cmd("pg_ctl", "-D", "db", "-l", "db.log", "-o", opts, "-w", "start")
            try:
                assert sql("show fsync") == fsync
                for clients in [1, 8]:
                    for name, script in scripts.items():
                        if fsync == "on" and name == "point":
                            continue
                        Path(tmp, "load.sql").write_text(script)
                        sql(
                            "DROP TABLE IF EXISTS pgbench_accounts,pgbench_branches,pgbench_tellers,pgbench_history"
                        )
                        sql(";\n".join(data.read_text().splitlines()))

                        def trial(sec, clients=clients):
                            return cmd(
                                "pgbench",
                                "-n",
                                "-M",
                                "prepared",
                                "-c",
                                str(clients),
                                "-j",
                                str(clients),
                                "-T",
                                str(sec),
                                "-f",
                                "load.sql",
                            )

                        def count(out):
                            assert "number of failed transactions: 0" in out, out
                            return int(
                                re.search(r"number of transactions actually processed: (\d+)", out)[
                                    1
                                ]
                            )

                        warm = trial(1)
                        out = trial(10)
                        total = count(out)
                        if name == "mixed":
                            assert int(
                                sql("select count(*) from pgbench_history")
                            ) == total + count(warm)
                            assert (
                                sql(
                                    "SELECT (SELECT sum(abalance) FROM pgbench_accounts)=sum(delta) AND (SELECT sum(tbalance) FROM pgbench_tellers)=sum(delta) AND (SELECT bbalance FROM pgbench_branches)=sum(delta) FROM pgbench_history"
                                )
                                == "t"
                            )
                        tps = float(re.search(r"tps = ([0-9.]+)", out)[1])
                        results.append(
                            {
                                "fsync": fsync,
                                "clients": clients,
                                "workload": name,
                                "seconds": 10,
                                "tx": total,
                                "tps": tps,
                            }
                        )
                        print(results[-1], flush=True)
                        (root / ".pg/full/reference.json").write_text(json.dumps(results, indent=2))
            finally:
                cmd("pg_ctl", "-D", "db", "-w", "-m", "fast", "stop")
    print("PASS native pgbench")


if __name__ == "__main__":
    run()
