/* Embedded frontend for the standalone backend. Execution still passes through
 * PostgresMain, exec_simple_query, the analyzer, rewriter, planner and portals. */
#include "postgres.h"
#include "fmgr.h"
#include "catalog/pg_type_d.h"
#include "executor/tuptable.h"
#include "lib/stringinfo.h"
#include "miscadmin.h"
#include "nodes/parsenodes.h"
#include "tcop/dest.h"
#include "utils/lsyscache.h"
#include "utils/builtins.h"
#include "p4pg.h"

extern const char *pg_exchange(const char *result, bool success);
extern char *pg_buffer(void);
extern int pg_expired(void);
extern int ram_last_wal_segment(void);
extern void p4_idle(void);
extern size_t pg_reply_capacity(void);
bool serving;
static bool authorizing, active, failed, has_rows, first;
static bool check_space;
static unsigned used;
static char *reply;
static size_t limit;
enum { TAIL = 128 };
// Allow for punctuation, a 20-digit uint64 count and the terminating NUL.
#define PG_CMDTAG(symbol, name, ...)                                                               \
    _Static_assert(sizeof(name) + 56 < TAIL, "command tag too long");
#include "tcop/cmdtaglist.h"
#undef PG_CMDTAG

void p4_poll(void)
{
    static unsigned ticks;
    // WAL-heavy statements can extend the log without extending the heap.
    // Use the backend's normal deferred interrupt path, never throw from
    // the WAL writer or prevent a ROLLBACK from releasing resources.
    if (active && (++ticks % PG_POLL_INTERVAL) == 0 &&
        (pg_expired() || (check_space && ram_last_wal_segment()))) {
        QueryCancelPending = true;
        InterruptPending = true;
    }
}

static void report_error(ErrorData *data)
{
    if (data->elevel >= ERROR && active) {
        failed = true;
        strlcpy(reply, data->message ? data->message : "SQL error", PG_REPLY_MAX);
    }
}

static inline void append(const char *s, size_t n)
{
    if (n >= limit - used) {
        elog(ERROR, "query result exceeds response limit");
    }
    memcpy(reply + used, s, n);
    used += n;
    reply[used] = 0;
}
#define add(s) append((s), strlen(s))

static void quoted(const char *s)
{
    add("\"");
    const unsigned char *p = (const unsigned char *)s;
    while (*p) {
        const unsigned char *start = p;
        while (*p >= 32 && *p < 127 && *p != '"' && *p != '\\') {
            p++;
        }
        if (p > start) {
            append((const char *)start, p - start);
        }
        if (!*p) {
            break;
        }
        char ch[8] = {*p, 0};
        if (*p == '"' || *p == '\\') {
            ch[0] = '\\';
            ch[1] = *p;
        } else if (*p < 32 || *p >= 127) {
            snprintf(ch, sizeof(ch), "\\u%04x", *p);
        }
        add(ch);
        p++;
    }
    add("\"");
}

static void begin(DestReceiver *self, int operation, TupleDesc desc)
{
    limit = pg_reply_capacity() - TAIL;
    has_rows = first = true;
    add("{\"columns\":[");
    for (int i = 0; i < desc->natts; i++) {
        if (i) {
            add(",");
        }
        quoted(NameStr(TupleDescAttr(desc, i)->attname));
    }
    add("],\"rows\":[");
}

