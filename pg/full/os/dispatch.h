#pragma once
#include <string.h>
#include "p4pg.h"

static TaskHandle_t worker;
static SemaphoreHandle_t done;
static bool ok, available, stopped, late;
static char sql[PG_SQL_MAX + 1], *reply;
static size_t capacity = PG_REPLY_MAX;
static uint32_t count, errors;

// Only the HTTP task consumes done. Until the late completion arrives, the
// worker owns sql, reply and the counters. Never pass its result to a new caller.
static void reap_late(void)
{
    if (late && xSemaphoreTake(done, 0)) {
        late = false;
        available = !stopped;
        count++;
        errors++;
    }
}

const char *database_query_limited(const char *statement, bool *success, size_t room)
{
    *success = false;
    reap_late();
    if (late) {
        return "previous query still running";
    }
    if (!available) {
        return "database unavailable";
    }
    if (room < 256) {
        return "insufficient reply space";
    }
    capacity = room < PG_REPLY_MAX ? room : PG_REPLY_MAX;
    strlcpy(sql, statement, sizeof(sql));
    xTaskNotifyGive(worker);
    if (!xSemaphoreTake(done, pdMS_TO_TICKS(PG_WORKER_WAIT_MS))) {
        available = false;
        late = true;
        return "query timed out, outcome unknown";
    }
    if (stopped) {
        available = false;
    }
    count++;
    if (!ok) {
        errors++;
    }
    *success = ok;
    return reply;
}
const char *database_query(const char *statement, bool *success)
{
    return database_query_limited(statement, success, PG_REPLY_MAX);
}
