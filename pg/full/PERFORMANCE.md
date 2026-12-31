# PostgreSQL on two ESP32-P4s · tuned results

These measurements describe the earlier `-fast` image. For the subsequent `-batch` image see [hardware, network and replication results](BATCH.md).

Measured on physical boards A and B, 2026-12-30. [Build and test commands](README.md) · [original standalone baseline](RESULTS.md) · [research page](https://research.dws.rip/p4)

## What a transaction means here

These are short, warmed measurements of an embedded port on a volatile RAM disk. They establish observed rates for the specified workloads. They do not establish an absolute maximum, a long-running steady state, or performance with durable storage. Both boards ran the upstream PostgreSQL 16.13 standalone backend, one FreeRTOS task per board. The network service accepts signed HTTP. No stock pgbench client, pgwire service or official TPC result is involved.

The tuned build uses IDF PSRAM XIP, 256 KiB L2, compiler performance optimization, selective -O2 for the backend, computed-goto expression dispatch and the GUCs in postgresql.conf. The 400 MHz CPU clock and 200 MHz PSRAM configuration stayed unchanged. Tuning was measured as a package. The individual effects were not isolated.

### Ordinary signed SQL

The 1,024-row fixture in timing.py is the same as the baseline. Values are medians of seven correct results per query. Times cover the board's standalone request loop including result encoding and exclude HTTP and signing.

| Query | Original A | Tuned A | Original B | Tuned B |
|---|---:|---:|---:|---:|
| SELECT 6*7 | 7.866 ms | 1.151 ms | 7.848 ms | 1.149 ms |
| Count, sum, min, max | 19.377 ms | 6.240 ms | 19.373 ms | 6.105 ms |
| Filter, sort, limit three | 20.048 ms | 6.046 ms | 20.002 ms | 6.094 ms |
| Group, sum and order | 26.248 ms | 8.722 ms | 26.269 ms | 8.678 ms |

A separate point lookup used the primary-key index of a 1,000-account table. After one warmup, 12 individually signed requests gave these medians.

| Query method | A worker | A end to end | B worker | B end to end |
|---|---:|---:|---:|---:|
| SQL text | 2.275 ms | 25.787 ms | 2.276 ms | 25.925 ms |
| PREPARE then EXECUTE | 1.410 ms | 25.573 ms | 1.409 ms | 26.933 ms |

Preparing the lookup saved work in the backend. The challenge, host signing, HTTP and signature verification dominate the individual request time. No authentication checks were removed.

## Local transactions

The driver in bench.c adapts PostgreSQL's built-in pgbench scripts for SPI with saved generic plans. One branch, ten tellers and 1,000 accounts with fixed-width padding fit the P4. The initial account balance is zero. The test uses a deterministic xorshift32 sequence with one branch, random account and teller IDs and deltas from −5,000 through 5,000. This differs from pgbench scale factor 1, which has 100,000 accounts. No parallel workers, autovacuum or disk fsync. WAL and transaction work occur on the board.

Every timed transaction calls StartTransactionCommand, executes its statements via SPI, checks row counts and the returned integer and runs CommitTransactionCommand. The clock includes the per-transaction snapshot, SPI connection, input generation, result check and commit. It excludes one-time preparation, outer command dispatch, signing and network time. The driver reports completed iterations per chunk, with a time cap. Rates divide total transactions by summed elapsed microseconds across chunks for at least three seconds per test per board. Two warmup transactions per workload are verified separately.

| Workload | Timed transactions A / B | A TPS | B TPS |
|---|---:|---:|---:|
| Cached constant SELECT 6*7, no table | 34,816 / 34,816 | 11,493.82 | 11,460.56 |
| Select-only, one random indexed lookup | 14,336 / 14,336 | 4,615.23 | 4,626.92 |
| Select-only, 16 random lookups per transaction | 1,429 / 1,433 | 407.74 | 408.79 |
| Simple-update, three statements | 2,688 / 2,688 | 881.71 | 881.28 |
| TPC-B-like, five statements | 1,664 / 1,664 | 519.59 | 519.40 |

The 16-lookup run processed 6,523.91 and 6,540.64 lookups/s. Each group committed once. Simple-update updates the account, reads its new balance and inserts history. TPC-B-like also updates the teller and branch. The host replayed the random sequence independently and checked every batch checksum, all 1,000 balances, ten tellers, the branch and history counts and sums. Each board produced 4,356 history rows including warmups. Total delta was −251,076 on A and −195,603 on B. Differences in the number of earlier read batches advance the seeds differently.

## Concurrent streams and replicated writes

pair.py ran independent streams concurrently, with one client per board. Wall time spans the earliest start to the latest finish, including signing, transport and host checks while timing. Each database has its own fixture. These numbers measure the two boards working on different transactions.

| Workload | Combined transactions | Seconds | Combined TPS |
|---|---:|---:|---:|
| Separately signed point reads | 220 | 3.010 | 73.08 |
| Signed batches, select-only | 25,600 | 3.244 | 7,890.71 |
| Signed batches, simple-update | 4,608 | 3.090 | 1,491.42 |
| Signed batches, TPC-B-like | 2,816 | 3.032 | 928.74 |

The coordinator in cluster.py sends participant requests concurrently, combines key mutations into bounded SQL statements, waits for both prepares, flushes its journal, commits and reads back both histories and all managed data. replicated.py timed that entire path including preflight, using three transactions at each size and a separate verified cleanup.

| Changes per synchronized commit | Seconds across three commits | Commits/s | Replicated rows/s |
|---|---:|---:|---:|
| 1 | 1.690 | 1.77 | 1.77 |
| 32 | 1.881 | 1.59 | 51.03 |

## Image, resources and recovery

- The submitted application was `3.0.0-pg16.13-fast`, 7,957,408 bytes, leaving 431,200 bytes per slot. Upload SHA-256 was `0b3c6cbda0de3c9b8e228380ded75fa4b16b09b5f1cbd16fedce47956f02e99f`. The partition binary matched v3. The clean build compiled 809 objects and passed 37 target SQL cases plus the four SPI paths with a separate digest. Its synthetic timing was discarded.
- A and B passed the management, recovery, SQL, EXPLAIN, reboot and volatile-table tests in sequence. Tuned rollout boot IDs were 3648390945 and 1232870078. The first signed reboots produced 1662882219 and 3774319455. The v3.0.0 recovery app stayed in ota_1. No USB was needed.
- XIP left 25,758,720 bytes of PSRAM heap and 270,711 bytes of internal heap. The standalone task used a 229,376-byte stack with at least 184,244 bytes unused during regression. The RAM disk occupies 17,055,752 bytes. Both boards had 2,322 pages in use after the first timed battery. Minimum free PSRAM was 3,126,840 bytes. Minimum free internal heap was 139,128 bytes on A and 138,896 bytes on B.
- The final test interrupted the coordinator before and after its commit decision. Both resolutions passed. It rebooted A, read from B and replayed 17 batches onto A, then reversed roles. The new IDs were 3805503768 and 1295672196. Each board independently joined p4_boards and p4_demo and returned A with three samples totaling 60 and B with three totaling 120. The journal lives on the Mac. A board cannot restore its writable data by itself.

Raw evidence for this run was archived in the ignored .pg/fast directory. Files include A.json, B.json, A-battery.json, B-battery.json, A-timing.json, B-timing.json, pair.json, replicated.json and cluster-test.json. The live journal now defaults to `~/.local/state/postgres-esp32-p4/cluster.json`. [Migrate old checkouts](README.md#operator-state) and back up the state directory separately. The earlier standalone rollout reports were saved under .pg/standalone.
