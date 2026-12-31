#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// Single owner only. No IDF headers or transport in the backend.
enum { PG_SQL_MAX = 1024, PG_REPLY_MAX = 32768, PG_ARENA = 2 * 1024 * 1024 };
// A batch may start one final statement just before its deadline.
enum {
    PG_BATCH_START_MS = 1500,
    PG_CANCEL_MS = 1800,
    PG_WORKER_WAIT_MS = 4000,
    PG_CLIENT_TIMEOUT_MS = 6000,
    PG_POLL_INTERVAL = 16
};
_Static_assert(PG_CANCEL_MS < PG_WORKER_WAIT_MS, "allow time for cancel and rollback");
_Static_assert(PG_BATCH_START_MS + PG_WORKER_WAIT_MS < PG_CLIENT_TIMEOUT_MS, "client timeout");
size_t p4pg_bytes(void);
void p4pg_init(void *aligned_storage);
bool p4pg_query(const char *sql, char *reply, size_t capacity);
size_t p4pg_used(void);
size_t p4pg_pages(void);
bool p4pg_smoke(char *reply, size_t capacity);
