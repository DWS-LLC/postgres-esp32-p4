# PostgreSQL on two ESP32-P4s

**3,969.79 signed point reads/s** across two 400 MHz microcontrollers over Ethernet. Each board also ran a join over **27,004 NYC flights** and 16 airlines. Both boards and a split run returned the same answers as native PostgreSQL.

[Research page](https://research.dws.rip/p4) · [ESP32-P4, Mac and AWS](#esp32-p4-mac-and-aws) · [Build and deployment guide](pg/full/README.md) · [Measurements](results/measurements.json) · [Flight SQL and results](results/flights.json)

Each P4 runs PostgreSQL 16.13 in a single FreeRTOS task. The upstream backend parses SQL, reads its catalogs, chooses plans and executes them against its own heap, indexes, buffers and WAL. A separate HTTP task checks signatures and returns JSON. There is one shared session per board and no pgwire listener.

A Mac coordinates two-phase commit for managed tables. Both P4s must prepare before the Mac syncs a decision to disk. The coordinator commits and checks both copies before it returns success. A reboot clears the P4’s writable PSRAM disk. Only the managed data can be rebuilt from the Mac journal.

## January flights out of New York

We took all 27,004 January 2013 records from the US DOT data in [nycflights13](https://github.com/tidyverse/nycflights13), distributed as CSV by [Rdatasets](https://vincentarelbundock.github.io/Rdatasets/). We kept the row number, day, carrier, origin, destination, departure and arrival delays, and distance. We loaded the full month and all 16 airlines independently on each board over signed HTTP in 10.57 and 10.53 seconds respectively. This includes insert checks and status sampling. Table creation and maintenance were separate. Full-table ANALYZE ran out of heap in the first attempt. Both boards recovered without resetting. We used VACUUM for flight row estimates and ANALYZE on the small carrier table for the measured runs.

```sql
SELECT a.name, count(*) AS n, count(f.arr_delay), sum(f.arr_delay)
FROM flights f JOIN airlines a USING (carrier)
GROUP BY a.name ORDER BY n DESC, a.name;
```

Of 27,004 flights, **26,398** reported arrival delay. The other 606 remained SQL NULL. **1,899** arrived at least an hour late. United had the most flights (4,637). The longest reported delay was 1,272 minutes on a January 9 flight from JFK to Honolulu.

| Query | A (ms) | B (ms) | Split (ms) |
| --- | ---: | ---: | ---: |
| Primary key | 15.91 | 15.61 | 14.70 |
| All flights | 133.37 | 133.61 | 74.87 |
| JFK to LAX | 110.78 | 110.79 | 63.68 |
| Airline join | 348.11 | 347.87 | 183.05 |
| Late by day and origin | 104.08 | 104.01 | 59.96 |
| Longest delays | 190.66 | 190.32 | 103.56 |

Signed round-trip medians in milliseconds, five repetitions after a checked warmup. Every returned row in all 108 answers matched the same SQL on stock PostgreSQL 16.13. EXPLAIN verified a primary-key index scan. The [raw results](results/flights.json) also include board worker medians.

![Signed query time with full copies and two shards](results/flights.svg)

Each full load added 566 disk pages (2.21 MiB), including changes to WAL and the catalogs. For the split run, we loaded **13,502 flights on each board** by even and odd row ID and copied the airline dictionary to each. The Mac sent both queries concurrently and combined partial aggregates or sorted candidates. The timer includes that merge. Splitting the data cut the airline join from 348 ms to 183 ms, a 1.90× speedup against the mean of the two single-board medians. The primary-key lookup took 14.70 ms when sent to both boards. This is application-level sharding with disposable tables, separate from replication.

## How fast is the backend?

Measured 30 December 2026 on two Waveshare ESP32-P4-POE-ETH rev 3.2 boards, ESP-IDF v5.5.7, firmware `3.0.0-pg16.13-wal`. Each board has two 400 MHz RV32 cores, 32 MiB PSRAM and 32 MiB flash. One core runs the backend. The tests below use 1,000 accounts, ten tellers and one branch.

| Worker workload | A TPS | B TPS |
| --- | ---: | ---: |
| Constant SELECT | 13,480.13 | 13,503.54 |
| Indexed point read | 5,455.95 | 5,468.91 |
| 16 reads per transaction | 487.31 | 488.38 |
| Simple update | 1,215.19 | 1,204.85 |
| TPC-B-like | 698.52 | 692.66 |

These short runs time PostgreSQL transactions inside the worker, including execution of saved SPI plans, checks and commit. The 16-read case returned 7,796.99 and 7,814.06 reads/s. Simple update changes one account, reads it and appends history. The five-statement mixed workload also updates a teller and the branch. They adapt PostgreSQL’s pgbench workloads for a single session and volatile storage. There is no official TPC score.

The port runs code and constants from PSRAM with 256 KiB L2, places hot routines in instruction RAM and reuses parameters and execution plans. Its private synchronization assumes one PostgreSQL owner. A constant SQL query through the ordinary worker took 1.036 and 1.021 ms including JSON encoding. A four-group aggregate over 1,024 rows took 8.587 and 8.455 ms.

## What gets through Ethernet?

![Point read throughput at nine batch sizes](results/sweep.svg)

With one client per board, going from one to 128 prepared statements per signature took the pair from **149.73 to 3,968.76 reads/s** (26.5×). We tested nine sizes for three seconds each. At 128 statements we reached the request limit. A 30-second repeat returned **119,296** checked values in 30.05 s. Each request reused its connection and the next one-use challenge. Every statement had a result.

A separate scan test returned **251,478.20 rows/s** in 1,000-row results (251.48 queries/s) for 30.04 s. This measures bulk delivery. Each point query returns one row. The sweep gives observed limits under these settings, without establishing a hardware maximum.

## Two minutes under load

| Independent workload | A TPS | B TPS | Pair TPS |
| --- | ---: | ---: | ---: |
| Indexed reads | 4,549.26 | 4,550.77 | 9,098.53 |
| TPC-B-like | 604.36 | 604.51 | 1,208.72 |

The signed benchmark driver runs many local transactions per request. The wall clock includes signing, transport, host checks, automatic checkpoints and periodic history cleanup. The two nodes did **1,093,632** independent reads in 120.20 s and **145,152** independent mixed transactions in 120.09 s. Each mixed run verified and truncated history 35 times and triggered 33 automatic checkpoints per board.

![Wall throughput by interval](results/mixed.svg)

![Internal temperature samples during mixed transactions](results/thermal.svg)

Across the three two-minute runs, the highest sampled die readings were **45.2 °C on A and 48.8 °C on B**. These are internal sensor samples. Ambient temperature, power and long-term thermal equilibrium were unmeasured.

## Two-phase writes

| Keys per commit | Commits/s | Rows/s |
| --- | ---: | ---: |
| 1 | 11.40 | 11.40 |
| 32 | 10.92 | 349.31 |
| 256 | 6.02 | 1,540.02 |

The managed path checks the full history and data on each commit. Three commits per size include signing, journal sync and readback. The following test isolates a simpler transaction. It increments a disposable table on both boards, checks each prepare, syncs a separate decision file, commits and reads all updated rows from each copy.

![Two-phase update throughput at six commit sizes](results/replication.svg)

The four-second sweep reached 24.09 one-row commits/s. Repeating the best row rate for **120.09 s** gave **1,029 commits of 1,024 rows** at 8.57 commits/s or **8,774.52 replicated rows/s**. Each row counts once across the pair. Reads can fail over to a verified copy. This design requires a single coordinator and both participants for writes. It provides no leader election or streaming WAL.

## ESP32-P4, Mac and AWS

Read TPS counts indexed lookups. Mixed TPS counts TPC-B-like transactions. We measured the boards and the Mac with the same 1,000-account fixture. The AWS rows come from published pgbench runs with different datasets, storage and concurrency.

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

**ESP32-P4** results use elapsed wall time, including signed benchmark requests, checks and maintenance. Each request runs many local transactions. The pair runs two independent databases in parallel. Its rate uses total transactions divided by the shared elapsed time. [Replicated commits](#two-phase-writes) and [individual SQL results over HTTP](#what-gets-through-ethernet) have separate measurements.

**Mac** results use an 18-core Apple M5 Max with 128 GiB RAM. [The native runner](pg/full/reference.py) uses stock PostgreSQL 16.13 and pgbench over a private Unix socket with prepared scripts, 32 MiB shared buffers, synchronous commit on, autovacuum off and a one-second warmup before each ten-second test. The small single-client reversal with fsync on needs more repetitions to interpret.

### Published AWS results

AWS rates are rounded to whole TPS. We ran no cloud instances. Differences in scale, durability and timing prevent a direct hardware ranking. “n/a” marks a measurement unavailable in this comparison.

[AWS tested RDS](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/) with 8 GB of memory, 3,000 provisioned IOPS, 100 clients, scale 1,000 and simple queries for 600 seconds. We use the baseline without extra idle sessions.

[Percona tested PostgreSQL 13.1](https://www.percona.com/blog/postgresql-on-arm-based-aws-ec2-instances-is-it-any-good/) on [Intel Xeon and Graviton2](https://docs.aws.amazon.com/ec2/latest/instancetypes/gp.html) with 128 GiB RAM, 32 GB shared buffers, 16 clients and 600-second runs. The data fit in memory. The Intel host used two local NVMe drives in RAID 0 and the Arm host used one.

[AWS tested Aurora](https://d1.awsstatic.com/product-marketing/Aurora/RDS_Aurora_PostgreSQL_Performance_Assessment_Benchmarking_V1-0.pdf) on a [488 GiB Intel Xeon R4](https://aws.amazon.com/ec2/instance-types/memory-optimized/) with 2,048 clients, prepared statements, scale 10,000 and a one-hour run. AWS figures exclude connection setup.

## Memory and recovery

The signed OTA app uses **7,880,816 bytes** with 507,792 bytes left in an 8 MiB slot. The PSRAM disk has 4,096 × 4 KiB pages and occupies 17,055,752 bytes with metadata. PostgreSQL uses 256 KiB shared buffers, 64 KiB WAL buffers, 64 KiB work memory and a 224 KiB worker stack.

| Deployment check | A | B |
| --- | ---: | ---: |
| Backend boot, µs | 599,116 | 599,062 |
| Internal heap low, B | 65,128 | 65,148 |
| PSRAM heap low, B | 3,890,548 | 3,890,548 |
| Worker stack low, B | 184,408 | 184,408 |

Free-space lows come from deployment diagnostics after the 57 SQL cases per board. We also tested signed management, batch boundaries, an oversized RETURNING, reboots, read failover and replay. These are physical measurements. The build uses RV32 emulation to initialize the target catalogs and test the linked backend before deployment. Emulator time is excluded.

- The idle worker checkpoints after 1 MiB of WAL or sooner under disk pressure. Only pg_wal can consume the last 512 pages. A 16,000-row overfill inside BEGIN raised a space error on each P4. ROLLBACK followed by SELECT 42 succeeded on the same boot. Other resource limits can still interrupt a session.
- Each board replayed 400 transactions of 256 upserts (102,400 changes) without manual checkpoints. A took 28.43 s and B took 28.31 s, with 14 automatic checkpoints apiece. The managed journal compacts at the 400-entry limit. We tested compaction from 43 entries to three followed by replay.
- The app and CLI protect the v3.0.0 recovery image in `ota_1`. Signed OTA targets `ota_0`. DHCP and a local SQL self-test gate boot acceptance. The clock has no SNTP, so SQL timestamps normally start near 1970 after boot.
- Only trusted operators should have the management key. The signed HTTP interface has no TLS or authenticated server identity. Use a trusted LAN and one client per board. A batch accepts 1–128 ASCII statements, each up to 1,024 bytes, with an 8,192-byte total limit. Statements may commit separately.

## Reproduce

```sh
git clone https://github.com/DWS-LLC/postgres-esp32-p4.git
cd postgres-esp32-p4
python3 -m unittest test_control.ClientTest
(cd pg/full && python3 -m unittest discover -s tests)
python3 pg/full/results.py
```

The commands above run host tests and regenerate charts offline. Follow the [build and test guide](pg/full/README.md) for toolchains, keys, the local RV32 checks, signed deployment, the flight dataset and measurements. No signing keys, provisioned device inventory, journals or firmware binaries ship here. Keep the live coordinator journal backed up outside the build tree. Protect the v3 spare and verify one board at a time.

Earlier milestones include the [embedded subset](pg/README.md), [standalone baseline](pg/full/RESULTS.md), [first tuning pass](pg/full/PERFORMANCE.md) and [32-statement tests](pg/full/BATCH.md). See [PostgreSQL copyright and license](pg/COPYRIGHT). The build downloads the pinned 16.13 upstream release. Dataset attribution and hashes appear in [the loader](pg/full/flights.py) and [flight report](results/flights.json).
