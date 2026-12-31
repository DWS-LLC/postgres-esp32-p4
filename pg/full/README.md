# PostgreSQL 16.13 on the ESP32-P4

The standalone image calls PostgreSQL's `PostgresSingleUserMain` once in a FreeRTOS task. Signed HTTP delivers SQL to the running backend. PostgreSQL parses, resolves types and names against its catalogs, rewrites, plans and executes it locally. PostgreSQL manages heap files, B-tree indexes, transactions, visibility, shared buffers and WAL. A custom destination receiver serializes tuples. The Mac can disconnect between requests. See [current performance and recovery](../../README.md), [earlier signed batches](BATCH.md), [first tuning pass](PERFORMANCE.md) and [earlier subset](../README.md).

## Reproduce the local build

This tree builds `3.0.0-pg16.13-bound`. The original performance runs used `3.0.0-pg16.13-wal`. The client, capacity and ten-minute pgbench tests below used `-bound`. Use Bash, ESP-IDF v5.5.7 with its ESP32-P4 compiler and Python environment, Python 3.11+, uv, GNU make, a native C toolchain, bison, flex, curl, shasum and OpenSSL. We used macOS on Apple silicon. Configure ESP-IDF for this shell or set `P4_IDF_ENV` to its export script. For new hardware start with the [blank-board USB quickstart](../../README.md#blank-board-usb-quickstart).

The firmware needs a public ECDSA P-256 control key at `main/control.pem`. For a build-only test, generate an ephemeral keypair and retain only the public half. Run this from a clean clone. **Do not deploy a throwaway key**. A device running such an image could no longer accept your signed recovery commands.

```bash
set -eo pipefail
source "$HOME/esp/esp-idf/export.sh"  # adjust for your installation
test ! -e main/control.pem
openssl ecparam -name prime256v1 -genkey -noout | openssl pkey -pubout > main/control.pem
pg/full/build.sh
python3 -m unittest test_control.ClientTest
(cd pg/full && python3 -m unittest discover -s tests)
```

For a real board, use the persistent P-256 key in the [operator state directory](#operator-state) or set `P4_KEY` to a private file outside the checkout. To rebuild, export the matching public part with `openssl pkey -in "$P4_KEY" -pubout -out main/control.pem`. Never overwrite the key that controls an installed board.

`pg/full/recovery.sh` builds a separate signed management app without PostgreSQL. `pg/full/build.sh` builds the database image. Both use the active IDF shell, or you can set `P4_IDF_ENV` to the export script before running them. The build stays local and performs these steps.

1. `pg/prepare.sh` checks the [PostgreSQL 16.13 release](https://ftp.postgresql.org/pub/source/v16.13/) archive against pinned SHA-256 `dc2ddbbd245c0265a689408e3d2f2f3f9ba2da96bd19318214b313cdd9797287`. It configures the original tree and prepares headers under `.pg/port`. `pg/reference.sh` builds a separate native installation, runs a host-only reference test and generates the upstream object manifests. Its disposable data directory is never flashed.
2. `pg/idf.sh -DP4_FULL=OFF build` produces the original subset build, target ABI flags and comparison partition table. `python3 pg/full/build.py --force` compiles the standalone backend, platform adapters and RAM disk using those flags. The static library lives in `.pg/full/libserver.a`. Incremental builds track GCC header dependencies, compiler flags and response files. Use `--force` for a full recompile. The build stops if it cannot place the SQL filter in `exec_simple_query` exactly once. The release tarball, generated headers and manifest selection are version-specific.
3. `uv run --no-project --with unicorn==2.1.4 python pg/full/rv.py boot setup` runs the target bootstrap and post-bootstrap SQL on a generic RV32 CPU. Two fresh instances model two PostgreSQL processes. The bootstrap input uses 4-byte pointers and pass-by-reference float8. The setup runs PostgreSQL's system constraints, functions, end of pinned object allocation, system views, limited role grants and a freezing vacuum. It creates only template1, omitting extra databases, information_schema and other parts of initdb. It uses SQL_ASCII, C locale, GMT and a minimal timezone set. The output is a raw DEFLATE stream of a cleanly shut down, pointer-free target disk.
4. `pg/full/fast.sh` embeds this disk and links the application into `build-fast/dwsespp4.bin`. Linker relaxation is disabled for this large image. The target unpacks a private writable copy into PSRAM at boot. Never substitute an arm64 cluster or use this disk format as a portable backup.
5. `python3 pg/full/verify.py` tests the target server objects, RAM disk and response adapter under Unicorn. It checks image size, the app descriptor version, the recovery route and name, and partition equality, then records the app digest in `.pg/full/verified`. This does not exercise IDF, ROM decompression, real scheduling or the network. A rebuild can change the digest. Repeat verification for your own build.

When both images are built, `python3 pg/full/usb.py` also runs the [compiled recovery selector](tests/recovery_rv.py) before it prints the flash plan. Two binaries with the same version string made different choices in the [physical install test and host replay](../../results/usb-install.md). The selector test uses the actual application and recovery files. It stops before any slot change. If verification fails, rebuild with `pg/full/build.sh` and rerun the plan.

Local verification also compiles three host tests with AddressSanitizer and UndefinedBehaviorSanitizer. The dispatch test simulates a late completion and a stopped worker. The filesystem test compares 100,000 seeded operations against temporary host files, including two open handles, holes, partial pages and truncation. It checks the WAL reserve separately. To replay a seed without building ESP-IDF, run these commands on macOS.

```sh
mkdir -p .pg/full
cc -O1 -g -Wall -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
  -fno-omit-frame-pointer pg/full/tests/ram_fuzz.c -o .pg/full/ram_fuzz
.pg/full/ram_fuzz 2654435769 25000
```

## Operator state

The inventory, current journal, previous journal, stream decisions and `cluster.lock` share a directory outside the checkout. The default is `~/.local/state/postgres-esp32-p4`. To override it, set `P4_STATE_DIR` to an absolute path outside the checkout for **every** command using this pair. Back up this directory on separate media. Keep a single coordinator host. A different state directory gives you a different lock and a different transaction history.

Before cleaning an older checkout, stop all hardware jobs and run `python3 pg/full/migrate.py` there with the updated tools. It locks both locations, copies the old `.pg/boards.json` and decisions from `.pg/full`, syncs the new files and verifies their bytes before removing the old copies. A conflicting destination stops migration. Inspect both histories before proceeding. Retire old tools after migration.

For a new pair, create the private directory with `mkdir -p -m 700 "$HOME/.local/state/postgres-esp32-p4"`. Put `boards.json` in that directory and limit it to the owner with `chmod 600`. The inventory must come from trusted provisioning records.

## Signed board rollout

Replace the example addresses in `boards.json` with each board’s DHCP address and expected lowercase Ethernet MAC. These boards use the same base and Ethernet MAC.

```json
{
  "A": ["192.0.2.10", "02:00:00:00:00:0a"],
  "B": ["192.0.2.11", "02:00:00:00:00:0b"]
}
```

The hardware verifier checks the expected Ethernet MAC, base MAC, IP, device type, revision, IDF, RAM, flash and slot. Run one at a time. These commands reboot the selected device and clear its volatile tables. From a known experiment in `ota_0` the verifier first requests signed recovery, which selects the recovery app on `ota_1`. It also accepts a board already running the confirmed `p4-recovery-1` app. It uploads only the app to the inactive slot. It never writes the bootloader, partition table, provisioning images or eFuses.

```bash
digest=$(cat .pg/full/verified)
python3 pg/full/verify.py --board A --deploy "$digest"
# Inspect .pg/full/A.json before proceeding
python3 pg/full/verify.py --board B --deploy "$digest"
```

On boards with **original v3.0.0 recovery only**, pass `--legacy-v3` to the deployment commands. Without that flag the verifier requires MAC-bound recovery and refuses a downgrade. Never replace a working recovery slot via USB.

For the one-time migration from `3.0.0-pg16.13-wal`, add `--from-legacy` alongside `--legacy-v3` to each command. This authorizes an unbound `/recover` only for that old version. The verifier uses the legacy `/update` format on v3.0.0 in `ota_1`. For the standalone `p4.py` tool, `--legacy-v3` permits an update or reboot in that recovery image. Legacy requests have no protection against forwarding to another old board with the same key. Perform the transition on a trusted LAN, then use the default signing mode. Pause coordinated writes until both boards understand the new signatures. Run `python3 pg/full/cluster.py recover` to restore managed tables.

B additionally requires the same live A boot ID as the successful A report for that digest. Before DHCP confirmation the app requires a local SELECT returning 42 as the non-superuser p4. Boot failure while pending leaves IDF rollback available. The firmware itself returns 403 to a signed update aimed at ota_1 before any flash write. A signed `./p4.py HOST recover --mac MAC` selects the preserved recovery image after checking its description. Never upload directly from `ota_0` or run the destructive provisioning test. If a board needs USB, stop changes on both. An interrupted transfer requires a fresh status and slot check.

The standalone management tool `p4.py` can be copied without the experiment directory. It uses Python 3 and the OpenSSL CLI. Set the IP address and Ethernet MAC for the device you intend to check. Signed commands support `--key PATH`.

```sh
./p4.py "$P4_A_IP" status --mac "$P4_A_MAC"
./p4.py "$P4_A_IP" sql "SELECT 6 * 7 AS answer" --mac "$P4_A_MAC"
```

`GET /status` includes heap sizes in bytes, network diagnostics, boot ID, recovery slot and PostgreSQL counters. The IP101 PHY uses GPIO51 reset and default P4 RMII pins. DHCP hostnames use `p4-` plus the last six Ethernet MAC digits. A signed `reboot` command clears volatile tables. Use `cluster.py recover` afterward to restore managed data.

## Cancellation and recovery tests

On 30 December 2026 both boards accepted the same `-bound` image, A first. The signed app occupied 7,881,072 bytes of an 8 MiB slot, leaving 507,536 bytes. Its SHA-256 was `3f9bfe551b41d888f0a90e9ac6d690dc81f8ba2fe42511e8a22cc98e86e3af90`. Both rejected unsigned, stale, wrong-board and old-format SQL requests. Each passed 57 SQL cases, the 128-item batch, a signed reboot and a replay of 16 journal entries. The join returned three rows per board with sums of 60 and 120 on both replicas. Both retained v3.0.0 on `ota_1`.

The hardware verifier uses `SELECT max(md5(repeat('x',1000000)||g)) FROM generate_series(1,1000) g`. It checks the existing rows after each error and checks that the boot ID stayed the same during each probe. Times below come from the PostgreSQL worker, in microseconds.

| Worker result | A | B |
| --- | ---: | ---: |
| 1,000,000 bytes after the SQL suite, out of memory | 217,634 | 219,963 |
| 256,000 bytes after the suite, canceled | 1,850,616 | 1,980,561 |
| 1,000,000 bytes after reboot, canceled | 2,605,450 | 2,596,518 |

A’s first run stopped at the memory error because the test expected only cancellation. We verified the data, adjusted the check and repeated the suite on the same boot. The fresh-boot probes ran after the signed reboot and before replay. Neither physical board reached the four-second HTTP timeout. The host dispatch test forces that path and verifies that the next request receives its own result. A stopped worker stays unavailable.

## Embedded platform and limits

- `entry.c` initializes one backend. `build.py` takes upstream sources from the release manifests, excludes the main dispatcher, Unix IPC and latch implementations, and adapts stack/resource checks, interrupt polling, command input and result delivery in private generated copies. `ipc.c` implements process-local shared memory, semaphores and latches. Forked processes, background workers, networking from SQL and dynamic libraries are unavailable. This port has no postmaster, libpq listener or psql interface.
- `os/ram.c` provides private file operations for PostgreSQL. The link redirects OS symbols for the backend separately from firmware libc. The fixed disk holds up to 1,536 entries with 160-byte paths and 4,096 pages of 4 KiB. Flush calls have no durable effect. The entire writable disk including WAL, prepared transactions and table data disappears on reset. The filesystem supports the operations needed here, without general POSIX semantics or crash-safe writes.
- `postgresql.conf` uses 256 KiB shared buffers, 64 KiB work memory, 64 KiB WAL buffers, minimal WAL, 1 MiB segments, four prepared transactions and no autovacuum. Use bounded workloads. Long-running write tests can exhaust the file pool or PSRAM. This is an experimental single session. Errors on critical paths can require reboot.
- `session.c` installs a destination receiver and a statement allowlist. Signed requests arrive in one shared session with session authorization set to the non-superuser p4. DML, tables, indexes, views, transactions, PREPARE, EXECUTE, DEALLOCATE, EXPLAIN, SHOW, VACUUM and a few other operations are available. The CLI requires one ASCII statement up to 1,024 bytes. The response limit is 32 KiB. Booleans, nulls, integers and OIDs use JSON primitives. Other types use their PostgreSQL text representation. The worker checks the 1.8 s cancellation deadline every 16 PostgreSQL interrupt checks. This is cooperative. An individual function can run past the deadline. At 4 s the HTTP task reports an unknown outcome. While `pg.finishing` is true it rejects new queries. The next status check or query consumes any late completion, discards its reply and reopens the session if the worker survived. Check the data before retrying. The fast client allows 6 s for a request, including up to 1.5 s to start the last item of a batch. See [the timeout settings](../p4pg.h).
- A valid management signature is required for each request. Use only on a trusted LAN. The endpoint does not provide TLS, server identity authentication, multi-client isolation or protection from resource exhaustion by a key holder. No SQL listener is open on 5432. The signing key stays outside this worktree.

## Disk space, transactions and time

The `-load` build introduced die temperature reporting, larger batches and a manual signed `:checkpoint` command. The `-guard` build added automatic checkpoints, the OTA interlock and an output budget for RETURNING. Starting with `-wal`, the RAM disk holds 512 of 4,096 disk pages for pg_wal. The RAM disk accepts an extension from other files only if at least 512 pages will remain free. Existing blocks, truncation and deletion remain usable. The reserve covers two 1 MiB segments and does not move the partitions.

Between requests the standalone worker checkpoints after 1 MiB of WAL growth, or after 256 KiB when the disk has at least 2,304 pages in use. It never starts maintenance inside an open or failed user transaction. A short internal transaction provides the resource owner for PostgreSQL's checkpoint code. The status counter `pg.auto_checkpoints` records successful automatic checkpoints. Long transactions still need bounded statements. The reserve and deferred cancellation reduce the risk of panic. They cannot guarantee recovery from every form of resource exhaustion. Roll back after a statement fails inside BEGIN. Keep an independent copy of critical data.

There is no SNTP service in this image. SQL clock values, including CURRENT_TIMESTAMP, normally start near the Unix epoch at boot and advance with uptime. They have no synchronization across boards or restarts. Supply application timestamps in the data if wall time matters. Timings use the board's monotonic microsecond timer or the host monotonic clock. The die temperature reported by `/status` is an internal sensor reading. We did not measure ambient temperature.

## Signed SQL batches

`/sql` still accepts a single statement. `/batch` accepts 1–128 statements separated by LF with no trailing LF. Each statement must contain 1–1,024 printable ASCII bytes. The whole request must fit in 8,192 bytes. The signed bytes are the lowercase Ethernet MAC, nonce, path, decimal byte length and lowercase SHA-256 of the exact request body, separated by LF. Reboot and recovery have an empty digest field. The firmware gets its MAC from the Ethernet driver. Both host signers use pinned inventory or an explicit `--mac`. Neither uses `/status` as a source of signing identity. The board verifies the entire frame before execution. It then runs each statement in order, applying the ordinary SQL checks. It rejects benchmark commands in a batch.

The board returns a JSON array of ordinary results in a 64 KiB buffer. An error, a full response buffer or the 1.5 s deadline to start another statement stops the batch. Earlier commands may already have committed. Use explicit BEGIN and COMMIT for atomic changes. After a failure, inspect state and issue ROLLBACK if needed. Never blindly resubmit an uncertain write.

The fast client uses the ESP-IDF Python environment on this Mac with cryptography 44.0.3. It loads the existing private key locally, signs each request in process and can reuse a connection. Successful requests carry the next one-use challenge in an HTTP header. Each request still needs a signature. The cluster client falls back to the OpenSSL CLI when cryptography is absent. Keep only one client active on each board. Reading `/challenge` returns the current nonce without changing it. Only a verified signature rotates the nonce during a boot, even if the subsequent body check fails. All hardware tools take `cluster.lock` before issuing signed commands. Use the same lock in custom scripts.

```bash
P4PY=$(command -v python3)
(
  cd pg/full
  "$P4PY" - <<'PY'
from client import Client
from verify import hardware_lock, live
with hardware_lock():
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

The local coordinator lock serializes cooperating clients. Reserve the single SQL session on each board for the duration of a cluster operation. Recovery starts with ROLLBACK to release abandoned work. Avoid independent writes to managed tables, leaving open transactions, or running two coordinators. Writes require both nodes. Each prepares the mutations and its sequence marker together. A write can change up to 256 keys with at most 320 live keys. The client splits large statements and requests inside the transaction. After both acknowledge PREPARE, the coordinator synchronizes and atomically replaces `cluster.json` in the state directory with the commit decision. It then commits both and checks their full history and data before reporting success. An error after a decision can mean that the transaction committed. Run recover and check the journal before retrying.

Recovery rolls back undecided managed GIDs, commits decided ones, checks each existing prefix and replays absent transactions. Direct SQL outside the coordinator is local to one board and is never journaled. Direct reads can observe a transient difference between the two commits. The coordinator checks reads against the journal and skips stale replicas. It cannot recover an erased or corrupt journal on its own. Keep a private backup of this file. The coordinator accepts different healthy firmware revisions during rollout. Deployment still requires the tested version. Each node needs compatible signing, SQL and batch support.

At 400 entries the next write compacts the journal before proceeding. Use `python3 pg/full/cluster.py compact` to do this earlier. Compaction verifies the data and schema model, prepares replacement history on both participants, then atomically installs a short set of replay transactions with new GIDs. The last of these GIDs also names the prepared history change. Recovery uses the same durable decision rule across interruptions. Sequence numbers restart with the compacted prefix. This is a restore log, unsuitable for an immutable audit history. The previous log is kept in `cluster.previous.json` in that directory until the next compaction. Only the current journal is authoritative. Back up both on separate media. Compaction cannot extend the bounds on live data, tables or response sizes.

`python3 pg/full/cluster.py test` changes the six sample keys and temporary key, injects two coordinator interruptions and **reboots each board in turn**. It tests read failover and replay, including the example join if present. `python3 pg/full/timing.py` runs the 1,024-row diagnostic workload with a separate randomly named table and drops it.

## Performance runs

The tuned build uses an independent generated sdkconfig from sdkconfig.defaults plus speed.defaults. It executes instructions and reads constants from PSRAM, doubles L2 to 256 KiB and optimizes frequently executed translation units at -O2 with computed-goto expression dispatch. It disables statistics collection and process-title updates, and uses a low random page cost for the RAM filesystem. Keep the clock, partition layout and v3 bootloader unchanged. The ROM and IDF startup copy trade about 7.8 MB of free PSRAM for faster instruction access.

Run these from the worktree root with both standalone images verified, one command at a time. Never overlap jobs using the same node's signing challenge. The local and network tests create and remove their own benchmark relations. The replicated test commits sample keys and cleanup through the real coordinator. It requires 256 unused keys and ten free journal entries. The longer read test runs for 30 seconds each on prepared lookups and full table scans.

```sh
python3 pg/full/battery.py A
python3 pg/full/battery.py B
python3 pg/full/timing.py
python3 pg/full/pair.py
P4PY=$(command -v python3)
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
# Repeat the largest transaction from the original sweep for two minutes
"$P4PY" pg/full/stream.py --seconds 120 --sizes 1024
pg/full/native.sh
"$P4PY" pg/full/flights.py
python3 pg/full/results.py --collect
```

`stream.py` uses a disposable relation on each board. Each update checks the prior generation, increments every row and prepares on both boards. The Mac flushes a separate decision file before commit, then reads every result back from both copies. There is no application write to the managed tables. Each participating node gets an independent cleanup attempt. An unreachable node may need a later check for the named stream GID. The client deletes its decision file only after both participants finish cleanup. If either fails, keep the file until both participants have been checked and any prepared transaction resolved. The ordinary coordinator deliberately restricts recovery to its own p4c_ GIDs.

The native reference builds stock PostgreSQL from the same verified tarball. It uses disposable data and a private Unix socket. Use `python3 pg/full/results.py` without flags to regenerate the charts from the published measurements. The collect flag replaces those measurements using local test output.

### Connection and throughput tests

We used the IDF Python environment with `cryptography` on both `-bound` boards. Run each command from the root, one at a time. These tools acquire the same exclusive lock as the coordinator. They check the boot IDs, guard memory, reconcile the managed data, and use disposable tables.

```sh
P4PY=$(command -v python3)
"$P4PY" pg/full/capacity.py stream --seconds 5 --rounds 3
"$P4PY" pg/full/capacity.py clients --seconds 5
"$P4PY" pg/full/capacity.py queue --seconds 5
"$P4PY" pg/full/capacity.py throughput --seconds 8
"$P4PY" pg/full/capacity.py replication --seconds 6
```

Compare `.pg/full/capacity-TEST.json` with the corresponding file under [results/capacity](../../results/capacity). The rates count completed work. The last request may finish after the nominal duration. For simultaneous streams, the denominator runs from the first start to the last completion.

- `stream` rotates the order of three modes over three rounds. Each increments 32 rows on both boards, syncs the decision and compares every returned row. `fast` signs in process, keeps the connection and uses the returned challenge. `reconnect` signs in process but opens fresh connections and fetches each challenge. `openssl` uses the same reconnect path and launches the OpenSSL CLI per signature. Pool the counts and durations for each mode. The reconnect difference includes the extra challenge request.
- `clients` checks seven live keep-alive sockets and observes which closes when an eighth opens. The signed read test uses one, two, four and seven connections per board. In the serialized case one coordinator passes the current challenge to each connection in turn. Independent readers fetch their own challenges. The test counts HTTP 403 signature rejections separately and never retries a failed statement. The p95 covers successful requests only.
- `queue` runs one host task per reader with one outstanding lookup each. A FIFO queue feeds a single connection per board, up to 128 prepared statements per request. Each task verifies the square of the key it requested. Latency includes queueing, transport and the reply. Every reader must make progress and the counts can differ by at most one per board.
- `throughput` runs the saved-plan benchmarks and two signed SQL workloads. `worker_tps` uses PostgreSQL’s internal timer. `wall_tps` includes the driver, maintenance and HTTP. The best chunk is a short sample. A batch of 16 operations incurs one commit. Each full scan returns 1,000 rows.
- `replication` increases the disposable stream to 2,560 rows. The row cap keeps the verification read within the reply buffer. The coordinator’s managed tables still have their own smaller limits.

### Stock pgbench through a private adapter

Run `pg/prepare.sh` and `pg/full/native.sh` to install the pinned native PostgreSQL 16.13 tools. The latter also runs the separate Mac benchmarks. On a Mac with the two boards configured, invoke the comparison from the repository root.

```sh
python3 -u pg/full/pgbench_wire.py --seconds 600
```

[pgbench_wire.py](pgbench_wire.py) starts a separate stock `pgbench` process for each board. Each uses `-n -M simple -j 2 -c 100 -T 600 --random-seed=10901 -f work.sql` after a two-second warmup. The two workloads run independently. The timer covers the response to the last outstanding transaction and excludes initial connection setup. A short trial can spend longer draining the mixed queue than admitting work.

The adapter accepts only the simple frontend messages needed for these two scripts on temporary Unix sockets inside private directories. It checks each statement, argument range and transaction sequence. It has no TCP listener. Each board has one signed HTTP connection and one PostgreSQL session. The 100 connections terminate on the Mac. PostgreSQL on the board parses and plans the actual SQL and returns each result.

Both databases start with 16,000 accounts, ten tellers and one branch. The account table includes an 84-character filler and uses fillfactor 80. The loader requires a primary-key index scan. A stores the account ID as its initial balance so the host can verify every random read. The adapter waits 1 ms to group up to 100 literal SELECTs in one signed message. Each executes in its own transaction. B starts at zero. The adapter holds the backend for one writer from BEGIN through COMMIT. Each of the seven commands requires a separate signed round trip. The host checks every balance read, history count, sums of account IDs and deltas, and final account, branch and teller totals. This test exercises local transactions on B, without replication.

The [recorded run](../../results/capacity/pgbench.json) includes counts, mean latency, TPS, disk use and die temperature samples. The [RDS baseline](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/) used the built-in pgbench workloads at scale 1,000, before AWS added idle connections. We matched the client count, thread count, query mode and target duration. The custom scripts reduce the key ranges, and the P4s have volatile storage, a different transport and a single backend. We did not run a matching RDS instance.

### Matched native read test

After `pg/full/native.sh`, run `python3 pg/full/mac_read.py --seconds 600` on the Mac. It uses the exact read script in `pgbench_wire.py`, 16,000 accounts, the same random seed, 100 clients, two threads, simple queries and a two-second warmup. It starts an isolated PostgreSQL process with a private Unix socket, 128 MiB of shared buffers, fsync off and autovacuum off. The client opens 100 database sessions directly. On the P4 those connections end at the host adapter, which groups up to 100 reads per request.

Compare `.pg/full/native-read-600.json` with the [recorded run](../../results/capacity/native-read.json). The heap and index read counters are differences from the end of warmup. Zero reads means PostgreSQL served requests for those relations from shared buffers. The Mac result counts pgbench completions. The P4 adapter additionally checks every balance. The native script never contacts the boards.

### NYC flight records

Run `pg/full/native.sh` after preparing the release. Then `python3 pg/full/flights.py --host-only` downloads the [Rdatasets CSVs](https://vincentarelbundock.github.io/Rdatasets/) for [nycflights13](https://github.com/tidyverse/nycflights13), verifies both SHA-256 digests and executes six reference queries in a disposable, socket-only database. The loader selects the entire January 2013 time slice, with eight fields per record. It preserves missing delays and uses the CSV row number as the primary key. The full year stays on the host.

Omit `--host-only` and use the Python environment with cryptography to run the physical test. Let it finish before starting another client. Each P4 first receives the complete month plus the carrier lookup. The script drops those tables and repeats the test with even flight IDs on A and odd IDs on B. It sends each query concurrently to both boards, including the simple lookup. For grouped counts, it combines every group before taking the top five. For individual delays, each shard's five longest suffice. All answers, including warmups, must match the native result in order. Each run uses randomly named disposable tables and checks the boot ID. These direct loads bypass the coordinator journal.

The [flight report](../../results/flights.json) contains hashes, SQL, reference answers and medians. Worker times include JSON generation. Round-trip times include signing, transport, decoding and the split merge where applicable. Page changes include WAL and catalog changes. Concurrent loads use separate clients. The host needs space for the source CSVs, a temporary database and the reference installation.

The signed `:bench WORKLOAD TX SEED BATCH` command is a local benchmark driver, separate from ordinary SQL. It accepts only fixed, select-only, simple-update or tpcb-like with integer arguments. Each timed iteration starts a real transaction, uses SPI against saved PostgreSQL plans, reads the selected value, checks affected counts and commits. Requests stop after about 700 ms or their transaction limit, whichever comes first. The response gives the actual completed count. Timed runs use one operation per transaction unless explicitly testing a 16-read batch. Arbitrary SQL is never passed to this driver. The host reconstructs deterministic deltas and random keys and checks the ledger after each run. The emulator clock is synthetic and excluded from all timing results. The fixture and workload definitions adapt PostgreSQL 16.13 src/bin/pgbench/pgbench.c to one branch, ten tellers and a thousand accounts. See [timings and scope](../../README.md).

## Attribution

The original port and tools are copyright 2026 DWS Engineering LLC under [MITNC-1.1](../../LICENSE). Third-party material retains its own terms.

PostgreSQL Database Management System. Portions copyright 1996–2026 PostgreSQL Global Development Group and 1994 The Regents of the University of California. Keep the [upstream license](../COPYRIGHT) with derived copies. The initializations and standalone entry follow PostgreSQL 16.13's src/bin/initdb/initdb.c, src/backend/bootstrap/bootstrap.c and src/backend/tcop/postgres.c. Unicorn is a local build and test dependency.
