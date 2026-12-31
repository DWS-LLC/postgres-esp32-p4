# First experiment · embedded subset

For the subsequent standalone backend and coordinated replication, see [pg/full](full/README.md). These instructions reproduce the earlier, smaller application with its own binder.

The firmware runs a subset of PostgreSQL 16.13 compiled into the application for RV32. One FreeRTOS task owns the database. SQL arrives in a signed HTTP POST and the reply is JSON. There is no host query service, PostgreSQL wire protocol, listening port 5432, libpq or psql interface. See [the two-board run](RESULTS.md) for measured behavior.

## Where the SQL runs

| Stage | Upstream code executing on the P4 | Local implementation |
|---|---|---|
| Parse | PostgreSQL scanner, keywords, grammar, `raw_parser`, lists and node constructors | Accept a single bounded statement |
| Bind and plan | `makeVar`, `makeConst`, `makeFuncExpr`, `makeTargetEntry`, node type inspection | `bind.c` resolves columns, exact types and a fixed list of built-in function OIDs. `engine.c` builds plans directly. No catalog lookup, rewrite system or cost optimizer |
| Execute | `CreateExecutorState`, `ExecInitResult` / `ExecResult`, `ExecScan`, `ExecInitNestLoop` / `ExecNestLoop`, heap and virtual slots, `ExecInitQual`, `ExecBuildProjectionInfo`, expression compiler and switch interpreter, integer, boolean and text primitives | Dispatch these plan types, supply a page cursor and rescan, restrict expression types and opcodes, resolve `fmgr_info` against the allowlist |
| Store | `TupleDescInitBuiltinEntry`, `heap_form_tuple`, `PageInit`, `PageAddItemExtended`, item IDs, `ExecStoreHeapTuple` and heap slot deformation | In-memory relation directory, statement staging and DDL/DML loops. Pages have no transaction visibility, WAL or on-disk cluster compatibility |
| Aggregate and order | `int4_sum`, `int8inc`, `int4smaller`, `int4larger`, `qsort_arg` | Group matching, transition dispatch, order comparator, offset, limit and JSON. The complete Agg and Sort plan nodes are absent |

