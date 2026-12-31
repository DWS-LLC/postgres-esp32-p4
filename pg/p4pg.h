#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// Single owner only. No IDF headers or transport in the backend.
enum { PG_SQL_MAX = 1024, PG_REPLY_MAX = 32768, PG_ARENA = 2 * 1024 * 1024 };
size_t p4pg_bytes(void);
void p4pg_init(void *aligned_storage);
bool p4pg_query(const char *sql, char *reply, size_t capacity);
size_t p4pg_used(void);
size_t p4pg_pages(void);
bool p4pg_smoke(char *reply, size_t capacity);
