# PostgreSQL 16.13 on the ESP32-P4

The standalone image calls PostgreSQL's `PostgresSingleUserMain` once in a FreeRTOS task. Signed HTTP delivers SQL to the running backend. PostgreSQL parses, resolves types and names against its catalogs, rewrites, plans and executes it locally. PostgreSQL manages heap files, B-tree indexes, transactions, visibility, shared buffers and WAL. A custom destination receiver serializes tuples. The Mac can disconnect between requests. See [current performance and recovery](../../README.md), [earlier signed batches](BATCH.md), [first tuning pass](PERFORMANCE.md) and [earlier subset](../README.md).

## Reproduce the local build

The tested app is `3.0.0-pg16.13-wal`. Use Bash, ESP-IDF v5.5.7 with its ESP32-P4 compiler and Python environment, Python 3.11+, uv, GNU make, a native C toolchain, bison, flex, curl, shasum and OpenSSL. We used macOS on Apple silicon. Configure ESP-IDF for this shell or set `P4_IDF_ENV` to its export script. The lab default is `~/p4-eth/env.sh`.

The firmware needs a public ECDSA P-256 control key at `main/control.pem`. For a build-only test, generate an ephemeral keypair and retain only the public half. Run this from a clean clone. **Do not deploy a throwaway key**. A device running such an image could no longer accept your signed recovery commands.

```bash
set -eo pipefail
export P4_IDF_ENV="$HOME/esp/esp-idf/export.sh"  # adjust for your installation
test ! -e main/control.pem
openssl ecparam -name prime256v1 -genkey -noout | openssl pkey -pubout > main/control.pem
pg/full/build.sh
python3 -m unittest test_control.ClientTest
(cd pg/full && python3 -m unittest discover -s tests)
```

For a real board, use the public key corresponding to its already provisioned management key instead. The default host key path is `~/p4-eth/private/control.key`. Keep it outside the checkout. Export its public part with `openssl pkey -in "$HOME/p4-eth/private/control.key" -pubout > main/control.pem` before building. A lab build in GCT uses `gctd open name=pg-build job=server cmd='pg/full/build.sh'`. The build only runs local checks and does not contact a board.

`pg/idf.sh` sources `~/p4-eth/env.sh` in Bash and changes back to this worktree. The build script performs these steps.

