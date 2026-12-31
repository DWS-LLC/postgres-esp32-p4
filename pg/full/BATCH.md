# PostgreSQL 16.13 on the P4 · instruction RAM and signed batches

This page records the earlier `-batch` firmware. See [the latest deployment](../../README.md).

Measured on physical boards A and B on 30 December 2026. See the [build, signing and test guide](README.md), [previous image](PERFORMANCE.md) and [public research page](https://research.dws.rip/p4).

At 32 prepared reads per signed request, two independent clients sustained **2,389.41 checked point reads/s** over Ethernet for 30 seconds. The coordinator achieved **357.13 replicated rows/s** with 32 rows per commit, up from 51.03 in the previous run. The latter used just three commits. Neither number establishes a peak or predicts performance with persistent storage.

## What changed

- The 400 MHz clock, 256 KiB L2 cache, PSRAM execution, 8 MiB app slots and PostgreSQL configuration stayed the same. The app now places frequently executed functions in internal instruction RAM. The linked IRAM text grew by 38,432 bytes. This trades internal heap space for less instruction fetching from PSRAM.
- The standalone backend owns all PostgreSQL state on one FreeRTOS task. The new spinlock implementation tracks ownership with compiler barriers and avoids allocating and operating a semaphore per spinlock. It **requires** the single worker. It cannot synchronize multiple callers. The HTTP task still uses FreeRTOS synchronization.
- A signed request can carry up to 32 ordinary SQL commands. The fast host client reuses its HTTP connection and signs in process. The coordinator sends commands for each phase together when they fit. It still contacts both participants in parallel and verifies their histories and data. Signing, journal sync and checks remain part of the measured commit path.

To inspect the selection of functions, run the following after a local build.

```sh
gctd open name=pg-profile job=server cmd='uv run --no-project --with unicorn==2.1.4 python pg/full/hotspots.py'
```

The profiler counts RV32 basic block bytes during 75 select-only, 14 simple-update and 15 TPC-B-like transactions under Unicorn. It ranks functions by this count divided by function size plus 16 bytes, considers those with at least 8,500 executed bytes and fits sections into a 38 KiB budget. The count changed from 34,358,272 to 32,875,926. These are software counts without hardware cache or timing information. The old profile informed the 195 names pinned in `iram.txt`. The script writes a new `hotspots.tsv` and `iram.suggested` under `.pg/full`. The linked map and hardware tests determine the cost of a placement. The script leaves the build list alone.

## Per-board PostgreSQL transactions

Each board ran the pgbench-derived workload with 1,000 padded accounts, 10 tellers and one branch on its own volatile RAM disk. The timer covers the PostgreSQL transaction, SPI calls using saved plans, row checks and commit. Preparation, the outer signed command and transport are outside this timer. Each row spans at least three seconds after warmup. The first two columns refer to the earlier `-fast` firmware. All rates are transactions per second.

| Workload | Previous A | Previous B | A | B | Timed transactions A / B |
|---|---:|---:|---:|---:|---:|
| Cached constant SELECT 6*7 | 11,493.82 | 11,460.56 | 11,721.19 | 11,719.70 | 35,840 / 35,840 |
| Random primary-key lookup | 4,615.23 | 4,626.92 | 4,957.26 | 4,952.06 | 15,360 / 15,360 |
| 16 lookups per transaction | 407.74 | 408.79 | 436.31 | 435.98 | 1,530 / 1,529 |
| Simple-update, three statements | 881.71 | 881.28 | 1,091.49 | 1,090.90 | 3,328 / 3,328 |
| TPC-B-like, five statements | 519.59 | 519.40 | 631.70 | 631.59 | 1,920 / 1,920 |

The 16-lookup transactions did 6,980.97 and 6,975.73 lookups/s. The host reproduced the random sequence, checked batch checksums and reconciled all balances with 5,252 history rows per board including warmups. History deltas summed to −446,265 on A and −440,137 on B. This is a small embedded benchmark using upstream PostgreSQL. There is no stock pgbench client, multi-user postmaster, durable commit on the P4 or official TPC score.

## Ordinary queries

The first four medians cover the worker from request through JSON encoding. Each comes from seven checked samples with a 1,024-row fixture. Point reads use a 1,000-row primary-key table, one warmup and 12 samples. All times are milliseconds.

| Worker | A | B |
|---|---:|---:|
| SELECT 6*7 | 1.005 | 1.000 |
| Count, sum, min, max | 5.912 | 5.870 |
| Filter, sort and limit | 5.737 | 5.733 |
| Group, sum and order | 8.450 | 8.448 |
| Text point query | 2.031 | 2.032 |
| Prepared point query | 1.168 | 1.167 |

Individual requests via the original CLI path **got slower end to end** in this run. Text point reads took 31.304 and 31.792 ms. Prepared point reads took 31.507 and 30.925 ms. Earlier medians were about 26 ms. This path starts an OpenSSL process for each signature. We did not isolate the cause of the wall-time change.

The following runs used one persistent client per board and ordinary SQL. They include challenges, signatures, transport, encoding and checking every row on the Mac. Each SQL statement ran in its own transaction. Point queries use a prepared plan and cycle through 1,000 unique keys with a stride of 173. The set test requests 32 keys per statement in sorted order. The scan test reads every squared integer in the fixture, with the client sorting each result for comparison. Each run spans the earliest stream start to the latest finish.

| Two independent streams | SQL statements | Seconds | Queries/s | Checked rows/s |
|---|---:|---:|---:|---:|
| One prepared read per signature | 452 | 3.013 | 150.03 | 150.03 |
| 32 prepared reads per signature | 7,232 | 3.011 | 2,401.70 | 2,401.70 |
| 32 set queries per signature | 1,440 | 3.065 | 469.84 | 15,035.02 |
| 32 prepared reads, longer run | 71,744 | 30.026 | 2,389.41 | 2,389.41 |
| Six 1,000-row scans per signature | 5,724 | 30.027 | 190.63 | 190,629.44 |

The scan run returned 5,724,000 single-integer rows. It measures bulk retrieval of a small, repeatedly scanned table. The 32-statement point test changes the signing frequency while keeping the query and connection method fixed.

## Two independent benchmark drivers

`pair.py` runs two simultaneous streams using the original host signing path. The first row signs every SQL statement. The remaining rows run multiple local SPI transactions inside each signed benchmark command, returning checksums instead of every value. The combined clock includes host work and transport. Each board independently reconciled 4,608 history rows.

| Workload | Transactions | Seconds | Combined TPS |
|---|---:|---:|---:|
| Individually signed SQL point reads | 226 | 3.020 | 74.84 |
| Select-only | 26,624 | 3.037 | 8,767.70 |
| Simple-update | 5,632 | 3.120 | 1,805.20 |
| TPC-B-like | 3,584 | 3.194 | 1,122.07 |

## Replicated writes and recovery

`replicated.py` measures preflight checks, mutations, PostgreSQL PREPARE on both boards, journal synchronization on the Mac, both prepared commits and readback of the histories and all managed rows. Rates use three commits per size and count a replicated change once. The first size includes initial connection setup. The following cleanup transaction removes the test keys and verifies the starting state.

| Upserts per commit | Three durations in ms | Commits/s | Replicated rows/s |
|---|---|---:|---:|
| 1 | 123.59, 80.02, 80.09 | 10.57 | 10.57 |
| 32 | 91.68, 87.67, 89.46 | 11.16 | 357.13 |
| 256 | 152.84, 184.56, 205.96 | 5.52 | 1,413.41 |

The coordinator test stopped after A prepared without a durable decision. A rolled back. The next interruption came after the journal decision and A's commit. B finished its prepared transaction. The coordinator then rebooted A, served a verified read from B, checked volatile table loss and replayed 30 committed entries. It repeated the test with B rebooting and A serving. Both local joins returned three samples totaling 60 for A and three totaling 120 for B. No prepared transactions remained. There is no WAL streaming, election or independent durable storage on the boards.

## Firmware, resources and evidence

- Both boards accepted `3.0.0-pg16.13-batch` in `ota_0` via signed OTA, A first. The app occupies 7,954,624 bytes with 433,984 bytes free. Uploaded SHA-256 was `06d5989d362927d08533eebe9ac4a92e6bf4b927c34358eaf9227487d463d00e`. A separate clean build had the same size and its own digest. Both passed the local RV32 suite and four SPI paths. Only physical boards supplied timings.
- Each board passed all 37 SQL cases, index plan, management, signed reboot, rejected signatures, batch order, tamper, replay, malformed frame and stop-on-error checks. The C parser passed address and undefined behavior sanitizers locally. Final boot IDs after recovery were 4278921917 and 1650670595. Both identities, the v3.0.0 spare in `ota_1`, confirmed boot, clean test tables, SELECT 42 as p4 and both copies were checked again after the longer run.
- The heap capacities were 225,143 internal bytes and 25,799,936 PSRAM bytes. Regression minimum free internal memory was 86,924 bytes on A and 86,592 on B. During the local battery both retained at least 3,168,788 bytes free in PSRAM. The 229,376-byte worker stack retained at least 184,244 bytes in regression. The RAM disk occupies 17,055,752 bytes. After the battery it used 2,334 of 4,096 pages. The final checks showed 2,244 pages on each board.
- That version kept the journal in `.pg/full/cluster.json`. [Move it before cleaning an old checkout](README.md#operator-state). A private local snapshot under `.pg/batch` holds the image, journal at sequence 30, profile and JSON evidence from verify, battery, timing, pair, traffic, traffic-long, replicated, cluster-test and final checks. This snapshot shares the Mac's disk. Keep an independent backup of the journal before cleaning or moving the worktree.
