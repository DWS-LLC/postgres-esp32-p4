#!/usr/bin/env bash
# Native, isolated reference only. No server listener or access to existing PGDATA.
set -euo pipefail
cd "$(dirname "$0")/../.pg"
prefix="$PWD/reference/pgsql"
cd postgresql-16.13
make -j8 -s
make -s install prefix="$prefix"
if [[ $(uname) == Darwin ]]; then export DYLD_LIBRARY_PATH="$prefix/lib"; fi
db=$(mktemp -d "$prefix/cluster.XXXXXX")
"$prefix/bin/initdb" -D "$db" -N --locale=C --wal-segsize=1 --no-instructions
du -sk "$db" "$db/base" "$db/pg_wal"
size "$prefix/bin/postgres"
timer=()
if [[ $(uname) == Darwin ]]; then timer=(/usr/bin/time -l); fi
${timer[@]+"${timer[@]}"} "$prefix/bin/postgres" --single -D "$db" -B 16 \
    -c max_connections=1 -c superuser_reserved_connections=0 -c autovacuum=off \
    -c max_worker_processes=0 -c max_wal_senders=0 -c wal_level=minimal \
    -c work_mem=64 -c min_wal_size=2MB -c max_wal_size=8MB postgres <<'SQL'
SELECT 6 * 7 AS answer;
SHOW shared_buffers;
SHOW shared_memory_size;
SELECT sum(allocated_size) AS allocated_bytes FROM pg_shmem_allocations;
CREATE TABLE p4_demo (board text, sample int, value int);
INSERT INTO p4_demo VALUES ('A',1,10),('A',2,20),('A',3,30);
SELECT board, count(*), sum(value) FROM p4_demo GROUP BY board;
SQL
