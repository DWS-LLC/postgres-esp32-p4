// The backend has one owner, one statement arena, and one error boundary.
// Never keep a palloc pointer in a table or outside p4pg_query.
#include "local.h"
#include "access/detoast.h"
#include "catalog/namespace.h"
#include "commands/defrem.h"
#include "mb/pg_wchar.h"
#include "utils/datum.h"
#include "utils/lsyscache.h"
#include "utils/pg_locale.h"
#include "utils/resowner_private.h"

static jmp_buf error_jump;
static char error_text[256];
static unsigned char *arena;
static size_t used;
static uintptr_t stack_start;
static MemoryContextData context;
MemoryContext CurrentMemoryContext = &context;
MemoryContext TopMemoryContext = &context;
ResourceOwner CurrentResourceOwner;
ErrorContextCallback *error_context_stack;
volatile sig_atomic_t InterruptPending;

size_t p4pg_bytes(void)
{
    return PG_ARENA + tables_bytes();
}
size_t p4pg_used(void)
{
    return used;
}

void p4pg_init(void *storage)
{
    arena = storage;
    init_tables(arena + PG_ARENA);
}

bool p4pg_query(const char *sql, char *reply, size_t capacity)
{
    if (!capacity) {
        return false;
    }
    used = 0;
    error_text[0] = 0;
    error_context_stack = NULL;
    CurrentMemoryContext = &context;
    stack_start = (uintptr_t)&capacity;
    if (setjmp(error_jump)) {
        strlcpy(reply, error_text[0] ? error_text : "backend error", capacity);
        return false;
    }
    if (!sql || !*sql || strlen(sql) > PG_SQL_MAX) {
        fail("invalid SQL length");
    }
    for (const unsigned char *p = (const unsigned char *)sql; *p; ++p) {
        if (*p > 126 || *p == '\\') {
            fail("only ASCII SQL without backslash escapes is supported");
        }
    }
    execute(sql, reply, capacity);
    return true;
}

_Noreturn void fail(const char *message)
{
    strlcpy(error_text, message, sizeof(error_text));
    longjmp(error_jump, 1);
}

void check_stack_depth(void)
{
#ifdef ESP_PLATFORM
    char marker;
    if (stack_start - (uintptr_t)&marker > 40 * 1024) {
        fail("stack limit");
    }
#endif
}

void ProcessInterrupts(void)
{
    fail("interrupted");
}

// Each chunk has a size prefix for repalloc. Per-tuple frees are deferred
// until statement end. MAXALIGN includes padding after the prefix on RV32.
void *palloc(Size size)
{
    const size_t prefix = MAXALIGN(sizeof(Size));
    if (size > PG_ARENA || prefix + MAXALIGN(size) > PG_ARENA - used) {
        fail("statement memory limit");
    }
    unsigned char *chunk = arena + used;
    used += prefix + MAXALIGN(size);
    memcpy(chunk, &size, sizeof(size));
    return chunk + prefix;
}

void *palloc0(Size n)
{
    return memset(palloc(n), 0, n);
}
void *repalloc(void *ptr, Size size)
{
    Size old;
    memcpy(&old, (char *)ptr - MAXALIGN(sizeof(Size)), sizeof(old));
    return memcpy(palloc(size), ptr, Min(old, size));
}
void pfree(void *ptr) {}
char *pstrdup(const char *s)
{
    size_t n = strlen(s) + 1;
    return memcpy(palloc(n), s, n);
}
void *MemoryContextAlloc(MemoryContext c, Size n)
{
    return palloc(n);
}
void *MemoryContextAllocZero(MemoryContext c, Size n)
{
    return palloc0(n);
}
void *MemoryContextAllocZeroAligned(MemoryContext c, Size n)
{
    return palloc0(n);
}
MemoryContext GetMemoryChunkContext(void *p)
{
    return &context;
}
void MemoryContextReset(MemoryContext c) {}
MemoryContext AllocSetContextCreateInternal(MemoryContext parent, const char *name, Size min,
                                            Size first, Size max)
{
    return &context;
}

bool errstart(int level, const char *domain)
{
    return level >= ERROR;
}
bool errstart_cold(int level, const char *domain)
{
    return errstart(level, domain);
}
int errcode(int code)
{
    return 0;
}
int geterrcode(void)
{
    return 0;
}
int errdetail(const char *fmt, ...)
{
    return 0;
}
int errhint(const char *fmt, ...)
{
    return 0;
}
int errposition(int pos)
{
    return 0;
}
#define MESSAGE(fmt, last)                                                                         \
    do {                                                                                           \
        va_list ap;                                                                                \
        va_start(ap, last);                                                                        \
        vsnprintf(error_text, sizeof(error_text), fmt, ap);                                        \
        va_end(ap);                                                                                \
        return 0;                                                                                  \
    } while (0)