static bool receive(TupleTableSlot *slot, DestReceiver *self)
{
    add(first ? "[" : ",[");
    first = false;
    for (int i = 0; i < slot->tts_tupleDescriptor->natts; i++) {
        if (i) {
            add(",");
        }
        bool isnull;
        Datum value = slot_getattr(slot, i + 1, &isnull);
        if (isnull) {
            add("null");
            continue;
        }
        Oid type = TupleDescAttr(slot->tts_tupleDescriptor, i)->atttypid;
        if (type == BOOLOID) {
            add(DatumGetBool(value) ? "true" : "false");
            continue;
        }
        char digits[24];
        if (type == INT4OID) {
            append(digits, pg_ltoa(DatumGetInt32(value), digits));
            continue;
        }
        if (type == INT2OID) {
            append(digits, pg_itoa(DatumGetInt16(value), digits));
            continue;
        }
        if (type == INT8OID) {
            append(digits, pg_lltoa(DatumGetInt64(value), digits));
            continue;
        }
        if (type == OIDOID) {
            append(digits, pg_ultoa_n(DatumGetObjectId(value), digits));
            continue;
        }
        if (type == TEXTOID || type == VARCHAROID) {
            text *val = DatumGetTextPP(value);
            const unsigned char *data = (const unsigned char *)VARDATA_ANY(val);
            size_t len = VARSIZE_ANY_EXHDR(val), j = 0;
            while (j < len && data[j] >= 32 && data[j] < 127 && data[j] != '"' && data[j] != '\\') {
                j++;
            }
            if (j == len) {
                add("\"");
                append((const char *)data, len);
                add("\"");
            }
            if ((Pointer)val != DatumGetPointer(value)) {
                pfree(val);
            }
            if (j == len) {
                continue;
            }
        }
        Oid func;
        bool varlena;
        getTypeOutputInfo(type, &func, &varlena);
        char *s = OidOutputFunctionCall(func, value);
        quoted(s);
        pfree(s);
    }
    add("]");
    return true;
}

static void noop(DestReceiver *self) {}
DestReceiver pg_receiver = {receive, begin, noop, noop, DestDebug};

void pg_end(const QueryCompletion *qc)
{
    limit = pg_reply_capacity();
    char buf[64];
    if (has_rows) {
        add("],");
    } else {
        add("{\"columns\":[],\"rows\":[],");
    }
    add("\"command\":");
    quoted(GetCommandTagName(qc->commandTag));
    snprintf(buf, sizeof(buf), ",\"affected\":" UINT64_FORMAT "}", qc->nprocessed);
    add(buf);
}

int pg_request(StringInfo in)
{
    active = false;
    const char *sql;
    if (!reply) {
        reply = pg_buffer();
        emit_log_hook = report_error;
        authorizing = true;
        sql = "SET SESSION AUTHORIZATION p4";
    } else if (authorizing) {
        if (failed || !used) {
            elog(FATAL, "failed to enter p4 role");
        }
        authorizing = false;
        sql = pg_exchange(NULL, true);
    } else {
        p4_idle();
        if (!failed && !used) {
            strlcpy(reply, "no query result", PG_REPLY_MAX);
            failed = true;
        }
        sql = pg_exchange(reply, !failed);
    }
    if (!sql) {
        return EOF;
    }
    limit = pg_reply_capacity();
    used = 0;
    failed = has_rows = false;
    check_space = false;
    active = true;
    resetStringInfo(in);
    appendStringInfoString(in, sql);
    appendStringInfoChar(in, '\0');
    return 'Q';
}

void pg_filter(List *stmts)
{
    if (authorizing) {
        return;
    }
    if (list_length(stmts) != 1) {
        elog(ERROR, "one statement required");
    }
    RawStmt *raw = linitial_node(RawStmt, stmts);
    check_space = !IsA(raw->stmt, TransactionStmt);
    if (check_space && ram_last_wal_segment()) {
        elog(ERROR, "out of space in WAL reserve");
    }
    switch (nodeTag(raw->stmt)) {
        case T_SelectStmt:
        case T_InsertStmt:
        case T_UpdateStmt:
        case T_DeleteStmt:
        case T_MergeStmt:
        case T_CreateStmt:
        case T_IndexStmt:
        case T_ViewStmt:
        case T_TransactionStmt:
        case T_PrepareStmt:
        case T_ExecuteStmt:
        case T_DeallocateStmt:
        case T_ExplainStmt:
        case T_VacuumStmt:
        case T_TruncateStmt:
        case T_VariableShowStmt:
            return;
        case T_DropStmt: {
            ObjectType kind = ((DropStmt *)raw->stmt)->removeType;
            if (kind == OBJECT_TABLE || kind == OBJECT_VIEW || kind == OBJECT_INDEX) {
                return;
            }
            break;
        }
        default:
            break;
    }
    elog(ERROR, "statement disabled on this board");
}

void p4_bench_reply(const char *report)
{
    add(report);
}
