# Starting with 32 MiB of blank flash

On 31 December 2026 we tested the [USB quickstart](../README.md#blank-board-usb-quickstart) on one physical Waveshare ESP32-P4-POE-ETH, board A. We used a lab board with verified blank flash. This test tells us nothing about what Waveshare ships on a new board.

**First boot, signed installation, SQL and reboot passed. Returning to recovery failed.** The application we sent knew only the original recovery name. It had the same version string as the current build. The installer now checks the compiled recovery decision before writing. We tested that fix on the host.

## On the board

A reported ESP32-P4 rev 3.2, 32 MiB of flash, 32 MiB of PSRAM and ESP-IDF v5.5.7. We checked the MAC in the ROM and over Ethernet, verified the journal against A and backed up the journal and flash privately. After an interrupted USB read we verified the saved prefix and finished at a lower baud rate. The complete 33,554,432-byte backup matched the device before the one planned erase. Board B was outside this test.

The installer compared all 32 MiB with an all-`0xff` image using esptool 4.14.0. All three USB writes passed esptool verification.

| USB component | Flash offset | Bytes |
| --- | ---: | ---: |
| Bootloader | `0x2000` | 23,904 |
| Partition table | `0x8000` | 3,072 |
| Recovery application | `0x810000` | 609,728 |

The first boot found `p4-recovery-1` in `ota_1` with no application in `ota_0`. A obtained a DHCP lease and reported 100 Mbps full duplex and `pending: false`. The signed Ethernet update installed PostgreSQL 16.13 in `ota_0` and took 34.77 seconds through confirmation. The backend took 600,224 µs from decompression through the SQL self-test.

We sent each line below as its own signed request to the same session.

```sql
SELECT 6*7, current_user, current_setting('is_superuser');
CREATE TABLE usb_check(id int PRIMARY KEY, n int);
INSERT INTO usb_check VALUES (1,10),(2,32);
BEGIN;
UPDATE usb_check SET n=99 WHERE id=1;
SELECT sum(n) FROM usb_check;
ROLLBACK;
SELECT count(*), sum(n) FROM usb_check;
```

| Check | Observed rows |
| --- | --- |
| Arithmetic, role, superuser | `[[42,"p4","off"]]` |
| Sum inside the transaction | `[[131]]` |
| Count and sum after rollback, same boot ID | `[[2,42]]` |
| Arithmetic and role after signed reboot, new boot ID | `[[42,"p4","off"]]` |
| `SELECT to_regclass('public.usb_check')` after reboot | `[[null]]` |

The signed reboot took 9.05 seconds through confirmation. Backend startup took 600,152 µs. A signed `recover` request then returned HTTP 400 with `No valid v3 recovery image`. PostgreSQL stayed up on the same boot and answered the role query again.

We restored the original 32 MiB from backup and checked the full flash digest again before boot. A came back with the original PostgreSQL application in `ota_0` and v3.0.0 in `ota_1`. We replayed all 16 journal entries on A, checked the managed tables and found no prepared transactions. The six demo rows grouped into sums of 60 and 120. We made no eFuse changes and did not provoke automatic bootloader rollback.

## On the host

Both binaries identify themselves as `3.0.0-pg16.13-bound`. The local checks previously covered the backend library and catalogs but missed a stale HTTP handler. These digests identify the two application files in this run. Your key and build can change them.

| PostgreSQL application | Bytes | SHA-256 |
| --- | ---: | --- |
| Installed on A | 7,881,072 | `3f9bfe551b41d888f0a90e9ac6d690dc81f8ba2fe42511e8a22cc98e86e3af90` |
| Rebuilt and tested on the host | 7,881,200 | `0b3ee03c58c2b18a202877ca0f9c93da7b4f37266d6394b4bc0b2822664bae53` |

After [building both images](../README.md#1-build-and-verify-both-images), run these checks without a board.

```bash
python3 -m unittest test_control.ClientTest
python3 pg/full/verify.py
python3 pg/full/usb.py
```

The [RV32 test](../pg/full/tests/recovery_rv.py) uses the ELF symbols matching the OTA image, runs the compiled `/recover` handler under Unicorn and supplies the descriptor from the recovery binary. It simulates authentication success and partition reads, then stops at the request to select a partition or return an error. The original binary reproduced the rejection. The rebuilt one selected both recognized recovery versions and rejected a wrong slot, project or version. The rebuilt application has yet to make that return trip on hardware.