int errmsg(const char *fmt, ...)
{
    MESSAGE(fmt, fmt);
}
int errmsg_internal(const char *fmt, ...)
{
    MESSAGE(fmt, fmt);
}
int errmsg_plural(const char *one, const char *many, unsigned long n, ...)
{
    MESSAGE(n == 1 ? one : many, n);
}
void errfinish(const char *file, int line, const char *func)
{
    longjmp(error_jump, 1);
}
bool errsave_start(Node *node, const char *domain)
{
    return true;
}
void errsave_finish(Node *node, const char *file, int line, const char *func)
{
    errfinish(file, line, func);
}
char *pg_strerror_r(int err, char *buf, size_t n)
{
    snprintf(buf, n, "errno %d", err);
    return buf;
}

// SQL_ASCII, C collation, only inline uncompressed varlena values.
int pg_get_client_encoding(void)
{
    return PG_SQL_ASCII;
}
int pg_database_encoding_max_length(void)
{
    return 1;
}
int pg_mbcliplen(const char *s, int len, int max)
{
    return Min(len, max);
}
int pg_mbstrlen_with_len(const char *s, int len)
{
    return strnlen(s, len);
}
bool pg_verifymbstr(const char *s, int len, bool noerror)
{
    for (int i = 0; i < len; i++) {
        if ((unsigned char)s[i] > 127 || !s[i]) {
            if (noerror) {
                return false;
            }
            fail("invalid ASCII character");
        }
    }
    return true;
}
void pg_unicode_to_server(pg_wchar c, unsigned char *s)
{
    fail("unsupported Unicode escape");
}
bool lc_collate_is_c(Oid collation)
{
    return true;
}
bool pg_locale_deterministic(pg_locale_t locale)
{
    return true;
}
pg_locale_t pg_newlocale_from_collation(Oid oid)
{
    fail("unsupported locale");
}
int pg_strncoll(const char *s, size_t n, const char *t, size_t m, pg_locale_t locale)
{
    fail("unsupported locale");
}
void namestrcpy(Name name, const char *s)
{
    memset(name, 0, NAMEDATALEN);
    strlcpy(NameStr(*name), s, NAMEDATALEN);
}
struct varlena *pg_detoast_datum_packed(struct varlena *v)
{
    if (VARATT_IS_EXTERNAL(v) || VARATT_IS_COMPRESSED(v)) {
        fail("TOAST is unavailable");
    }
    return v;
}
Size toast_raw_datum_size(Datum value)
{
    struct varlena *v = pg_detoast_datum_packed((struct varlena *)DatumGetPointer(value));
    return VARSIZE_ANY_EXHDR(v) + VARHDRSZ;
}
int16 get_typlen(Oid oid)
{
    switch (oid) {
        case INT4OID:
            return 4;
        case BOOLOID:
            return 1;
        case TEXTOID:
            return -1;
        case INT8OID:
            return 8;
        default:
            fail("unsupported type");
    }
}
#ifndef USE_FLOAT8_BYVAL
Datum Int64GetDatum(int64 v)
{
    int64 *p = palloc(sizeof(*p));
    *p = v;
    return PointerGetDatum(p);
}
#endif
int AggCheckCallContext(FunctionCallInfo fcinfo, MemoryContext *ctx)
{
    return 0;
}

// Fail closed if PG asks for a subsystem the local planner cannot provide.
char *format_type_be(Oid type)
{
    fail("unexpected type mismatch");
}
Oid get_promoted_array_type(Oid oid)
{
    fail("unsupported array");
}
void *copyObjectImpl(const void *node)
{
    fail("unsupported node copy");
}
bool equal(const void *a, const void *b)
{
    fail("unsupported node comparison");
}
int32 defGetInt32(DefElem *def)
{
    fail("unsupported DDL option");
}
char *NameListToString(List *names)
{
    fail("bad name");
}
bool EvalPlanQualFetchRowMark(EPQState *epq, Index i, TupleTableSlot *s)
{
    fail("row locks unavailable");
}
void ResourceOwnerEnlargeTupleDescs(ResourceOwner owner)
{
    fail("unexpected shared descriptor");
}
void ResourceOwnerRememberTupleDesc(ResourceOwner owner, TupleDesc d)
{
    fail("unexpected shared descriptor");
}
Datum datumCopy(Datum v, bool byval, int len)
{
    fail("missing attribute");
}
struct varlena *pg_detoast_datum(struct varlena *v)
{
    if (VARATT_IS_EXTENDED(v)) {
        fail("expected plain datum");
    }
    return v;
}
