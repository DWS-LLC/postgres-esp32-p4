#include <time.h>
#include <setjmp.h>
#include <string.h>
#include "esp_heap_caps.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "driver/temperature_sensor.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "freertos/idf_additions.h"
#include "cJSON.h"
#include "p4pg.h"

extern size_t tinfl_decompress_mem_to_mem(void *, size_t, const void *, size_t, int);
extern const uint8_t catalog[] asm("_binary_catalog_deflate_start");
extern const uint8_t catalog_end[] asm("_binary_catalog_deflate_end");
extern unsigned ram_bytes(void);
extern unsigned ram_used(void);
extern unsigned p4_auto_count(void);
extern void ram_init(void *, const char *, int);
extern void full_serve(void);

enum { STACK_BYTES = 224 * 1024, EXTERNAL = MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT };
static TaskHandle_t worker;
static SemaphoreHandle_t done;
static jmp_buf boundary;
static bool ok, available, started, stopped;
static char sql[PG_SQL_MAX + 1], *reply;
static size_t capacity = PG_REPLY_MAX;
size_t pg_reply_capacity(void)
{
    return capacity;
}
static uint32_t count, errors, elapsed, pages, boot_us;
static int64_t since;
static temperature_sensor_handle_t sensor;

void *ram_malloc(size_t n)
{
    return heap_caps_aligned_alloc(8, n, EXTERNAL);
}
void ram_free(void *p)
{
    heap_caps_free(p);
}
void *ram_calloc(size_t n, size_t s)
{
    size_t total;
    if (__builtin_mul_overflow(n, s, &total)) {
        return NULL;
    }
    void *p = ram_malloc(total);
    if (p) {
        memset(p, 0, total);
    }
    return p;
}
void *ram_realloc(void *p, size_t n)
{
    if (!n) {
        ram_free(p);
        return NULL;
    }
    void *q = ram_malloc(n);
    if (p && q) {
        size_t old = heap_caps_get_allocated_size(p);
        memcpy(q, p, old < n ? old : n);
        ram_free(p);
    }
    return q;
}
char *ram_strdup(const char *s)
{
    char *p = ram_malloc(strlen(s) + 1);
    if (p) {
        strcpy(p, s);
    }
    return p;
}
void pg_random(void *p, unsigned n)
{
    esp_fill_random(p, n);
}
void pg_console(const void *p, unsigned n)
{
    if (!started && n) {
        ESP_LOGI("pg", "%.*s", (int)(n < 160 ? n : 160), (const char *)p);
    }
}
void ram_exit(int code)
{
    longjmp(boundary, 1);
}
void ram__exit(int code)
{
    ram_exit(code);
}
void ram_abort(void)
{
    ram_exit(127);
}
char *pg_buffer(void)
{
    return reply;
}
int pg_expired(void)
{
    return esp_timer_get_time() - since > 1800000;
}

const char *pg_exchange(const char *result, bool success)
{
    if (!result) {
        since = esp_timer_get_time();
        return "SELECT 6*7 AS answer,current_user, current_setting('is_superuser')";
    }
    ok = success;
    if (!started) {
        ok = success && strstr(result, "\"rows\":[[42,\"p4\",\"off\"]]");
        if (!ok) {
            ESP_LOGE("pg", "self-test: %.120s", result);
        }
        boot_us = esp_timer_get_time() - boot_us;
        started = true;
    }
    pages = ram_used();
    elapsed = esp_timer_get_time() - since;
    xSemaphoreGive(done);
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    since = esp_timer_get_time();
    return sql;
}

static void run(void *disk)
{
    boot_us = esp_timer_get_time();
    if (!setjmp(boundary) && tinfl_decompress_mem_to_mem(disk, ram_bytes(), catalog,
                                                         catalog_end - catalog, 0) == ram_bytes()) {
        ram_init(disk, NULL, 0);
        since = esp_timer_get_time();
        full_serve();
    }
    stopped = true;
    ok = false;
    strlcpy(reply, "backend stopped, reboot required", PG_REPLY_MAX);
    xSemaphoreGive(done);
    for (;;) {
        vTaskSuspend(NULL);
    }
}

bool database_start(void)
{
    done = xSemaphoreCreateBinary();
    void *disk = ram_malloc(ram_bytes());
    reply = ram_malloc(PG_REPLY_MAX);
    if (!done || !disk || !reply ||
        xTaskCreatePinnedToCoreWithCaps(run, "postgres", STACK_BYTES, disk, 2, &worker, 1,
                                        EXTERNAL) != pdPASS) {
        ram_free(disk);
        ram_free(reply);
        if (done) {
            vSemaphoreDelete(done);
        }
        return false;
    }
    available = xSemaphoreTake(done, pdMS_TO_TICKS(15000)) && ok;
    temperature_sensor_config_t config = TEMPERATURE_SENSOR_CONFIG_DEFAULT(20, 100);
    if (temperature_sensor_install(&config, &sensor) == ESP_OK &&
        temperature_sensor_enable(sensor) != ESP_OK) {
        temperature_sensor_uninstall(sensor);
        sensor = NULL;
    }
    return available;
}

const char *database_query_limited(const char *statement, bool *success, size_t room)
{
    *success = false;
    if (!available) {
        return "database unavailable";
    }
    if (room < 256) {
        return "insufficient reply space";
    }
    capacity = room < PG_REPLY_MAX ? room : PG_REPLY_MAX;
    strlcpy(sql, statement, sizeof(sql));
    xTaskNotifyGive(worker);
    if (!xSemaphoreTake(done, pdMS_TO_TICKS(4000))) {
        available = false;
        return "query timed out, reboot required";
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
void database_info(cJSON *root)
{
    float temperature;
    if (sensor && temperature_sensor_get_celsius(sensor, &temperature) == ESP_OK) {
        cJSON_AddNumberToObject(root, "die_c", temperature);
    }
    cJSON *db = cJSON_AddObjectToObject(root, "pg");
    cJSON_AddStringToObject(db, "upstream", "16.13");
    cJSON_AddStringToObject(db, "mode", "standalone");
    cJSON_AddStringToObject(db, "storage", "volatile PSRAM");
    cJSON_AddBoolToObject(db, "ready", available);
    if (!available) {
        return;
    }
    cJSON_AddNumberToObject(db, "queries", count);
    cJSON_AddNumberToObject(db, "errors", errors);
    cJSON_AddNumberToObject(db, "last_us", elapsed);
    cJSON_AddNumberToObject(db, "boot_us", boot_us);
    cJSON_AddNumberToObject(db, "pages", pages);
    cJSON_AddNumberToObject(db, "auto_checkpoints", p4_auto_count());
    cJSON_AddNumberToObject(db, "page_bytes", 4096);
    cJSON_AddNumberToObject(db, "disk_bytes", ram_bytes());
    cJSON_AddNumberToObject(db, "stack_bytes", STACK_BYTES);
    cJSON_AddNumberToObject(db, "stack_min_free", uxTaskGetStackHighWaterMark(worker));
}

// libpq's unused RADIUS path takes this address. Sockets are disabled.
const unsigned char pg_any_address[16] asm("in6addr_any") __attribute__((weak, aligned(4))) = {0};
int nanosleep(const struct timespec *ts, struct timespec *rem)
{
    uint32_t ms = ts->tv_sec * 1000 + ts->tv_nsec / 1000000;
    vTaskDelay(pdMS_TO_TICKS(ms) + 1);
    return 0;
}
int64_t bench_time(void)
{
    return esp_timer_get_time();
}
