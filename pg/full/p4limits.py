"""Wire limits mirrored in the C headers, plus coordinator budgets."""

CLIENT_TIMEOUT_MS = 6000  # Checked against pg/p4pg.h by test_wire_settings.
SQL_BYTES = 1024
SQL_REPLY_BYTES = 32768
BATCH_BYTES = 8192
BATCH_COUNT = 128
BATCH_REPLY = 65536
MAX_COMMITS = 400
MAX_KV_CHANGES = 256
MAX_ROWS = 320
MAX_TYPED_SQL = 64
MAX_TYPED_JSON = 24000
BENCH_READ = 1024
BENCH_WRITE = 128
