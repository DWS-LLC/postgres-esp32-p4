#include "p4pg.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(void)
{
    void *storage = malloc(p4pg_bytes());
    if (!storage) {
        return 2;
    }
    p4pg_init(storage);
    char sql[4096], reply[PG_REPLY_MAX];
    if (!p4pg_smoke(reply, sizeof(reply))) {
        fprintf(stderr, "smoke test failed %s\n", reply);
        return 3;
    }
    while (fgets(sql, sizeof(sql), stdin)) {
        sql[strcspn(sql, "\n")] = 0;
        bool ok = p4pg_query(sql, reply, sizeof(reply));
        if (!ok) {
            fputs("ERROR ", stdout);
        }
        puts(reply);
        fflush(stdout);
    }
    free(storage);
    return 0;
}