1. `pg/prepare.sh` checks the [PostgreSQL 16.13 release](https://ftp.postgresql.org/pub/source/v16.13/) archive against pinned SHA-256 `dc2ddbbd245c0265a689408e3d2f2f3f9ba2da96bd19318214b313cdd9797287`. It configures the original tree and prepares headers under `.pg/port`. `pg/reference.sh` builds a separate native installation, runs a host-only reference test and generates the upstream object manifests. Its disposable data directory is never flashed.
2. `pg/idf.sh -DP4_FULL=OFF build` produces the original subset build, target ABI flags and comparison partition table. `python3 pg/full/build.py --force` compiles the standalone backend, platform adapters and RAM disk using those flags. The static library lives in `.pg/full/libserver.a`. Use `--force` after header, configuration or toolchain changes. The release tarball, generated headers and manifest selection are version-specific.
3. `uv run --no-project --with unicorn==2.1.4 python pg/full/rv.py boot setup` runs the target bootstrap and post-bootstrap SQL on a generic RV32 CPU. Two fresh instances model two PostgreSQL processes. The bootstrap input uses 4-byte pointers and pass-by-reference float8. The setup runs PostgreSQL's system constraints, functions, end of pinned object allocation, system views, limited role grants and a freezing vacuum. It creates only template1, omitting extra databases, information_schema and other parts of initdb. It uses SQL_ASCII, C locale, GMT and a minimal timezone set. The output is a raw DEFLATE stream of a cleanly shut down, pointer-free target disk.
4. `pg/full/fast.sh` embeds this disk and links the application into `build-fast/dwsespp4.bin`. Linker relaxation is disabled for this large image. The target unpacks a private writable copy into PSRAM at boot. Never substitute an arm64 cluster or use this disk format as a portable backup.
5. `python3 pg/full/verify.py` tests the target server objects, RAM disk and response adapter under Unicorn. It checks image size, app version and partition equality, then records the app digest in `.pg/full/verified`. This does not exercise IDF, ROM decompression, real scheduling or the network. A rebuild can change the digest. Repeat verification for your own build.

The input archive and generated products stay in the ignored `.pg` and build directories. The cluster journal under `.pg/full` is live data. Preserve it before cleaning those directories.

## Signed board rollout

The public checkout excludes the operator's inventory. Create `.pg/boards.json` using the real DHCP addresses and expected lowercase base and Ethernet MACs before using hardware tools. Example values use documentation addresses.

```json
{
  "A": ["192.0.2.10", "02:00:00:00:00:0a"],
  "B": ["192.0.2.11", "02:00:00:00:00:0b"]
}
```

The hardware verifier checks the expected Ethernet MAC, base MAC, IP, device type, revision, IDF, RAM, flash and slot. Run one at a time. These commands reboot the selected device and clear its volatile tables. From a known experiment in `ota_0` the verifier first requests signed recovery, which selects the intact v3.0.0 image on `ota_1`. It also accepts an already verified v3 on `ota_1`. It uploads only the app to the inactive slot. It never writes the bootloader, partition table, provisioning images or eFuses.

```bash
digest=$(cat .pg/full/verified)
python3 pg/full/verify.py --board A --deploy "$digest"
# Inspect .pg/full/A.json before proceeding
python3 pg/full/verify.py --board B --deploy "$digest"
```

B additionally requires the same live A boot ID as the successful A report for that digest. Before DHCP confirmation the app requires a local SELECT returning 42 as the non-superuser p4. Boot failure while pending leaves IDF rollback available. The firmware itself returns 403 to a signed update aimed at ota_1 before any flash write. A signed `./p4.py HOST recover --mac MAC` selects the preserved v3 after checking its description. Never upload directly from `ota_0` or run the destructive provisioning test. If a board needs USB, stop changes on both. An interrupted transfer requires a fresh status and slot check.

The standalone management tool `p4.py` can be copied without the experiment directory. It uses Python 3 and the OpenSSL CLI. Set the IP address and Ethernet MAC for the device you intend to check. Signed commands support `--key PATH`.

```sh
./p4.py "$P4_A_IP" status --mac "$P4_A_MAC"
./p4.py "$P4_A_IP" sql "SELECT 6 * 7 AS answer" --mac "$P4_A_MAC"
```

`GET /status` includes heap sizes in bytes, network diagnostics, boot ID, recovery slot and PostgreSQL counters. The IP101 PHY uses GPIO51 reset and default P4 RMII pins. DHCP hostnames use `p4-` plus the last six Ethernet MAC digits. A signed `reboot` command clears volatile tables. Use `cluster.py recover` afterward to restore managed data.

## Embedded platform and limits

- `entry.c` initializes one backend. `build.py` takes upstream sources from the release manifests, excludes the main dispatcher, Unix IPC and latch implementations, and adapts stack/resource checks, interrupt polling, command input and result delivery in private generated copies. `ipc.c` implements process-local shared memory, semaphores and latches. Forked processes, background workers, networking from SQL and dynamic libraries are unavailable. This port has no postmaster, libpq listener or psql interface.
- `os/ram.c` provides private file operations for PostgreSQL. The link redirects OS symbols for the backend separately from firmware libc. The fixed disk holds up to 1,536 entries with 160-byte paths and 4,096 pages of 4 KiB. Flush calls have no durable effect. The entire writable disk including WAL, prepared transactions and table data disappears on reset. The filesystem supports the operations needed here, without general POSIX semantics or crash-safe writes.
- `postgresql.conf` uses 256 KiB shared buffers, 64 KiB work memory, 64 KiB WAL buffers, minimal WAL, 1 MiB segments, four prepared transactions and no autovacuum. Use bounded workloads. Long-running write tests can exhaust the file pool or PSRAM. This is an experimental single session. Errors on critical paths can require reboot.
- `session.c` installs a destination receiver and a statement allowlist. Signed requests arrive in one shared session with session authorization set to the non-superuser p4. DML, tables, indexes, views, transactions, PREPARE, EXECUTE, DEALLOCATE, EXPLAIN, SHOW, VACUUM and a few other operations are available. The CLI requires one ASCII statement up to 1,024 bytes. The response limit is 32 KiB. Booleans, nulls, integers and OIDs use JSON primitives. Other types use their PostgreSQL text representation. The board polls for cancellation after 1.8 seconds at interrupt checks. The HTTP task stops using an unresponsive worker after four seconds.
- A valid management signature is required for each request. Use only on a trusted LAN. The endpoint does not provide TLS, server identity authentication, multi-client isolation or protection from resource exhaustion by a key holder. No SQL listener is open on 5432. The signing key stays outside this worktree.

## Disk space, transactions and time

The `-load` build introduced die temperature reporting, larger batches and a manual signed `:checkpoint` command. The `-guard` build added automatic checkpoints, the OTA interlock and an output budget for RETURNING. The current `-wal` image also holds 512 of 4,096 disk pages for pg_wal. The RAM disk accepts an extension from other files only if at least 512 pages will remain free. Existing blocks, truncation and deletion remain usable. The reserve covers two 1 MiB segments and does not move the partitions.

Between requests the standalone worker checkpoints after 1 MiB of WAL growth, or after 256 KiB when the disk has at least 2,304 pages in use. It never starts maintenance inside an open or failed user transaction. A short internal transaction provides the resource owner for PostgreSQL's checkpoint code. The status counter `pg.auto_checkpoints` records successful automatic checkpoints. Long transactions still need bounded statements. The reserve and deferred cancellation reduce the risk of panic. They cannot guarantee recovery from every form of resource exhaustion. Roll back after a statement fails inside BEGIN. Keep an independent copy of critical data.

There is no SNTP service in this image. SQL clock values, including CURRENT_TIMESTAMP, normally start near the Unix epoch at boot and advance with uptime. They have no synchronization across boards or restarts. Supply application timestamps in the data if wall time matters. Timings use the board's monotonic microsecond timer or the host monotonic clock. The die temperature reported by `/status` is an internal sensor reading. We did not measure ambient temperature.

## Signed SQL batches

`/sql` still accepts a single statement. `/batch` accepts 1–128 statements separated by LF with no trailing LF. Each statement must contain 1–1,024 printable ASCII bytes. The whole request must fit in 8,192 bytes. The signature binds the nonce, path, length and SHA-256 of the exact request body. The board verifies the entire frame before execution. It then runs each statement in order, applying the ordinary SQL checks. It rejects benchmark commands in a batch.

The board returns a JSON array of ordinary results in a 64 KiB buffer. An error, a full response buffer or the 1.5 s deadline to start another statement stops the batch. Earlier commands may already have committed. Use explicit BEGIN and COMMIT for atomic changes. After a failure, inspect state and issue ROLLBACK if needed. Never blindly resubmit an uncertain write.

The fast client uses the ESP-IDF Python environment on this Mac with cryptography 44.0.3. It loads the existing private key locally, signs each request in process and can reuse a connection. Successful requests carry the next one-use challenge in an HTTP header. Each request still needs a signature. The cluster client falls back to the OpenSSL CLI when cryptography is absent. Keep only one client active on each board. A second challenge can invalidate the first.

```bash
P4PY="$HOME/.espressif/python_env/idf5.5_py3.12_env/bin/python"
(
  cd pg/full
  "$P4PY" - <<'PY'
from client import Client
from verify import live
live("A")
client = Client("A", keep=True)
try:
    print(client.batch(["SELECT 6*7", "SELECT current_user"]))
finally:
    client.close()
PY
)
```

## Two-node operation

`cluster.py` is a single coordinator running on the Mac. Both PostgreSQL backends store the same managed tables and perform their own transactions. They can serve local queries with no coordinator running. The coordinator is required to replicate a change, resolve an interrupted decision, select an up-to-date reader or restore data after reboot. There is no streaming WAL connection between the boards, consensus election or automatic catch-up daemon.

```bash
python3 pg/full/cluster.py read
python3 pg/full/cluster.py read p4_demo
python3 pg/full/cluster.py write '{"temperature":23,"old_key":null}'
python3 pg/full/cluster.py recover
```

For a new journal, `python3 pg/full/cluster.py apply pg/full/example.json` creates two tables and inserts their data in one two-phase transaction. These tables are already present on the tested pair. For subsequent changes omit the create field. Each table has an implicit integer id primary key. Column definitions are ordered name/type pairs of int, text or boolean. Upsert rows begin with the id. Delete takes a list of ids. For example, a file with the following contents changes sample 1 and removes row 9.

```json
[{"table":"p4_demo","upsert":[[1,"A",1,10]],"delete":[9]}]
```

The local coordinator lock serializes cooperating clients. Reserve the single SQL session on each board for the duration of a cluster operation. Recovery starts with ROLLBACK to release abandoned work. Avoid independent writes to managed tables, leaving open transactions, or running two coordinators. Writes require both nodes. Each prepares the mutations and its sequence marker together. A write can change up to 256 keys with at most 320 live keys. The client splits large statements and requests inside the transaction. After both acknowledge PREPARE, the coordinator synchronizes and atomically replaces `.pg/full/cluster.json` with the commit decision. It then commits both and checks their full history and data before reporting success. An error after a decision can mean that the transaction committed. Run recover and check the journal before retrying.

Recovery rolls back undecided managed GIDs, commits decided ones, checks each existing prefix and replays absent transactions. Direct SQL outside the coordinator is local to one board and is never journaled. Direct reads can observe a transient difference between the two commits. The coordinator checks reads against the journal and skips stale replicas. It cannot recover an erased or corrupt journal on its own. Keep a private backup of this file. The coordinator accepts different healthy firmware revisions during rollout. Deployment still requires the tested version. Each node needs compatible SQL and batch support.

At 400 entries the next write compacts the journal before proceeding. Use `python3 pg/full/cluster.py compact` to do this earlier. Compaction verifies the data and schema model, prepares replacement history on both participants, then atomically installs a short set of replay transactions with new GIDs. The last of these GIDs also names the prepared history change. Recovery uses the same durable decision rule across interruptions. Sequence numbers restart with the compacted prefix. This is a restore log, unsuitable for an immutable audit history. The previous log is kept in `.pg/full/cluster.previous.json` until the next compaction. Only the current journal is authoritative. Back up both on separate media. Compaction cannot extend the bounds on live data, tables or response sizes.

`python3 pg/full/cluster.py test` changes the six sample keys and temporary key, injects two coordinator interruptions and **reboots each board in turn**. It tests read failover and replay, including the example join if present. `python3 pg/full/timing.py` runs the 1,024-row diagnostic workload with a separate randomly named table and drops it.

## Performance runs

The tuned build uses an independent generated sdkconfig from sdkconfig.defaults plus speed.defaults. It executes instructions and reads constants from PSRAM, doubles L2 to 256 KiB and optimizes frequently executed translation units at -O2 with computed-goto expression dispatch. It disables statistics collection and process-title updates, and uses a low random page cost for the RAM filesystem. Keep the clock, partition layout and v3 bootloader unchanged. The ROM and IDF startup copy trade about 7.8 MB of free PSRAM for faster instruction access.

Run these from the worktree root with both standalone images verified, in GCT jobs in sequence. Never overlap jobs using the same node's signing challenge. The local and network tests create and remove their own benchmark relations. The replicated test commits sample keys and cleanup through the real coordinator. It requires 256 unused keys and ten free journal entries. The longer read test runs for 30 seconds each on prepared lookups and full table scans.

```sh
python3 pg/full/battery.py A
python3 pg/full/battery.py B
python3 pg/full/timing.py
python3 pg/full/pair.py
P4PY="$HOME/.espressif/python_env/idf5.5_py3.12_env/bin/python"
"$P4PY" pg/full/traffic.py
"$P4PY" pg/full/replicated.py
"$P4PY" pg/full/traffic.py --long
```

For the full runs, use the same Python environment with cryptography installed. Run the following sequentially with both nodes healthy, no other clients, and no pending transactions. The replay test applies 400 groups of 256 upserts per node with separate key and history tables. It calls the same replay path as recovery and issues no manual checkpoints. `sustain.py` checks the write ledger and reclaims history after at least 2,048 changes. Its timer includes those checks and vacuuming. The final 30-second point test uses the 128-statement request limit.

```sh
"$P4PY" pg/full/replay_test.py
"$P4PY" pg/full/traffic.py --sweep
"$P4PY" pg/full/sustain.py tpcb-like
"$P4PY" pg/full/sustain.py select-only
"$P4PY" pg/full/stream.py --seconds 4 --sizes 1 32 128 256 512 1024
# Repeat the best observed row throughput for two minutes
"$P4PY" pg/full/stream.py --seconds 120 --sizes 1024
pg/full/native.sh
"$P4PY" pg/full/flights.py
python3 pg/full/results.py --collect
```

`stream.py` uses a disposable relation on each board. Each update checks the prior generation, increments every row and prepares on both boards. The Mac flushes a separate decision file before commit, then reads every result back from both copies. There is no application write to the managed tables. Each participating node gets an independent cleanup attempt. An unreachable node may need a later check for the named stream GID. Hold the matching decision file until both finish. The ordinary coordinator deliberately restricts recovery to its own p4c_ GIDs.

The native reference builds stock PostgreSQL from the same verified tarball. It uses disposable data and a private Unix socket. Use `python3 pg/full/results.py` without flags to regenerate the charts from the published measurements. The collect flag replaces those measurements using local test output.

### NYC flight records

Run `pg/full/native.sh` after preparing the release. Then `python3 pg/full/flights.py --host-only` downloads the [Rdatasets CSVs](https://vincentarelbundock.github.io/Rdatasets/) for [nycflights13](https://github.com/tidyverse/nycflights13), verifies both SHA-256 digests and executes six reference queries in a disposable, socket-only database. The loader selects the entire January 2013 time slice, with eight fields per record. It preserves missing delays and uses the CSV row number as the primary key. The full year stays on the host.

Omit `--host-only` and use the Python environment with cryptography to run the physical test. Let it finish before starting another client. Each P4 first receives the complete month plus the carrier lookup. The script drops those tables and repeats the test with even flight IDs on A and odd IDs on B. It sends each query concurrently to both boards, including the simple lookup. For grouped counts, it combines every group before taking the top five. For individual delays, each shard's five longest suffice. All answers, including warmups, must match the native result in order. Each run uses randomly named disposable tables and checks the boot ID. These direct loads bypass the coordinator journal.

The [flight report](../../results/flights.json) contains hashes, SQL, reference answers and medians. Worker times include JSON generation. Round-trip times include signing, transport, decoding and the split merge where applicable. Page changes include WAL and catalog changes. Concurrent loads use separate clients. The host needs space for the source CSVs, a temporary database and the reference installation.

The signed `:bench WORKLOAD TX SEED BATCH` command is a local benchmark driver, separate from ordinary SQL. It accepts only fixed, select-only, simple-update or tpcb-like with integer arguments. Each timed iteration starts a real transaction, uses SPI against saved PostgreSQL plans, reads the selected value, checks affected counts and commits. Requests stop after about 700 ms or their transaction limit, whichever comes first. The response gives the actual completed count. Timed runs use one operation per transaction unless explicitly testing a 16-read batch. Arbitrary SQL is never passed to this driver. The host reconstructs deterministic deltas and random keys and checks the ledger after each run. The emulator clock is synthetic and excluded from all timing results. The fixture and workload definitions adapt PostgreSQL 16.13 src/bin/pgbench/pgbench.c to one branch, ten tellers and a thousand accounts. See [timings and scope](../../README.md).

## Attribution

PostgreSQL Database Management System. Portions copyright 1996–2026 PostgreSQL Global Development Group and 1994 The Regents of the University of California. Keep the [upstream license](../COPYRIGHT) with derived copies. The initializations and standalone entry follow PostgreSQL 16.13's src/bin/initdb/initdb.c, src/backend/bootstrap/bootstrap.c and src/backend/tcop/postgres.c. Unicorn is a local build and test dependency.
