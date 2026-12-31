# First experiment · subset results, 2026-12-30

This records the earlier application. [Standalone backend results](full/RESULTS.md) supersede these findings.

**Both boards passed on hardware.** The application contains an embedded subset built from PostgreSQL 16.13. It executes SQL on each P4 using upstream parsing, expression compilation and interpretation, Result, Scan, nested-loop join, tuple and page code. A custom binder, plan builder, memory manager and PSRAM relation store replace major parts of the server. At this stage the complete single-user server had run only on the Mac.

[Reproduction steps, SQL coverage, limits and source attribution](README.md)

## Hardware and deployment

Both units reported ESP32-P4 revision 3.2, two 400 MHz cores, 32 MiB PSRAM, 32 MiB flash, 100 Mbps full-duplex Ethernet and ESP-IDF v5.5.7. Both Ethernet and base MACs matched the supplied identities.

| Board | Identity check | Original v3 boot | First experiment boot | After signed reboot |
|---|---|---:|---:|---:|
| A | matched | 925781854 | 2381997334 | 3178218091 |
| B | matched | 2253171570 | 177909515 | 3332587357 |

Signed OTA installed the same application on A first. A passed SQL, management, reboot and a fresh data check before the update on B. The harness required the live A boot ID and successful report for the same binary before signing B's update. Both ended on `3.0.0-pg16.13` in `ota_0` with `pending=false`. DHCP returned the original addresses. The final live checks saw the same post-reboot IDs at 331 s and 296 s uptime respectively.

- Application sent, SHA-256 `60ea04850469c1c824cb4d748888215cdfcca4a39811b51ac1ed527a98734bfe`. The digest identifies the upload, without independent flash readback.
- The v3 and experiment partition binaries compared byte for byte equal. The active slot at upload was `ota_1` on both boards. No subsequent uploads, provisioning, bootloader or eFuse changes. Diagnostics read back spare `ota_1` version `3.0.0` on both.
- Both rejected unsigned update, reboot, recovery and query requests with HTTP 403. Modifying a signed SQL body gave HTTP 400, then replaying the original signature gave HTTP 403. The SQL counter did not advance. The destructive modified-firmware test was excluded.
- Verified ordinary signed reboot. Neither the recovery command nor automatic rollback was deliberately triggered. Recovery evidence is the preserved spare and image description, without a test boot of that slot.

## SQL evidence

Each board answered 53 signed statements in the first suite, including 10 expected errors. The script compared returned values and affected counts with expected results. Hardware results included the following.

| Check | A | B |
|---|---|---|
| `SELECT 6 * 7 AS answer` | 42 | 42 |
| Arithmetic derived from each first boot ID | `97334*7+3` → 681341 | `9515*7+3` → 66608 |
| Filter, arithmetic, COALESCE and order | `[[1,24,12],[3,null,11],[4,null,11]]` | same |
| Left join of two locally created tables | `[[1,"first",12],[2,null,24],[3,"third",null],[4,null,null]]` | same |
| Rows, sum of squares, min and max over 0 through 255 | `[256,5559680,0,255]` | same |
| Sum of two int4 maximums | 4294967294 | 4294967294 |
| UPDATE then DELETE | 3 then 1 affected | same |
| After reboot, old table lookup | unknown table | unknown table |
| Fresh `p4_demo` grouped by board | `["A",3,60]` | `["B",3,120]` |

The suite also exercised short-circuit evaluation, division by zero, overflow, syntax errors, excessive nesting, unsupported functions, multiple statements and failed multi-row writes. A bad second INSERT tuple and a division error mid-UPDATE left earlier rows unchanged. After reboot the page count returned to zero. The post-reboot demo was inserted explicitly and remains volatile.

## Resources

| Measurement | A | B |
|---|---:|---:|
| PSRAM reserved for backend, staged table and reply | 2,727,736 B | 2,727,736 B |
| Free PSRAM reported during suite | 30,823,856 B | 30,823,856 B |
| Minimum free internal heap during suite | 416,880 B | 417,320 B |
| Worker stack allocated | 65,536 B | 65,536 B |
| Minimum unused worker stack during suite | 61,104 B | 61,104 B |
| Largest statement arena use in first suite | 30,424 B | 30,424 B |
| Largest seen during 1,024-row run | 57,856 B | 57,856 B |
| First boot database initialization plus checks | 14,122 µs | 14,115 µs |

