#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "p4pg.h"

enum { BATCH_MAX = 8192, BATCH_COUNT = 128, BATCH_REPLY = 65536 };

// Input and reply are separate mutable buffers, each with room for a NUL.
// Validate all framing before sending anything to the backend. A batch
// consists of separate ordinary statements and implies no transaction.
static bool p4_batch(char *body, size_t length, char *out,
                     const char *(*query)(const char *, bool *, size_t), int64_t (*clock_us)(void))
{
    char *items[BATCH_COUNT];
    size_t count = 0, pos = 0;
    strlcpy(out, "invalid SQL batch", BATCH_REPLY);
    if (!length || length > BATCH_MAX) {
        return false;
    }
    for (size_t i = 0; i <= length; ++i) {
        if (i < length && body[i] != '\n') {
            if (body[i] < ' ' || body[i] > '~') {
                return false;
            }
            continue;
        }
        if (i == pos || i - pos > PG_SQL_MAX || count == BATCH_COUNT || body[pos] == ':') {
            return false;
        }
        body[i] = 0;
        items[count++] = body + pos;
        pos = i + 1;
    }
    int64_t deadline = clock_us() + PG_BATCH_START_MS * 1000;
    out[0] = '[';
    size_t used = 1;
    for (size_t i = 0; i < count; ++i) {
        if (clock_us() >= deadline) {
            snprintf(out, BATCH_REPLY, "deadline before item %u", (unsigned)i + 1);
            return false;
        }
        bool ok = false;
        const char *item = query(items[i], &ok, BATCH_REPLY - used - 2);
        if (!ok) {
            snprintf(out, BATCH_REPLY, "item %u: %.240s", (unsigned)i + 1, item);
            return false;
        }
        size_t n = strlen(item);
        if (used + n + 3 > BATCH_REPLY) {
            snprintf(out, BATCH_REPLY, "reply full after item %u", (unsigned)i + 1);
            return false;
        }
        if (i) {
            out[used++] = ',';
        }
        memcpy(out + used, item, n);
        used += n;
    }
    out[used++] = ']';
    out[used] = 0;
    return true;
}
