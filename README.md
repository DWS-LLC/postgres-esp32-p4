# PostgreSQL 16.13 on the ESP32-P4

A $25 ESP32-P4 boots a PostgreSQL backend in **0.60 seconds**. On each of our two PoE boards, one FreeRTOS task runs the parser, planner, executor, heap, B-trees, transactions and write-ahead log. A query joining 27,004 flights to their airlines fits in 32 MiB of PSRAM.

The [build](pg/full/build.py) compiles 805 upstream C files. It patches three of them in the build directory, adapts headers and links a small platform layer. An RV32 emulator runs the bootstrap SQL to build the catalogs. The firmware carries a compressed snapshot, expands it into RAM and starts PostgreSQL locally. The time above includes decompression and the SQL self-test. It excludes the bootloader and DHCP.

**Storage is volatile.** A reboot restores the baked-in database. A separate host can recover the tables it manages from its journal. Keep a copy of anything you write directly.

[USB quickstart](#blank-board-usb-quickstart) · [Offline checks](#run-the-checks) · [Flight queries](#january-flights-out-of-new-york) · [Mac comparison](#esp32-p4-and-m5-max) · [Cost and power](#cost-and-power) · [Research article](https://research.dws.rip/p4)

<a href="https://research.dws.rip/p4#terminal"><img src="results/p4-bench.jpg" width="500" alt="Two ESP32-P4 PoE boards on the test bench"></a>

The two boards on the bench. The cat hair came free. [Watch the 16-second terminal session](https://research.dws.rip/p4#terminal) or download the [asciicast](results/p4.cast). The shell helper calls `p4.py` with a pinned Ethernet MAC and displays the JSON rows with `jq`. The sample tables are from the [two-board example](#two-phase-writes).

## Blank-board USB quickstart

Use one new Waveshare ESP32-P4-POE-ETH with **ESP32-P4 silicon rev 3.1 or later in the 3.x series**, 32 MiB flash and 32 MiB PSRAM. We tested rev 3.2. Check the chip revision over USB before erasing anything. A PCB version or product name alone won’t tell you whether the firmware will boot. [Rev 1.3 and 3.0 need different builds](https://docs.waveshare.com/ESP32-P4-WIFI6-POE-ETH/ESP-IDF).

You’ll need a USB data cable, Ethernet with DHCP and a trusted LAN. Both images build from this checkout. If the board already runs this project, use [signed updates](pg/full/README.md#signed-board-rollout) and leave its recovery slot intact.

These steps target macOS with Bash, Xcode Command Line Tools, Python 3.11 or newer, OpenSSL, uv, GNU Make, Perl, bison, flex, curl and shasum. Install [ESP-IDF v5.5.7 for ESP32-P4](https://docs.espressif.com/projects/esp-idf/en/v5.5.7/esp32p4/get-started/index.html). Start a Bash shell and activate its Python environment. Adjust the export path to match the installation.

### 1. Build and verify both images

```bash
git clone https://github.com/DWS-LLC/postgres-esp32-p4.git
cd postgres-esp32-p4
source "$HOME/esp/esp-idf/export.sh"
idf.py --version
export P4_STATE_DIR="$HOME/.local/state/postgres-esp32-p4"
export P4_KEY="$P4_STATE_DIR/control.key"
(
  set -eo pipefail
  umask 077
  mkdir -p "$P4_STATE_DIR"
  if [ ! -e "$P4_KEY" ]; then
    openssl ecparam -name prime256v1 -genkey -noout -out "$P4_KEY"
  fi
  openssl pkey -in "$P4_KEY" -pubout -out main/control.pem
  pg/full/recovery.sh
  pg/full/build.sh
  python3 pg/full/usb.py
)
```

Back up the private key outside the repository. The shell commands reuse it when present. Only the public key goes into the images. Wait for the RV32 SQL checks, `PASS RV32 recovery selection` and the three-line flash plan. With no port argument, [usb.py](pg/full/usb.py) checks the key, image digest, rollback settings, chip target and partition layout without opening a device.

### 2. Check the chip and flash over USB

Connect the Ethernet cable and the board’s USB serial port. Use the device name from your OS, for example `/dev/cu.usbmodem101` on macOS. Close any serial monitor before flashing.

```bash
python3 -m serial.tools.list_ports
PORT=/dev/cu.usbmodem101    # replace with your device
python3 pg/full/usb.py --check-board "$PORT"
```

The check runs `esptool flash_id` without writing to flash. Look for `ESP32-P4 (revision v3.1)` or a later 3.x revision and `Detected flash size: 32MB`. Check the PSRAM size against the board specification separately. Stop on any mismatch, unknown revision or security warning. Don’t use `--force`. These commands use [esptool 4.x](https://docs.espressif.com/projects/esptool/en/release-v4/esp32/esptool/basic-commands.html) from ESP-IDF v5.5.7.

**If the new board is already blank, skip to step 3.** A new board may have a factory demo. The installer checks all 32 MiB and refuses to write over anything. A failed blank check alone doesn’t identify what’s on the board.

#### Optional erase for a new board with a factory demo

Only proceed if you’ve identified the factory image and want to replace it. Disconnect other boards, confirm the USB port and save a private copy of the entire flash. Use a new filename for each board.

```bash
backup=$(mktemp -d "$P4_STATE_DIR/factory.XXXXXXXX") && (
  set -e
  python3 -m esptool --chip esp32p4 --port "$PORT" --baud 921600 --after no_reset read_flash 0 0x2000000 "$backup/flash.partial"
  test "$(wc -c < "$backup/flash.partial")" -eq 33554432
  python3 -m esptool --chip esp32p4 --port "$PORT" --after no_reset verify_flash 0 "$backup/flash.partial"
  mv "$backup/flash.partial" "$backup/flash.bin"
  echo "Verified backup in $backup"
)
```

Wait for the verified backup message. **The next command permanently removes the bootloader, partition table, firmware and data from the selected board.** Never run it on an installed board, a board with secure boot or flash encryption, or one with unknown contents. If the backup failed, stop.

```bash
test -n "$backup" && test "$(wc -c < "$backup/flash.bin")" -eq 33554432 &&
  python3 -m esptool --chip esp32p4 --port "$PORT" --after no_reset verify_flash 0 "$backup/flash.bin" &&
  python3 -m esptool --chip esp32p4 --port "$PORT" erase_flash
```

### 3. Install recovery once over USB

Check the port again if USB reconnected. [Enter download mode](https://docs.waveshare.com/ESP32-P4-WIFI6-POE-ETH/FAQ) if needed. Run the installer on the blank board.

```bash
python3 pg/full/usb.py --flash-blank "$PORT"
python3 -m serial.tools.miniterm "$PORT" 115200
```

If the blank check fails, return to step 2 and identify the contents before deciding whether to proceed. The installer never erases the entire chip. It writes the IDF bootloader, partition table and management-only recovery app in `ota_1`. It leaves `ota_0` and OTA metadata blank. On first boot the [IDF bootloader](https://github.com/espressif/esp-idf/blob/v5.5.7/components/bootloader_support/src/bootloader_utility.c#L576-L617) tries the empty slot, finds recovery in the second slot and marks it valid. An invalid image message for the empty slot is expected. A plain `idf.py flash` puts the app in the wrong slot for this procedure.

Press RESET if you missed the startup log. Record the Ethernet MAC from serial diagnostics and the DHCP address from the lease log. Exit miniterm with Ctrl+]. The recovery build has diagnostics, reboot and signed update routes. It has no SQL endpoint.

### 4. Install PostgreSQL and check the result

Replace both example values with the ones you recorded. Reserve the DHCP lease through the reboot.

```bash
P4_A_IP=192.0.2.10
P4_A_MAC=02:00:00:00:00:0a
./p4.py "$P4_A_IP" status --mac "$P4_A_MAC"
```

Check for `p4-recovery-1`, `ota_1` and `pending: false`. Then send the locally verified app over Ethernet.

```bash
(
  set -eo pipefail
  python3 pg/full/usb.py
  ./p4.py "$P4_A_IP" update --mac "$P4_A_MAC" --image build-fast/dwsespp4.bin
  ./p4.py "$P4_A_IP" sql "SELECT 6*7, current_user, current_setting('is_superuser')" --mac "$P4_A_MAC"
)
```

Look for `ota_0`, `pg.ready` true and `[[42,"p4","off"]]`. The board tests SQL before DHCP can confirm the app. A failed pending install can roll back to recovery. To check reboot, run `./p4.py "$P4_A_IP" reboot --mac "$P4_A_MAC"` and repeat the query. Reboot clears writable data. To update again, use `recover` first and confirm `ota_1` before sending another image.

**[Physical install test on board A](results/usb-install.md).** From verified blank flash we booted recovery, installed PostgreSQL with a signed update over Ethernet, created a table, rolled back an update and rebooted. A stale application then refused the signed return to recovery. The installer now runs the compiled recovery handler against your recovery image before opening the port. The rebuilt handler passed on the host. We haven’t repeated the return to recovery on hardware.

For a provisioned board or a pair, use the [signed rollout guide](pg/full/README.md#signed-board-rollout).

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

The tests cover both signing formats, batching, migration, lock contention, cleanup, journal recovery, and flight queries. The last command prints nothing if the six charts match the checked-in results. These checks run on the host without contacting a board.

To check the SQL independently, install the native build tools in the [prerequisites](pg/full/README.md#reproduce-the-local-build). You can skip ESP-IDF and key generation for this step. Build PostgreSQL from the pinned release, run the native benchmark, then load the flight data into a temporary database on a private Unix socket.

```sh
pg/prepare.sh
pg/full/native.sh
python3 pg/full/flights.py --host-only
```

The last command prints the six reference answers. Look for `[[27004, 26398, 27188805, 161819, 1899]]` under `totals`. The [flight report](results/flights.json) lists the SQL, result rows, and SHA-256 digests of both CSV files.

### Run a query on a provisioned board

Set `P4_A_IP` and `P4_A_MAC` to the DHCP address and trusted Ethernet MAC. Use `P4_KEY` or `--key PATH` for an existing signing key. All tools default to the state directory’s `control.key` on a fresh installation.

```sh
./p4.py "$P4_A_IP" status --mac "$P4_A_MAC"
./p4.py "$P4_A_IP" sql "SELECT 6*7 AS answer,current_user,current_setting('is_superuser')" --mac "$P4_A_MAC"
```

Check that `pg.ready` is true and `pending` is false. The query should return `[[42, "p4", "off"]]` in `rows`. You can copy [p4.py](p4.py) to a recovery machine on its own.

Firmware `3.0.0-pg16.13-bound` checks each signature against its own Ethernet MAC. The signer uses the MAC you supply or the one in the operator’s inventory. Always get it from a trusted source. HTTP exposes the SQL and results, and the client cannot authenticate the server. Existing v3 installations use the [legacy recovery flag](pg/full/README.md#signed-board-rollout). Use a trusted LAN.

## Where the query runs

[entry.c](pg/full/entry.c) calls `PostgresSingleUserMain` once. A FreeRTOS task pinned to core 1 owns PostgreSQL's process state. The HTTP task verifies the request and wakes the worker. PostgreSQL looks up names in its catalogs, plans the query, reads its heap or indexes, and runs the transaction. [session.c](pg/full/session.c) turns the result tuples into JSON.

There is no postmaster, connection pool, or PostgreSQL wire listener. `psql` cannot connect. Commands sent to `/sql` run under the unprivileged `p4` role. The [statement filter](pg/full/session.c) allows ordinary queries, table and index creation, transactions, prepared statements, and selected maintenance commands.

| Interface | Request | Response buffer |
| --- | --- | ---: |
| `/sql` | One ASCII statement up to 1,024 bytes | 32 KiB |
| `/batch` | 1 to 128 statements, one per line, up to 8,192 bytes total | 64 KiB |

A batch stops at the first error. Earlier statements can already have committed. Send `BEGIN` and `COMMIT` explicitly for changes that must succeed together. If a statement fails inside the transaction, issue `ROLLBACK`. Check the resulting state before retrying a write after a timeout.

The [build script](pg/full/build.sh) uses an RV32 emulator to create the initial catalogs and test the target code. At boot the board expands a clean database image into PSRAM. We ran the P4 benchmarks on physical boards on 30 December 2026. The original measurements used `3.0.0-pg16.13-wal`. The connection tests and ten-minute pgbench comparison used `3.0.0-pg16.13-bound`. Both builds use ESP-IDF v5.5.7.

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

### How many clients fit?

[Read the queueing study](https://research.dws.rip/p4-queueing)

Both boards kept **seven HTTP connections** open. When we opened an eighth, each evicted the oldest. All seven share one SQL session and a single outstanding challenge. With seven readers taking turns per board, the pair returned 153.44 signed results/s. When each reader fetched a challenge and submitted its own request independently, 493 of 745 requests failed signature checks. The pair returned 49.47 verified results/s. [Connection counts and rejections](results/capacity/clients.json)

For more readers, we put a queue on the Mac. Each reader requested one indexed value, checked the answer, then asked for the next. At 128 readers per board, the pair served **3,874 reads/s**. The highest rate in the sweep was 3,910 reads/s at 512 readers per board. At 1,024 per board the pair served 3,871 reads/s. The 95th percentile latency grew from 66 ms at 128 readers to 529 ms at 1,024. The [2,048 readers](results/capacity/queue.json) were host tasks sharing two connections.

![Throughput flattens near 3,900 prepared reads per second while queue latency rises](results/queue.svg)

### Short runs on the current firmware

These [eight-second runs](results/capacity/throughput.json) used both boards independently. The first six rows use the saved-plan loop. The host timed each run and checked a checksum per group of transactions. The final two rows count SQL statements whose results crossed Ethernet.

| Workload | Pair transactions/s | Work delivered per second |
| --- | ---: | ---: |
| Constant `SELECT 6*7` | 21,985 | 21,985 constant results |
| 16 constant queries per transaction | 3,341 | 53,450 constant results |
| Random indexed balance | 9,065 | 9,065 lookups |
| 16 random indexed balances per transaction | 822 | 13,158 lookups |
| Simple update | 1,881 | 1,881 updates with history |
| Mixed transaction | 1,196 | 1,196 account, teller and branch updates with history |
| Prepared statements, 128 per request | 3,901 | 3,901 returned values |
| Full scan, 1,000 rows per statement | 263 | 262,847 verified rows |

These are the rates we observed for those workloads. The [client and throughput tests](pg/full/README.md#connection-and-throughput-tests) give the request sizes, timers, and raw counts.

## Two minutes under load

For the [sustained runs](pg/full/sustain.py), one signed command starts a loop inside PostgreSQL. The worker can run up to 1,024 read transactions or 128 mixed transactions per command. It returns a count, checksum, and timings. The host reconstructs the sequence of account IDs and checks the checksum.

| Independent workload | A transactions | B transactions | Shared elapsed time | Pair TPS |
| --- | ---: | ---: | ---: | ---: |
| Indexed reads | 546,816 | 546,816 | 120.20 s | 9,098.53 |
| Mixed | 72,576 | 72,576 | 120.09 s | 1,208.72 |

The clock includes signing, transport, host checks, and maintenance. Each board reconciled balances against history and truncated the history table 35 times during the mixed run. PostgreSQL took 33 automatic checkpoints per board.

![Both boards stayed near 600 mixed transactions per second throughout the run](results/mixed.svg)

![The die sensors started the mixed test at 42.2 °C on A and 46.8 °C on B](results/thermal.svg)

Across the two-minute read, mixed, and replicated update tests, the highest samples were 45.2 °C on A and 48.8 °C on B. The boards logged die temperature. We read [power separately at the PoE switch](#cost-and-power).

## ESP32-P4 and M5 Max

**One backend each, with saved plans.** Board A managed **4,549 reads/s**, about **1/21** of one M5 Max backend’s **96,088 reads/s**. Both looked up balances in the same 1,000 accounts. The P4 ran its loop on board for 120 seconds and returned a checksum per group. Native pgbench used prepared statements over a Unix socket for 10 seconds and received each balance. [Raw measurements](results/measurements.json)

### What 100 clients saw

**Compute only, everything in RAM.** We used the same 16,000 accounts, account IDs as balances, PostgreSQL 16.13, simple queries and a 600-second timer on both systems. Stock pgbench ran 100 clients on two threads. The P4 adapter batched up to **100 reads per signed request** on one backend. Each SELECT had its own transaction and returned its own value. The 18-core M5 Max used a local Unix socket and 100 PostgreSQL sessions.

| Random indexed read | Transactions/s | Client cycle | Completed |
| --- | ---: | ---: | ---: |
| [ESP32-P4 A](results/capacity/pgbench.json) | 688.83 | 145.174 ms | 413,300 |
| [Apple M5 Max](results/capacity/native-read.json) | 324,784.63 | 0.308 ms | 194,853,309 |

Client cycle time is 100 clients divided by TPS, expressed in milliseconds. It includes queueing, client work and transport after initial connection setup. With progress reporting enabled, native pgbench timed individual transactions at 0.201 ms on average. We use the same cycle calculation for both rows. On the board, Ethernet traffic and MAC-bound signatures share one session. On the Mac, the entire working set stayed in PostgreSQL’s shared buffers. The [native run](pg/full/mac_read.py) recorded zero account heap or index reads from storage. Both runs reported zero failures. Neither run required durable storage. [Reproduce the comparison](pg/full/README.md#stock-pgbench-through-a-private-adapter)

### Why mixed writes fell to 9.59 TPS

B committed 5,854 mixed transactions in 610.2 seconds including the final queue drain. Each client held the board's only session across **seven signed round trips**. The 100 clients waited 10.42 seconds on average. The figure measures that serialized path through the [adapter](pg/full/pgbench_wire.py) and PostgreSQL. In the on-board loop B reached **604.51 TPS** with saved plans, 1,000 accounts and a checksum per group. The workloads also differ in data size and plan reuse, so the gap cannot be attributed entirely to transport.

### Why the other rates differ

The earlier 4,549.26 TPS result used one signed command to run up to 1,024 saved-plan transactions against 1,000 accounts on A. The Mac got a checksum. The ten-minute run above timed a SQL request and a returned balance for every transaction. The table below keeps the earlier benchmark results for reference.

| System | Clients | Configuration | Read TPS | Mixed TPS | Source |
| --- | ---: | --- | ---: | ---: | --- |
| ESP32-P4 A | 1 | Saved plans in PSRAM | 4,549.26 | 604.36 | Measured · 120 s |
| ESP32-P4 B | 1 | Saved plans in PSRAM | 4,550.77 | 604.51 | Measured · 120 s |
| ESP32-P4 pair | 1 per board | Independent, PSRAM | 9,098.53 | 1,208.72 | Measured · 120 s |
| Mac M5 Max | 1 | fsync off | 96,088.08 | 12,117.80 | Measured · 10 s |
| Mac M5 Max | 8 | fsync off | 234,797.72 | 23,964.48 | Measured · 10 s |
| Mac M5 Max | 1 | fsync on | n/a | 12,528.63 | Measured · 10 s |
| Mac M5 Max | 8 | fsync on | n/a | 14,392.95 | Measured · 10 s |
| RDS db.m5.large | 100 | 2 vCPUs | 1,969 | 1,249 | Published |
| EC2 m5d.8xlarge | 16 | 32 vCPUs | 221,436 | 28,878 | Published |
| EC2 m6gd.8xlarge | 16 | 32 vCPUs | 288,867 | 34,409 | Published |
| Aurora r4.16xlarge | 2,048 | 64 vCPUs | n/a | 41,498 | Published |

The pair ran independent databases in parallel. We divided the combined transaction count by the interval from the first start to the last finish. The [replication tests](#two-phase-writes) cover writes that must reach both boards.

The [native comparison](pg/full/reference.py) used stock PostgreSQL 16.13 on an 18-core Apple M5 Max with 128 GiB RAM. We kept the small P4 dataset. Native `pgbench` ran prepared scripts over a Unix socket with 32 MiB shared buffers, synchronous commit on, and autovacuum off. Each case had one second of warmup. With one client, mixed TPS rose slightly with `fsync` enabled. One ten-second run per setting is too little evidence to attribute that difference to `fsync`.

### Published AWS results for context

The [RDS study](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/) used 100 million accounts on persistent storage. We ran no cloud instances. The table rounds published rates to whole TPS. An `n/a` means we have no result for that case.

- [AWS measured RDS for PostgreSQL](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/) with 8 GB of memory and an io1 volume provisioned for 3,000 IOPS. The test ran for 600 seconds.
- [Percona tested PostgreSQL 13.1 on EC2](https://www.percona.com/blog/postgresql-on-arm-based-aws-ec2-instances-is-it-any-good/) for 600 seconds with 128 GiB RAM and 32 GB shared buffers. The dataset fit in memory. The [Intel Xeon and Graviton2 instances](https://docs.aws.amazon.com/ec2/latest/instancetypes/gp.html) used two local NVMe drives in RAID 0 and a single NVMe drive, respectively.
- [AWS tested Aurora PostgreSQL](https://d1.awsstatic.com/product-marketing/Aurora/RDS_Aurora_PostgreSQL_Performance_Assessment_Benchmarking_V1-0.pdf) on a [488 GiB Intel Xeon R4](https://aws.amazon.com/ec2/instance-types/memory-optimized/) for an hour at scale 10,000 with prepared statements. The RDS and Aurora figures exclude connection setup.

## Cost and power

The two boards cost **$50 up front**. We already had the PoE switch and the Mac. The Mac ran the clients, signed every request and kept the replication journal. A reader starting from scratch would need to budget for those jobs too.

The UniFi switch showed **0.78 W idle** on a board’s PoE port. The highest reading we saw was **about 1.87 W**. We didn’t log port power alongside pgbench, so we don’t know the average draw for either workload or the peak between samples.

For a 365-day year at **$0.20/kWh**, we applied those readings to both ports. Each board spends the indicated time at 1.87 W and the rest of the day at 0.78 W.

| Hours a day at the high reading | Pair kWh/year | Pair electricity/year | Boards plus first year of electricity |
| ---: | ---: | ---: | ---: |
| 0 | 13.67 | $2.73 | $52.73 |
| 6 | 18.44 | $3.69 | $53.69 |
| 12 | 23.21 | $4.64 | $54.64 |
| 24 | 32.76 | $6.55 | $56.55 |

These figures cover the two ports. Each additional watt drawn continuously by the Mac or switch adds 8.76 kWh a year, or $1.75 at this rate. The [interactive calculator](https://research.dws.rip/p4-power) and [offline script](pg/full/cost.py) let you include that overhead once.

If a port averaged 1.87 W during the [ten-minute tests](results/capacity/pgbench.json), dividing watts by transactions per second would give **2.71 mJ per read** on A (about 368 reads per joule) and **194.93 mJ per mixed transaction** on B. To measure either figure, integrate the port’s power over the same interval as the verified transaction count, including the last reply, then divide joules by that count.

```sh
python3 pg/full/cost.py --hours-high 6 --usd-per-kwh 0.20 --shared-watts 0
```

### What would the RDS instance cost?

We priced 730 hours of On-Demand, Single-AZ PostgreSQL in Northern Virginia using the [18 December 2026 AWS price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonRDS/20261218175724/us-east-1/index.csv). The [2021 study](https://aws.amazon.com/blogs/database/performance-impact-of-idle-postgresql-connections/) specifies io1 and 3,000 IOPS. We chose 100 GiB for both examples because the article leaves the volume size unspecified.

| Monthly example | Calculation in USD | Total |
| --- | --- | ---: |
| `db.m5.large` compute alone | 730 hours × 0.178 | $129.94 |
| Compute and 100 GiB gp3 | 129.94 + 100 × 0.115 | $141.44 |
| Compute and 100 GiB io1, 3,000 IOPS | 129.94 + 100 × 0.125 + 3,000 × 0.10 | $442.44 |

[At this size gp3 includes 3,000 IOPS](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Storage.html). AWS measured throughput on io1 only. To verify the rates, download the linked CSV and append `--verify-csv path/to/index.csv` to the command above.

The RDS examples cover compute and the specified storage. They exclude extra backups, data transfer, discounts and taxes. RDS supplies managed, persistent storage. Our $50 buys two volatile databases. AWS reported no instance wattage, so we can’t compare energy efficiency across platforms.

## Two-phase writes

[Read the replication study](https://research.dws.rip/p4-replication)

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

### Why the same 32-row commit ran at two speeds

A two-second check measured 13.47 commits/s after an earlier test had reached 23.02. We repeated the test on `-bound` three times per client mode, five seconds per run, rotating the order. Each commit included both prepares, a synced decision on the Mac, both commits and verification of both copies.

| Client mode | Run 1 | Run 2 | Run 3 | Total commits ÷ total seconds |
| --- | ---: | ---: | ---: | ---: |
| In-process signing, persistent connection | 23.59 | 23.36 | 23.51 | **23.49** |
| In-process signing, fresh connections | 20.08 | 19.84 | 19.85 | 19.92 |
| OpenSSL subprocess, fresh connections | 13.97 | 13.97 | 13.64 | 13.86 |

The slower rate reproduced with the fallback client. It launches a process per signature and fetches a challenge for each request. [Raw trials](results/capacity/stream.json)

In a separate [six-second sweep](results/capacity/replication.json), single-row updates reached 24.90 commits/s. At 2,560 rows per transaction the pair committed 24 times in 6.15 seconds, or **9,994 replicated rows/s**. That counts each logical row once. The largest batch in the two-minute test was 1,024 rows.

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

The firmware and CLI protect the recovery image in `ota_1`. The signed update goes to `ota_0`. Verify the first board's identity, SQL self-test, DHCP lease, and reboot before updating the second. SQL timestamps usually start near 1970 because the firmware has no SNTP client. Supply timestamps with your data if they matter.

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