`sources.txt` lists the exact source files. `prepare.sh` downloads the [16.13 source archive](https://ftp.postgresql.org/pub/source/v16.13/postgresql-16.13.tar.bz2), checks a pinned [SHA-256](https://ftp.postgresql.org/pub/source/v16.13/postgresql-16.13.tar.bz2.sha256), configures the host reference and generates headers. `port.py` creates a separate source tree in `.pg/port`. It selects switch dispatch, removes unsupported expression cases, replaces the catalog-dependent tuple descriptor initializer, and extracts the two aggregate transition functions. The unmodified upstream tree remains available for comparison. Target ABI settings are in `rv32.h`. Recheck the transformations and ABI assumptions before changing the pinned release.

`runtime.c` provides PostgreSQL allocation and error interfaces for this subset. Allocations use one aligned 2 MiB statement arena. Context resets and individual frees defer reclamation to the next statement. A query error unwinds to the task's own error boundary. Writes build a complete staged relation and commit it only after successful result encoding. This provides single-statement error isolation in one task. There is no concurrent transaction manager, MVCC, durability, filesystem or SQL access to flash. Restarting clears the whole database.

## Try it

Run from this worktree with Python 3 and OpenSSL. Each signed call fetches the current challenge. A verified signature rotates it. The same key grants management and SQL access. HTTP is cleartext and there is no server identity verification. Keep calls on the trusted LAN and keep the private key outside the repository.

```bash
host="$P4_A_IP"
mac="$P4_A_MAC"
./p4.py "$host" --mac "$mac"
./p4.py "$host" sql 'SELECT 6*7 AS answer' --mac "$mac"
./p4.py "$host" sql 'CREATE TABLE sensor (id int, label text, value int)' --mac "$mac"
./p4.py "$host" sql "INSERT INTO sensor VALUES (1,'in',20),(2,'out',15),(3,'in',22)" --mac "$mac"
./p4.py "$host" sql 'SELECT label, sum(value) AS total FROM sensor GROUP BY label ORDER BY total DESC' --mac "$mac"
./p4.py "$host" sql 'DROP TABLE sensor' --mac "$mac"
```

The grouped result is `[["in",42],["out",15]]`. Board B uses `"$P4_B_IP"` and `"$P4_B_MAC"`. The two databases are independent.

- Simple CREATE/DROP TABLE, INSERT VALUES (including a column list), UPDATE, DELETE and SELECT. Supported column types are int4, text and boolean, with NULLs. No defaults, constraints, indexes, subqueries or user-defined functions.
- Arithmetic, comparisons, AND/OR/NOT, null and boolean tests, COALESCE, abs, gcd, length, text concatenation, WHERE, aliases, star, one INNER or LEFT JOIN. Exact type matching, ASCII and C collation. No general implicit casts. Untyped NULL defaults to int4 when no context supplies its type.
- Count, integer sum/min/max as direct targets. At most one projected grouping key. GROUP BY and ORDER BY use projected names or positions. Integer LIMIT and OFFSET. This restricted binder can reject valid PostgreSQL and differs from PostgreSQL name and type resolution.
- 1,024 bytes per statement, no backslashes or NULs, 24 expression nesting levels, eight tables, 12 columns per table or output, 16 × 4 KiB heap pages per table with no TOAST. Up to 2,048 buffered result rows, 32,768 scan fetches, 65,536 group comparisons and 32,767 JSON bytes. Memory limits can be reached sooner.
- The HTTP server waits for the worker for up to three seconds. A timeout disables further SQL until reboot and does not cancel an in-flight statement. Status, reboot, recovery and OTA remain separate management routes. The task runs a ten-statement boot check before DHCP can confirm a pending image. Its tables are dropped before use.

## Reproduce locally

From the repository root on the build Mac, use Bash, Xcode command-line tools, Perl, GNU Make, Python 3, ESP-IDF v5.5.7 and its ESP32-P4 toolchain. The optional emulator uses uv. Activate the ESP-IDF shell or set `P4_IDF_ENV` to its export script. The download and all generated source, test logs and object files are ignored by Git.

```bash
pg/prepare.sh
make -j8 -f pg/host.mk
python3 pg/check.py
make -j8 -f pg/host.mk DIR=.pg/san SAN="-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer"
python3 pg/check.py .pg/san/pg
python3 pg/measure.py --local .pg/san/pg
pg/idf.sh build
python3 pg/check.py uv run --no-project --with unicorn==2.1.4 python pg/emulate.py
python3 pg/measure.py --local uv run --no-project --with unicorn==2.1.4 python pg/emulate.py
shasum -a 256 build/dwsespp4.bin
```

The native harness and the emulated RV32 test run the same smoke and regression SQL as the boards. The emulator relinks the actual IDF `libpg.a` against bare-metal newlib with a single reentrancy record. It models the CPU and flat RAM only. Unused I/O system calls can produce linker warnings. Neither the network stack nor OTA is exercised by emulation.

For the independent host PostgreSQL single-user reference and stock RV32 compilation probe, run the following after the local build.

```bash
pg/reference.sh
python3 pg/probe.py
python3 pg/probe.py --all
```

The reference creates a disposable cluster under `.pg/reference/pgsql`, with no listener. The probes report compile failures and continue so one missing header cannot mask the rest. Per-file errors go under `.pg/probe`. The probe is independent of the firmware source subset.

## Signed recovery and deployment

Configure [operator state](full/README.md#operator-state) first. The current subset build uses `3.0.0-pg16.13-sub` and requires signatures bound to the expected Ethernet MAC. For a new board, see the [USB quickstart](../README.md#blank-board-usb-quickstart). On existing boards with the original v3 recovery image only, add `--legacy-v3` to deployment commands.

The tested partition layout has two 8 MiB OTA slots and no database partition. Preserve the installed recovery image in `ota_1`. Bootloader, partition and OTA provisioning binaries produced by IDF are never sent. Avoid serial flashing and the modified-upload provisioning test.

To return an experiment board to recovery, the signed `./p4.py HOST recover --mac MAC` selects the existing `ota_1` with ESP-IDF's boot partition API after checking project and version. This reboots and clears all volatile rows. Verify the MAC, new boot ID, recovery version, slot and DHCP address. The signed recovery path was implemented but was not invoked in the recorded run. If a board fails to return or USB is needed, stop board changes. Do not try another upload to the other slot.

Only when starting from confirmed recovery on `ota_1`, after local checks, the following commands install and verify the tested application. They **change firmware and reboot**. Use the digest of the binary just tested. Run A first and inspect its results before B.

```bash
digest=$(shasum -a 256 build/dwsespp4.bin | cut -d' ' -f1)
python3 pg/check.py --board A --deploy "$digest"
# After A passes, with B still in recovery
python3 pg/check.py --board B --deploy "$digest"
```

The harness checks the expected MACs, version, slot, hardware and digest before signing. B also requires the matching successful A report and the same live A boot ID. It sends the app through the original signed `/update`, verifies DHCP, diagnostics and recovery metadata, tests rejection paths without a signed upload, exercises queries and writes, signs a reboot, verifies data loss and seeds `p4_demo`. Reports go to `.pg/check-A.json` and `.pg/check-B.json`. Omitting `--deploy` runs the tests on an existing experiment board and **still reboots it**, discarding previous data. It needs the table names readings, devices and samples to be unused.

For timing without an update or reboot, run `python3 pg/measure.py --board A` and then `python3 pg/measure.py --board B`. These create and drop their own randomly named tables. Signed requests share a one-use nonce, so run one client per board at a time.

## Attribution

PostgreSQL Database Management System, portions © 1996–2026 PostgreSQL Global Development Group and © 1994 The Regents of the University of California. The [PostgreSQL license](COPYRIGHT) is copied from the pinned archive. Retain the notice and license with copies of the derived software.
