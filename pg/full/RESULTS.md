# Standalone PostgreSQL and two-phase replication on two ESP32-P4s

Measured 2026-12-30. [Build, rollout, cluster operation and limits](README.md)

The [tuned build and benchmark results](PERFORMANCE.md) supersede the initial timings below.

## First standalone image

Both boards ran PostgreSQL 16.13 locally through PostgresSingleUserMain, including its system catalogs, planner, heap, WAL and transaction manager. The board's HTTP service handled authentication and result transport. The first standalone image was `3.0.0-pg16.13-full`, 7,853,440 bytes with 535,168 bytes left in each 8 MiB app slot. Uploaded SHA-256 was `7802421304ddb13515d9a311f9882fe660809e7bf78a3d88257e1f7a74d64392`. This is the digest of the submitted file. There was no independent flash readback.

| Hardware check | A | B |
|---|---|---|
| Verified Ethernet and base MAC | matched | matched |
| Signed recovery to v3 boot ID | 225837349 | 785762517 |
| Standalone boot ID | 519182881 | 4286948018 |
| Signed reboot ID | 1983887136 | 2003235754 |
| First cluster recovery boot ID | 1974415886 | 261826510 |
| Typed table recovery boot ID | 331316506 | 3684071841 |
| Arithmetic from first boot ID | 82881 × 7 + 3 = 580170 | 48018 × 7 + 3 = 336129 |
| Startup through local SELECT | 832,287 µs | 832,184 µs |
| Free PSRAM after startup | 12,578,780 B | 12,578,780 B |
| Minimum free PSRAM during regression | 11,549,384 B | 11,549,384 B |
| Minimum free internal RAM during regression | 270,188 B | 269,772 B |
| Minimum unused worker stack of 229,376 B | 184,180 B | 184,180 B |

Both reported ESP32-P4 rev 3.2, two 400 MHz cores, 32 MiB flash, 32 MiB PSRAM, ESP-IDF v5.5.7, DHCP and 100 Mbps full duplex. Verified the partition binary against v3. Both successfully selected the preserved v3.0.0 slot via signed recovery before installing the new app into ota_0. A's first upload hit the client send timeout. A remained on the same v3 boot. Retried with a longer upload timeout. A's SQL, management and reboot checks passed before B. Both reported pending false and spare ota_1 v3.0.0. No USB, bootloader, partition or eFuse writes. Automatic rollback was not fault-injected.

## Verification

The 37-case RV32 suite also passed on each physical board. It included seven expected SQL errors, a non-superuser SELECT of 42, a boot-specific expression, version, catalog access, 256 generated rows, primary key enforcement, view rewrite, grouped join, window, savepoint, prepared commit and prepared rollback. The query on id 29 chose Index Scan using events_pkey. A prepared row remained invisible until COMMIT PREPARED. The table retained 257 rows after rollback of a prepared delete. The worker recovered from the response limit. Unsigned update, reboot, recovery and SQL were rejected. Modified signed SQL and replay were rejected. A fresh SELECT succeeded and the prior table was absent after each signed reboot.

The first cluster run replicated three key-value batches. A later two-phase transaction created p4_boards and p4_demo together and populated both. The second run ended with seven committed batches. Each run stopped the coordinator after A prepared an undecided change and after A committed a decided change. The first was rolled back on A. B finished the second with COMMIT PREPARED. No managed GIDs remained in doubt. For each reboot the coordinator read from the peer and verified the restarted board had lost its volatile table. It restored all seven batches per board in the second run. The local join on each returned A, 3, 60 and B, 3, 120. The coordinator journal on the Mac provides persistence for managed writes. This tests application-managed replication with PostgreSQL two-phase commit, without native streaming replication.

## Timing and build evidence

Median of seven on-board measurements per query on a 1,024-row integer table. The worker measured from request pickup to the next standalone prompt, including result encoding. HTTP, signing and network time were excluded.

| Workload | A | B |
|---|---:|---:|
| Constant SELECT | 7.866 ms | 7.848 ms |
| Count, sum, min and max | 19.377 ms | 19.373 ms |
| Even filter, sort descending and limit three | 20.048 ms | 20.002 ms |
| Group by id modulo four, sum and order | 26.248 ms | 26.269 ms |

Both returned 1,024 rows counted and sum 357,389,824. Shared memory reported 2 MiB. The disk allocation was 17,055,752 bytes with 2,197 used pages after opening and 2,212 pages after regression. The embedded catalog was 1,364,919 bytes compressed. A fresh directory using sdkconfig.defaults and the pinned archive built all 808 server and adapter objects, produced the same application size and passed the same 37 local cases. Catalog generation uses randomness and firmware metadata changes, so builds are not bit-identical. Original rollout reports are in .pg/standalone, including A.json, B.json, cluster-test.json and the timing JSON files.
