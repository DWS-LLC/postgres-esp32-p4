/* Deterministic FreeRTOS handoff test without a board or a real wait. */
#include <assert.h>
#include <stdio.h>
#include "p4pg.h"

typedef int TaskHandle_t;
typedef int SemaphoreHandle_t;
#define pdMS_TO_TICKS(ms) (ms)
static bool xSemaphoreTake(int handle, unsigned timeout);
static void xTaskNotifyGive(int handle);
#include "os/dispatch.h"

static unsigned sent;
static bool completion;

static void xTaskNotifyGive(int handle)
{
    assert(handle == worker && !completion);
    sent++;
}

static bool xSemaphoreTake(int handle, unsigned timeout)
{
    assert(handle == done);
    if (!timeout) {
        bool result = completion;
        completion = false;
        return result;
    }
    assert(timeout == PG_WORKER_WAIT_MS);
    if (!strcmp(sql, "slow")) {
        return false;
    }
    reply = "fresh result";
    ok = true;
    return true;
}

int main(void)
{
    bool success;
    worker = 1;
    done = 2;
    available = true;
    assert(strstr(database_query("slow", &success), "outcome unknown"));
    assert(!success && late && !available);
    assert(strstr(database_query("too early", &success), "still running"));
    assert(!success && sent == 1 && !strcmp(sql, "slow"));
    reply = "late result";
    completion = true;
    assert(!strcmp(database_query("next", &success), "fresh result"));
    assert(success && !late && available && sent == 2 && count == 2 && errors == 1);
    database_query("slow", &success);
    completion = true;
    reap_late(); // /status arrives before the next query
    reap_late();
    assert(available && count == 3 && errors == 2);
    database_query("slow", &success);
    completion = true;
    stopped = true;
    assert(strstr(database_query("after panic", &success), "unavailable"));
    assert(!success && !available && !late && sent == 4);
    puts("PASS late result, busy buffer, status recovery and terminal worker stop");
    return 0;
}
