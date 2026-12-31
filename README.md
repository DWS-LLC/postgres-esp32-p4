# PostgreSQL 16.13 on the ESP32-P4

This port runs the PostgreSQL single-user backend on a 400 MHz RISC-V microcontroller. We tested it on two Waveshare ESP32-P4-POE-ETH boards. Each board has 32 MiB of PSRAM, an Ethernet port, and enough room to join a month of New York flight records to a table of airlines.

One PoE board beat the [read rate AWS published for an RDS `db.m5.large`](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/). It sustained **4,549 read transactions per second** against AWS’s 1,969. Our worker picked from 1,000 accounts in RAM. The AWS clients picked from 100 million. The [comparison](#esp32-p4-mac-and-aws) explains where we saved time and what we counted.

The main constraint is persistence. A reboot erases the writable database, including the write-ahead log (WAL). A Mac can restore the tables it manages from a journal. If you send a write directly to a board, keep your own copy.

[Run the checks](#run-the-checks) · [Build and deploy](pg/full/README.md) · [Flight queries](#january-flights-out-of-new-york) · [Recovery](#two-phase-writes) · [Research article](https://research.dws.rip/p4)

## Run the checks

### Check the release without hardware

Use Python 3.11 or later on a Unix host. We tested the commands on macOS. The tests and chart generator use the standard library. After the clone, you can run these commands offline.

```sh
git clone https://github.com/DWS-LLC/postgres-esp32-p4.git
cd postgres-esp32-p4
python3 -m unittest test_control.ClientTest
(cd pg/full && python3 -m unittest discover -s tests)
python3 pg/full/results.py
git diff --exit-code -- results
```

The tests cover both signing formats, batching, migration, lock contention, cleanup, journal recovery, and flight queries. The last command prints nothing if the five charts match the checked-in results. These checks run on the host without contacting a board.

To check the SQL independently, install the native build tools in the [prerequisites](pg/full/README.md#reproduce-the-local-build). You can skip ESP-IDF and key generation for this step. Build PostgreSQL from the pinned release, run the native benchmark, then load the flight data into a temporary database on a private Unix socket.

```sh
pg/prepare.sh
pg/full/native.sh
python3 pg/full/flights.py --host-only
```

The last command prints the six reference answers. Look for `[[27004, 26398, 27188805, 161819, 1899]]` under `totals`. The [flight report](results/flights.json) lists the SQL, result rows, and SHA-256 digests of both CSV files.

### Run a query on a provisioned board

For a new build, start with the [signed deployment procedure](pg/full/README.md#signed-board-rollout). It assumes the board already has the v3.0.0 recovery image in `ota_1` and a management key. Keep the private key outside the checkout. Never install a build made with a disposable test key.

On the trusted LAN, set `P4_A_IP` and `P4_A_MAC` to the board's DHCP address and expected Ethernet MAC. The CLI uses OpenSSL and reads `~/p4-eth/private/control.key` by default. Use `--key PATH` to choose another file.

```sh
./p4.py "$P4_A_IP" status --mac "$P4_A_MAC"
./p4.py "$P4_A_IP" sql "SELECT 6*7 AS answer,current_user,current_setting('is_superuser')" --mac "$P4_A_MAC"
```

Check that `pg.ready` is true and `pending` is false. The query should return `[[42, "p4", "off"]]` in `rows`. You can copy [p4.py](p4.py) to a recovery machine on its own.

Firmware `3.0.0-pg16.13-bound` checks each signature against its own Ethernet MAC. The signer uses the MAC you supply or the one in the operator’s inventory. Always get it from a trusted source. HTTP exposes the SQL and results, and the client cannot authenticate the server. The original v3 recovery image still needs the [legacy signing format](pg/full/README.md#signed-board-rollout). Use a trusted LAN.

## Where the query runs

[entry.c](pg/full/entry.c) calls `PostgresSingleUserMain` once. A FreeRTOS task pinned to core 1 owns PostgreSQL's process state. The HTTP task verifies the request and wakes the worker. PostgreSQL looks up names in its catalogs, plans the query, reads its heap or indexes, and runs the transaction. [session.c](pg/full/session.c) turns the result tuples into JSON.

There is no postmaster, connection pool, or PostgreSQL wire listener. `psql` cannot connect. Commands sent to `/sql` run under the unprivileged `p4` role. The [statement filter](pg/full/session.c) allows ordinary queries, table and index creation, transactions, prepared statements, and selected maintenance commands.

| Interface | Request | Response buffer |
| --- | --- | ---: |
| `/sql` | One ASCII statement up to 1,024 bytes | 32 KiB |
| `/batch` | 1 to 128 statements, one per line, up to 8,192 bytes total | 64 KiB |

A batch stops at the first error. Earlier statements can already have committed. Send `BEGIN` and `COMMIT` explicitly for changes that must succeed together. If a statement fails inside the transaction, issue `ROLLBACK`. Check the resulting state before retrying a write after a timeout.

The [build script](pg/full/build.sh) uses an RV32 emulator to create the initial catalogs and test the target code. At boot the board expands a clean database image into PSRAM. We took all P4 measurements on physical boards on 30 December 2026. Both ran firmware `3.0.0-pg16.13-wal` built with ESP-IDF v5.5.7.

## January flights out of New York

We loaded the 27,004 January 2013 flights from [nycflights13](https://github.com/tidyverse/nycflights13) and its 16 airlines. [Rdatasets](https://vincentarelbundock.github.io/Rdatasets/) supplies the CSVs. The loader keeps the row ID, day, carrier, origin, destination, both delays, and distance.

The missing values matter. United had 4,637 flights, but only 4,590 had a recorded arrival delay. Using `count(*)` as the denominator for the average delay would quietly count 47 missing observations as zero.

```sql
SELECT a.name, count(*) AS n, count(f.arr_delay), sum(f.arr_delay)
FROM flights f JOIN airlines a USING (carrier)
GROUP BY a.name
ORDER BY n DESC, a.name;
```

Signed inserts took 10.57 seconds on A and 10.53 seconds on B, including status samples. Each full load added 566 file pages, or 2.21 MiB, including catalog and WAL changes. The insert timer excluded table creation and maintenance. The first attempt to run `ANALYZE` on the flight table exhausted the heap. Both workers stayed up. We used `VACUUM flights` to refresh the row estimate and ran `ANALYZE` on the airline table.

| Query | A, ms | B, ms | Split, ms |
| --- | ---: | ---: | ---: |
| Look up flight 42 by primary key | 15.91 | 15.61 | 14.70 |
| Count flights and sum distance and delays | 133.37 | 133.61 | 74.87 |
| Filter JFK to LAX | 110.78 | 110.79 | 63.68 |
| Join airlines and group by name | 348.11 | 347.87 | 183.05 |
| Rank days and origins by late arrivals | 104.08 | 104.01 | 59.96 |
| Find the five longest arrival delays | 190.66 | 190.32 | 103.56 |

Each cell gives the median of five signed round trips after one warmup. We compared every row, including warmups, with stock PostgreSQL 16.13. All 108 answers matched. `EXPLAIN` confirmed an index scan for the lookup.

![The airline join fell from 348 ms on one board to 183 ms with the data split](results/flights.svg)

For the split run, [flights.py](pg/full/flights.py) assigned even IDs to A and odd IDs to B. Each board held 13,502 flights and all 16 airlines. The Mac sent both queries concurrently and merged the results. The 183.05 ms includes that merge. The join ran 1.90 times as fast as the mean of the two single-board medians.

To repeat the [hardware test](pg/full/README.md#nyc-flight-records), run `pg/full/flights.py` without `--host-only` using the configured Python environment. The loader creates and drops its own tables. The flight data stays outside the replication journal.

## How fast is the backend?

The [workloads](pg/full/bench.c) use 1,000 accounts, ten tellers, and one branch. A read picks a random account and returns its balance. A simple update changes that balance, reads it, then appends a history row. The mixed transaction also updates the teller and the branch. We adapted these operations from PostgreSQL's `pgbench` scripts. There is no official TPC score.

For these short tests we measured transactions per second (TPS) inside PostgreSQL. Each case ran for at least three seconds after warmup. The worker timed execution of saved plans, row checks, and commit. It excluded plan setup and the outer HTTP request.

| Work per transaction | A TPS | B TPS |
| --- | ---: | ---: |
| Constant `SELECT 6*7` | 13,480.13 | 13,503.54 |
| One indexed lookup | 5,455.95 | 5,468.91 |
| 16 indexed lookups | 487.31 | 488.38 |
| Simple update | 1,215.19 | 1,204.85 |
| Mixed, TPC-B-like | 698.52 | 692.66 |

The 16-lookup case delivered 7,796.99 and 7,814.06 balances per second. Each group paid for one transaction. Through the ordinary SQL worker, `SELECT 6*7` took 1.036 ms on A and 1.021 ms on B, including JSON encoding. Summing 1,024 values in four groups (`GROUP BY id % 4`) took 8.587 and 8.455 ms.

## What gets through Ethernet?

The [network test](pg/full/traffic.py) returns every answer to the client. For each lookup, the client chooses an ID and verifies that the value equals its square. Each board serves a persistent HTTP connection.

| Prepared reads per signature | Combined reads per second |
| ---: | ---: |
| 1 | 149.73 |
| 16 | 1,655.86 |
| 32 | 2,499.18 |
| 64 | 3,328.47 |
| 128 | 3,968.76 |

![The rate rose at all nine request sizes, up to the firmware limit of 128 statements](results/sweep.svg)

Sharing a signature and round trip across 128 statements raised throughput 26.5-fold. We spent three seconds at each of nine sizes. At the request limit, a longer run returned **119,296 verified answers in 30.05 seconds**, or 3,969.79 reads per second. A separate scan returned 1,000 rows per query at 251.48 queries per second for 30.04 seconds. That amounts to 251,478.20 rows per second.

## Two minutes under load

For the [sustained runs](pg/full/sustain.py), one signed command starts a loop inside PostgreSQL. The worker can run up to 1,024 read transactions or 128 mixed transactions per command. It returns a count, checksum, and timings. The host reconstructs the sequence of account IDs and checks the checksum.

| Independent workload | A transactions | B transactions | Shared elapsed time | Pair TPS |
| --- | ---: | ---: | ---: | ---: |
| Indexed reads | 546,816 | 546,816 | 120.20 s | 9,098.53 |
| Mixed | 72,576 | 72,576 | 120.09 s | 1,208.72 |

The clock includes signing, transport, host checks, and maintenance. Each board reconciled balances against history and truncated the history table 35 times during the mixed run. PostgreSQL took 33 automatic checkpoints per board.

![Both boards stayed near 600 mixed transactions per second throughout the run](results/mixed.svg)

![The die sensors started the mixed test at 42.2 °C on A and 46.8 °C on B](results/thermal.svg)

Across the two-minute read, mixed, and replicated update tests, the highest samples were 45.2 °C on A and 48.8 °C on B. We measured die temperature. We did not measure ambient temperature, power draw, or the temperature after prolonged operation.

## ESP32-P4, Mac and AWS

**One P4 exceeded the read rate AWS published for `db.m5.large`.** Board A sustained 4,549.26 read TPS against the [AWS baseline of 1,969.38](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/). That puts A at 2.31 times the published rate and two independent boards at 4.62 times. On mixed transactions, both boards together came in 3.2% below the RDS figure.

The P4 picked from 1,000 accounts in RAM and ran a saved plan inside PostgreSQL. AWS used 100 clients, simple queries, and [pgbench scale 1,000](https://www.postgresql.org/docs/16/pgbench.html), or 100 million accounts. AWS was measuring the cost of idle connections. We used its run without extra idle sessions. The comparison describes those runs. We have no measurement of the RDS instance running the P4 workload.

| System | Clients | Configuration | Read TPS | Mixed TPS | Source |
| --- | ---: | --- | ---: | ---: | --- |
| ESP32-P4 A | 1 | PSRAM | 4,549.26 | 604.36 | Measured · 120 s |
| ESP32-P4 B | 1 | PSRAM | 4,550.77 | 604.51 | Measured · 120 s |
| ESP32-P4 pair | 1 per board | Independent, PSRAM | 9,098.53 | 1,208.72 | Measured · 120 s |
| Mac M5 Max | 1 | fsync off | 96,088.08 | 12,117.80 | Measured · 10 s |
| Mac M5 Max | 8 | fsync off | 234,797.72 | 23,964.48 | Measured · 10 s |
| Mac M5 Max | 1 | fsync on | n/a | 12,528.63 | Measured · 10 s |
| Mac M5 Max | 8 | fsync on | n/a | 14,392.95 | Measured · 10 s |
| RDS db.m5.large | 100 | 2 vCPUs | 1,969 | 1,249 | Published |
| EC2 m5d.8xlarge | 16 | 32 vCPUs | 221,436 | 28,878 | Published |
| EC2 m6gd.8xlarge | 16 | 32 vCPUs | 288,867 | 34,409 | Published |
| Aurora r4.16xlarge | 2,048 | 64 vCPUs | n/a | 41,498 | Published |

The pair ran independent databases in parallel. We divided the combined transaction count by the interval from the first start to the last finish. The next section covers writes that must reach both boards.

The [native comparison](pg/full/reference.py) used stock PostgreSQL 16.13 on an 18-core Apple M5 Max with 128 GiB RAM. We kept the small P4 dataset. Native `pgbench` ran prepared scripts over a Unix socket with 32 MiB shared buffers, synchronous commit on, and autovacuum off. Each case had one second of warmup. With one client, mixed TPS rose slightly with `fsync` enabled. One ten-second run per setting is too little evidence to attribute that difference to `fsync`.

### Published AWS results

We ran no cloud instances. The table rounds published rates to whole TPS. An `n/a` means we have no result for that case.

- [AWS measured RDS for PostgreSQL](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/) with 8 GB of memory and an io1 volume provisioned for 3,000 IOPS. The test ran for 600 seconds.
- [Percona tested PostgreSQL 13.1 on EC2](https://www.percona.com/blog/postgresql-on-arm-based-aws-ec2-instances-is-it-any-good/) for 600 seconds with 128 GiB RAM and 32 GB shared buffers. The dataset fit in memory. The [Intel Xeon and Graviton2 instances](https://docs.aws.amazon.com/ec2/latest/instancetypes/gp.html) used two local NVMe drives in RAID 0 and a single NVMe drive, respectively.
- [AWS tested Aurora PostgreSQL](https://d1.awsstatic.com/product-marketing/Aurora/RDS_Aurora_PostgreSQL_Performance_Assessment_Benchmarking_V1-0.pdf) on a [488 GiB Intel Xeon R4](https://aws.amazon.com/ec2/instance-types/memory-optimized/) for an hour at scale 10,000 with prepared statements. The RDS and Aurora figures exclude connection setup.

## Two-phase writes

Use [cluster.py](pg/full/cluster.py) when a change must reach both boards. The coordinator records its decisions in `~/.local/state/postgres-esp32-p4/cluster.json` on the Mac. **Back up the state directory on separate media.** If you used an older checkout, run `python3 pg/full/migrate.py` there before cleaning it. All operators must use the [same state directory](pg/full/README.md#operator-state).

On a new, configured pair with an empty journal, create the [example tables](pg/full/example.json) once. Skip `apply` if the tables already exist.

```sh
python3 pg/full/cluster.py apply pg/full/example.json
python3 pg/full/cluster.py read p4_demo
```

The example contains three samples for A totaling 60 and three for B totaling 120. A read checks a replica against the journal and tries its peer if the first replica is stale or unavailable. A write requires both.

1. Each board applies the change and a sequence marker in one transaction. PostgreSQL runs `PREPARE TRANSACTION` on each.
2. After both prepares succeed, the Mac syncs a new journal file, replaces the old file, and syncs the directory. The journal entry is the decision to commit.
3. The coordinator sends `COMMIT PREPARED` to both boards and checks the history and data on each before reporting success.

If a response goes missing, the change may have committed. Stop competing clients and run `python3 pg/full/cluster.py recover` with the current journal. Recovery rolls back undecided transactions, completes recorded commits, and replays missing entries after a reset. Run `read` before you retry. A direct SQL read can see the gap between commits.

The coordinator compacts the journal before a write would take it past 400 entries. The previous journal remains in `cluster.previous.json` in the same directory until the next compaction. We compacted 43 entries into three and verified replay. The key-value API still limits a change to 256 keys and the table to 320 live keys. See [coordinator limits and recovery](pg/full/README.md#two-node-operation).

| Managed keys per commit | Commits per second | Replicated rows per second |
| ---: | ---: | ---: |
| 1 | 11.40 | 11.40 |
| 32 | 10.92 | 349.31 |
| 256 | 6.02 | 1,540.02 |

[replicated.py](pg/full/replicated.py) made three commits per size, including journal sync and full verification. To measure a cheaper operation, [stream.py](pg/full/stream.py) incremented every row in a disposable table. It synced a separate decision file and read back both copies on every commit.

![Replicated rows per second for six sizes of the disposable update](results/replication.svg)

One-row updates reached 24.09 commits per second in the four-second trial. At 1,024 rows per commit, the longer run finished 1,029 commits in 120.09 seconds. That is **8.57 commits per second** and **8,774.52 replicated rows per second**. Each changed row counts once across the pair.

## Memory and recovery

The tested boards have two 400 MHz RV32 cores, revision 3.2 silicon, 32 MiB of PSRAM, and 32 MiB of flash. The benchmark image (`-wal`) occupies 7,880,816 bytes of an 8 MiB slot, leaving 507,792 bytes. The port runs code from PSRAM with 256 KiB of L2 cache and keeps frequently executed routines in instruction RAM. Its synchronization assumes one worker owns PostgreSQL.

| Deployment diagnostic | A | B |
| --- | ---: | ---: |
| Backend startup, µs | 599,116 | 599,062 |
| Minimum free internal heap, bytes | 65,128 | 65,148 |
| Minimum free PSRAM heap, bytes | 3,890,548 | 3,890,548 |
| Minimum unused worker stack, bytes | 184,408 | 184,408 |

These minima cover the 57 SQL cases on each board during deployment. The worker has a 224 KiB stack. [postgresql.conf](pg/full/postgresql.conf) sets shared buffers to 256 KiB, WAL buffers to 64 KiB, and `work_mem` to 64 KiB. The [RAM disk](pg/full/os/ram.c) holds 4,096 pages of 4 KiB each. Its allocation including metadata is 17,055,752 bytes.

The worker checks for a checkpoint between transactions after 1 MiB of new WAL. At 2,304 occupied pages it lowers that threshold to 256 KiB. A long transaction can prevent a checkpoint, so only `pg_wal` can allocate the last 512 pages. That leaves space for two 1 MiB WAL segments.

On both boards, a 16,000-row insert inside `BEGIN` returned a space error. We rolled back, ran `SELECT 42`, and confirmed that the new table was gone without rebooting. In a separate [replay test](pg/full/replay_test.py), each board applied 400 transactions of 256 upserts with 14 automatic checkpoints. A took 28.43 seconds and B took 28.31 seconds. The reserve only protects space for WAL. The flight test ran out of heap with room to spare on disk.

The firmware and CLI protect the v3.0.0 image in `ota_1`. The signed update goes to `ota_0`. Verify the first board's identity, SQL self-test, DHCP lease, and reboot before updating the second. SQL timestamps usually start near 1970 because the firmware has no SNTP client. Supply timestamps with your data if they matter.

### What happens when a query runs too long?

On a freshly booted board, we inserted a probe row and ran the following statement on firmware `3.0.0-pg16.13-bound`.

```sql
SELECT max(md5(repeat('x',1000000)||g)) FROM generate_series(1,1000) g;
```

PostgreSQL canceled it after 2.605 s on A and 2.597 s on B. Both boards returned the probe row on the same boot. After the larger regression suite, the same expression hit a memory limit first. Both boards reported an ordinary SQL error and kept all 257 test rows. [The rollout checks](pg/full/README.md#cancellation-and-recovery-tests) cover both cases.

## Source and test records

The [measurement file](results/measurements.json) includes the image digest, transaction counts, and interval samples. The [test guide](pg/full/README.md#performance-runs) lists the commands that produced them. The signing key, device inventory, and live journal stay with the operator.

The [first port](pg/README.md) used selected PostgreSQL subsystems and a custom binder. The [standalone baseline](pg/full/RESULTS.md), [first tuning pass](pg/full/PERFORMANCE.md), and [32-statement tests](pg/full/BATCH.md) document earlier firmware revisions.

DWS Engineering LLC licenses the original port and tools under the [MIT + No Capture License 1.1](LICENSE) ([upstream text](https://github.com/the-shop/mitnc/tree/ae1b101db4b537710ae8634c95a265a903932d22)). This is a source-available license with exclusions. Third-party code and data retain their own terms.

The build downloads [PostgreSQL 16.13](https://ftp.postgresql.org/pub/source/v16.13/) and checks the archive digest. PostgreSQL portions are copyright 1996–2026, PostgreSQL Global Development Group, and 1994, The Regents of the University of California. See the [PostgreSQL license](pg/COPYRIGHT).
