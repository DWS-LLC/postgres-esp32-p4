#include <assert.h>
#include "include/batch.h"

static int calls;
static int64_t env_time;
static int64_t mock_time(void)
{
    return env_time;
}
static const char *execute(const char *s, bool *ok, size_t room)
{
    calls++;
    *ok = strcmp(s, "broken") != 0;
    if (!strcmp(s, "slow")) {
        env_time += 1600000;
    }
    if (!strcmp(s, "long")) {
        static char buf[PG_REPLY_MAX];
        memset(buf, 'x', sizeof(buf) - 1);
        return buf;
    }
    return *ok ? "{}" : "invalid";
}

int main(void)
{
    static char in[BATCH_MAX + 1], out[BATCH_REPLY];
#define RUN(s) (strlcpy(in, s, sizeof(in)), p4_batch(in, strlen(in), out, execute, mock_time))
    assert(!RUN(""));
    assert(!RUN("a\n"));
    assert(!RUN("a\n\nb"));
    assert(!RUN("a\n:bench fixed 60 1 1"));
    assert(!RUN("a\nb\rc"));
    memset(in, 'X', PG_SQL_MAX + 1);
    assert(!p4_batch(in, PG_SQL_MAX + 1, out, execute, mock_time));
    for (int i = 0; i <= BATCH_COUNT; i++) {
        in[2 * i] = 'x';
        in[2 * i + 1] = '\n';
    }
    assert(!p4_batch(in, 2 * BATCH_COUNT + 1, out, execute, mock_time));
    assert(calls == 0);
    assert(RUN("a\nb\nc") && !strcmp(out, "[{},{},{}]"));
    assert(!RUN("a\nbroken\nc") && calls == 5 && strstr(out, "item 2"));
    assert(!RUN("long\nlong") && strstr(out, "reply full"));
    assert(!RUN("slow\na") && strstr(out, "deadline"));
    puts("PASS batch framing, errors, count, size and deadline");
}
