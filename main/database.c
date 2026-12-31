#include <string.h>
#include "board.h"
#include "p4pg.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

// HTTPD dispatches serially. Only this task touches PostgreSQL's process
// globals and PSRAM. The HTTP task never runs the parser on its own stack.
enum { STACK_BYTES = 65536 };
static SemaphoreHandle_t done;
static TaskHandle_t worker;
static char sql[PG_SQL_MAX + 1];
static char *reply;
static bool available, ok;
static uint32_t count, errors, last_us, peak;

static void record(int64_t start)
{
    last_us = esp_timer_get_time() - start;
    if (p4pg_used() > peak) {
        peak = p4pg_used();
    }
}

static void run(void *storage)
{
    int64_t start = esp_timer_get_time();
    p4pg_init(storage);
    ok = p4pg_smoke(reply, PG_REPLY_MAX);
    record(start);
    if (!ok) {
        ESP_LOGE("pg", "boot check failed: %.128s", reply);
    }
    for (;;) {
        xSemaphoreGive(done);
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        start = esp_timer_get_time();
        ok = p4pg_query(sql, reply, PG_REPLY_MAX);
        record(start);
    }
}

bool database_start(void)
{
    done = xSemaphoreCreateBinary();
    void *storage = heap_caps_aligned_alloc(8, p4pg_bytes(), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    reply = heap_caps_malloc(PG_REPLY_MAX, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!done || !storage || !reply ||
        xTaskCreate(run, "postgres", STACK_BYTES, storage, 2, &worker) != pdPASS) {
        heap_caps_free(storage);
        heap_caps_free(reply);
        if (done) {
            vSemaphoreDelete(done);
        }
        return false;
    }
    available = xSemaphoreTake(done, pdMS_TO_TICKS(10000)) && ok;
    return available;
}

const char *database_query(const char *statement, bool *success)
{
    *success = false;
    if (!available) {
        return "database unavailable";
    }
    strlcpy(sql, statement, sizeof(sql));
    xTaskNotifyGive(worker);
    if (!xSemaphoreTake(done, pdMS_TO_TICKS(3000))) {
        available = false; // never reuse request buffers while a task could still be running
        return "query timed out";
    }
    ++count;
    if (!ok) {
        ++errors;
    }
    *success = ok;
    return reply;
}

void database_info(cJSON *root)
{
    cJSON *db = cJSON_AddObjectToObject(root, "pg");
    cJSON_AddStringToObject(db, "upstream", "16.13");
    cJSON_AddStringToObject(db, "mode", "embedded subset");
    cJSON_AddStringToObject(db, "storage", "volatile PSRAM");
    cJSON_AddBoolToObject(db, "ready", available);
    if (!available) {
        return;
    }
    cJSON_AddNumberToObject(db, "queries", count);
    cJSON_AddNumberToObject(db, "errors", errors);
    cJSON_AddNumberToObject(db, "last_us", last_us);
    cJSON_AddNumberToObject(db, "last_arena_bytes", p4pg_used());
    cJSON_AddNumberToObject(db, "max_arena_bytes", peak);
    cJSON_AddNumberToObject(db, "pages", p4pg_pages());
    cJSON_AddNumberToObject(db, "page_bytes", 4096);
    cJSON_AddNumberToObject(db, "reserved_psram", p4pg_bytes() + PG_REPLY_MAX);
    cJSON_AddNumberToObject(db, "stack_bytes", STACK_BYTES);
    cJSON_AddNumberToObject(db, "stack_min_free", uxTaskGetStackHighWaterMark(worker));
}
