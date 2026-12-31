#include "p4pg.h"
#include <string.h>

// Same code on host and board, before accepting a pending image. Leave no tables.
bool p4pg_smoke(char *reply, size_t capacity)
{
    static const struct {
        const char *sql, *result;
        bool ok;
    } cases[] = {
        {"SELECT 6 * 7 AS answer", "{\"columns\":[\"answer\"],\"rows\":[[42]]}", true},
        {"CREATE TABLE probe (k int, v int)", NULL, true},
        {"INSERT INTO probe VALUES (1,11),(2,21),(3,NULL)", NULL, true},
        {"UPDATE probe SET v = 5 / (k - 2)", "division by zero", false},
        {"SELECT sum(v) AS s, count(v) AS n FROM probe",
         "{\"columns\":[\"s\",\"n\"],\"rows\":[[32,2]]}", true},
        {"CREATE TABLE labels (k int, label text)", NULL, true},
        {"INSERT INTO labels VALUES (2,'P4')", NULL, true},
        {"SELECT label || '!' AS tag, v * 2 AS n FROM probe p JOIN labels l ON p.k=l.k WHERE v>10",
         "{\"columns\":[\"tag\",\"n\"],\"rows\":[[\"P4!\",42]]}", true},
        {"DROP TABLE labels", NULL, true},
        {"DROP TABLE probe", NULL, true},
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i) {
        if (p4pg_query(cases[i].sql, reply, capacity) != cases[i].ok ||
            (cases[i].result && strcmp(cases[i].result, reply))) {
            return false;
        }
    }
    return p4pg_pages() == 0;
}
