#include <sys/reent.h>
#include <sys/time.h>
#include <stdlib.h>
#include <string.h>
struct _reent *__getreent(void)
{
    static struct _reent data;
    static FILE streams[3];
    data._stdin = streams;
    data._stdout = streams + 1;
    data._stderr = streams + 2;
    return &data;
}
void *ram_malloc(size_t n)
{
    return malloc(n);
}
void *ram_realloc(void *p, size_t n)
{
    return realloc(p, n);
}
void *ram_calloc(size_t n, size_t s)
{
    return calloc(n, s);
}
char *ram_strdup(const char *s)
{
    return strdup(s);
}
void ram_free(void *p)
{
    free(p);
}
void ram_exit(int status)
{
    __builtin_trap();
}
void ram_abort(void)
{
    ram_exit(127);
}
__attribute__((noipa)) void pg_console(const void *p, unsigned len)
{
    __asm__ volatile("");
}
void pg_random(void *p, unsigned len)
{
    __asm__ volatile("");
}
int gettimeofday(struct timeval *tv, void *tz)
{
    static unsigned ticks;
    ++ticks;
    tv->tv_sec = 1730000000 + ticks / 1000000;
    tv->tv_usec = ticks % 1000000;
    return 0;
}
int in6addr_dummy[4] __asm__("in6addr_any");
void ram__exit(int status)
{
    ram_exit(status);
}
int nanosleep(const struct timespec *t, struct timespec *r)
{
    return 0;
}
int pg_expired(void)
{
    return 0;
}
#include "p4pg.h"
size_t pg_reply_capacity(void)
{
    return PG_REPLY_MAX;
}
char *pg_buffer(void)
{
    static char buf[PG_REPLY_MAX];
    return buf;
}
extern char *ram_fgets(char *, int, FILE *);
const char *pg_exchange(const char *result, _Bool ok)
{
    static char line[1026];
    if (result) {
        if (!ok) {
            pg_console("ERROR ", 6);
        }
        pg_console(result, strlen(result));
        pg_console("\n", 1);
    }
    if (!ram_fgets(line, sizeof(line), stdin)) {
        return NULL;
    }
    line[strcspn(line, "\r\n")] = 0;
    return line;
}
int64_t bench_time(void)
{
    static int64_t fake;
    return ++fake;
}