The app is 1,585,296 bytes, up 976,256 from the 609,040-byte v3 baseline. Each 8 MiB slot has 6,803,312 bytes free (81.1%). A second clean build produced the same size. Differences were confined to the IDF build timestamp, ELF hash and trailing checksum/digest. Use the SHA-256 of the binary actually tested for any new deployment.

### Query times

`pg/measure.py` inserted 1,024 integer pairs `(i, i*i)` into a separate table on each board, checked each result seven times and dropped that table. Each had ten 4 KiB data pages plus the one demo page. Times are medians from the worker's `esp_timer_get_time()` around `p4pg_query`, including parsing and JSON formatting. Signing, network, HTTP and client time are excluded.

| Workload | A | B |
|---|---:|---:|
| Constant SELECT | 1.141 ms | 1.144 ms |
| Count, sum, min and max | 6.449 ms | 6.452 ms |
| Filter even IDs, descending sort, limit three | 8.468 ms | 8.466 ms |
| Group by ID modulo four, sum and order | 6.736 ms | 6.733 ms |

Both aggregate scans returned `[1024,357389824,0,1023]`. The grouped sums were 88954880, 89216256, 89478144 and 89740544. Both returned to one page without a reset.

## Local verification and full backend blockers

1. The native subset passed the common suite in normal and AddressSanitizer/UndefinedBehaviorSanitizer builds. The RV32 archive from the IDF build passed the same suite under Unicorn, including checked 64-bit aggregate results. A separate clean extraction and build also passed the native and emulated tests. The firmware ELF includes `raw_parser`, `base_yyparse`, `ExecResult`, `ExecScan`, `ExecNestLoop`, `ExecInterpExpr`, `heap_form_tuple`, `PageAddItemExtended` and `int4_sum`.
2. On the arm64 Mac, the separate stock `postgres --single` ran a SELECT, CREATE, INSERT and grouped SELECT against a fresh cluster. It used 4 KiB blocks, 16 shared buffers (64 KiB), 64 KiB work memory, one connection, no autovacuum or worker processes, minimal WAL and 1 MiB WAL segments. Reported shared memory was 2 MiB, with 1,343,488 bytes in `pg_shmem_allocations`. Peak RSS during the reference session was 10,256,384 bytes. Those figures do not predict RV32 usage.
3. The initial cluster took 23,176 KiB by `du -sk`, including 17,640 KiB in `base` and 5,120 KiB in WAL. This particular footprint exceeds the unpartitioned flash after the second slot (15.9375 MiB), and the current partition table has no filesystem there. It is a host measurement, not a theoretical minimum. The P4 experiment allocates only in RAM.
4. The RV32 probe used the server's `src/backend/*/objfiles.txt` manifests, the local target configuration and IDF compiler flags. 725 of 745 stock backend units produced objects. The 20 failures included missing System V IPC, memory mapping, polling, dynamic loading, resource limits, filesystem and resolver interfaces. The POSIX semaphore alternative compiled in isolation. The successful objects totaled 5,504,104 bytes of text/read-only data, 58,024 initialized data and 47,751 BSS before linking. These totals exclude failed objects and external support libraries, and include code a linker could discard. They do not establish a final app size.
5. PostgreSQL's [single-user entry point](https://www.postgresql.org/docs/16/app-postgres.html) avoids starting a normal server but still calls `CreateSharedMemoryAndSemaphores`, `InitProcess` and `InitPostgres` in `src/backend/tcop/postgres.c`. A full port would need single-task replacements for those dependencies plus catalog bootstrap, files, buffer management and crash recovery. This initial probe did not link a stock backend for the P4. Neither protocol compatibility nor durable PostgreSQL storage is claimed.

Raw run logs and reports in this worktree are under `.pg/`, including `board-{A,B}.log`, `check-{A,B}.json`, `measure-{A,B}.log`, `reference.log`, `server-units.log` and `final-check.log`. These are generated and ignored. The scripts and this summary are the reproducible record.
