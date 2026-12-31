"""Repeat the board's read-only pgbench script on an isolated native server."""

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from pgbench_wire import ACCOUNTS, CLIENTS, DDL, OUT, PG, script


def run(seconds):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    with tempfile.TemporaryDirectory(prefix="p4read-", dir="/tmp") as tmp:
        env.update(
            PGHOST=tmp,
            PGDATABASE="postgres",
            LC_ALL="C",
            DYLD_LIBRARY_PATH=str(PG / "lib"),
            LD_LIBRARY_PATH=str(PG / "lib"),
        )

        def call(exe, *args):
            return subprocess.check_output(
                [PG / "bin" / exe, *args], cwd=tmp, env=env, text=True
            ).strip()

        def sql(statement):
            return call("psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", statement)

        def stats():
            return list(
                map(
                    int,
                    sql(
                        "SELECT heap_blks_read,idx_blks_read,heap_blks_hit,idx_blks_hit "
                        "FROM pg_statio_user_tables WHERE relname='pgbench_accounts'"
                    ).split("|"),
                )
            )

        def trial(duration):
            return call(
                "pgbench",
                "-n",
                "-M",
                "simple",
                "-j",
                "2",
                "-c",
                str(CLIENTS),
                "-T",
                str(duration),
                "-P",
                "60",
                "--random-seed=10901",
                "-f",
                "work.sql",
            )

        Path(tmp, "work.sql").write_text(script(False))
        call("initdb", "-D", "db", "-N", "--locale=C", "--no-instructions")
        opts = (
            f"-k {tmp} -c listen_addresses='' -c shared_buffers=128MB "
            f"-c max_connections={CLIENTS + 10} -c fsync=off -c autovacuum=off"
        )
        call("pg_ctl", "-D", "db", "-l", "server.log", "-o", opts, "-w", "start")
        try:
            sql(";\n".join(DDL[:6]))
            sql(
                f"INSERT INTO pgbench_accounts SELECT i,1,i,'' FROM generate_series(1,{ACCOUNTS}) i"
            )
            sql("VACUUM ANALYZE pgbench_accounts")
            assert sql("SELECT sum(abalance) FROM pgbench_accounts") == str(
                ACCOUNTS * (ACCOUNTS + 1) // 2
            )
            assert "Index Scan" in sql("EXPLAIN SELECT abalance FROM pgbench_accounts WHERE aid=42")
            assert "number of failed transactions: 0" in trial(2)
            before = stats()
            print("Warmed account heap/index counters", before, flush=True)
            output = trial(seconds)
            print(output, flush=True)
            assert "number of failed transactions: 0" in output
            delta = [a - b for a, b in zip(stats(), before, strict=True)]
            count = int(re.search(r"actually processed: (\d+)", output)[1])
            assert count > 0 and delta[2] >= count and delta[3] >= count, delta
            result = dict(
                version=sql("SHOW server_version"),
                accounts=ACCOUNTS,
                clients=CLIENTS,
                threads=2,
                query_mode="simple",
                warmup_s=2,
                duration_target_s=seconds,
                transactions=count,
                failed=0,
                mean_ms=float(re.search(r"latency average = ([0-9.]+)", output)[1]),
                tps=float(re.search(r"tps = ([0-9.]+)", output)[1]),
                account_heap_reads=delta[0],
                account_index_reads=delta[1],
                account_heap_hits=delta[2],
                account_index_hits=delta[3],
                fsync=sql("SHOW fsync"),
                shared_buffers=sql("SHOW shared_buffers"),
            )
        finally:
            call("pg_ctl", "-D", "db", "-m", "fast", "-w", "stop")
        print(result)
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"native-read-{seconds}.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, choices=range(1, 601), default=600, metavar="1..600")
    run(parser.parse_args().seconds)
