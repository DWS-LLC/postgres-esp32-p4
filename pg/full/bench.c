/* The three pgbench workloads follow PostgreSQL 16.13 src/bin/pgbench/pgbench.c
 * (see ../COPYRIGHT). Fixed, signed benchmark requests only. No generated SQL. */
#include "postgres.h"
#include "access/xact.h"
#include "access/xlog.h"
#include "postmaster/bgwriter.h"
#include "catalog/pg_type_d.h"
#include "executor/spi.h"
#include "executor/tuptable.h"
#include "miscadmin.h"
#include "utils/memutils.h"
#include "utils/snapmgr.h"
#include "p4pg.h"

enum { FIXED, READ, UPDATE_ACCOUNT, TELLER, BRANCH, HIST, NUM_PLANS };
enum { MAX_TX = 1024, ACCOUNTS = 1000 };
static const char *const statements[] = {
    "SELECT 6*7",
    "SELECT abalance FROM public.pgbench_accounts WHERE aid=$1",
    "UPDATE public.pgbench_accounts SET abalance=abalance+$2 WHERE aid=$1",
    "UPDATE public.pgbench_tellers SET tbalance=tbalance+$2 WHERE tid=$3",
    "UPDATE public.pgbench_branches SET bbalance=bbalance+$2 WHERE bid=1",
    "INSERT INTO public.pgbench_history(tid,bid,aid,delta,mtime) VALUES "
    "($3,1,$1,$2,CURRENT_TIMESTAMP)"};

typedef struct {
    const char *name;
    int n;
    int order[5];
} Workload;
static const Workload workloads[] = {
    {"fixed", 1, {FIXED}},
    {"select-only", 1, {READ}},
    {"simple-update", 3, {UPDATE_ACCOUNT, READ, HIST}},
    {"tpcb-like", 5, {UPDATE_ACCOUNT, READ, TELLER, BRANCH, HIST}}};

extern int64 bench_time(void);
extern void p4_bench_reply(const char *);
extern unsigned ram_used(void);

static XLogRecPtr previous_checkpoint;
static unsigned checkpoints;
unsigned p4_auto_count(void)
{
    return checkpoints;
}

static void checkpoint_idle(void)
{
    if (IsTransactionOrTransactionBlock()) {
        elog(ERROR, "finish the transaction first");
    }
    // Like the SQL utility command, BufferSync needs a live resource owner.
    SetCurrentStatementStartTimestamp();
    StartTransactionCommand();
    RequestCheckpoint(CHECKPOINT_FORCE | CHECKPOINT_WAIT);
    CommitTransactionCommand();
    previous_checkpoint = GetXLogInsertRecPtr();
}

// Between completed commands, never inside a user transaction or failed block.
void p4_idle(void)
{
    if (IsTransactionOrTransactionBlock()) {
        return;
    }
    XLogRecPtr ptr = GetXLogInsertRecPtr();
    if (!previous_checkpoint) {
        previous_checkpoint = ptr;
    }
    XLogRecPtr distance = ptr - previous_checkpoint;
    if (distance >= 1024 * 1024 || (ram_used() >= 2304 && distance >= 256 * 1024)) {
        previous_checkpoint = ptr;
        checkpoint_idle();
        checkpoints++;
    }
}

void p4_checkpoint(void)
{
    checkpoint_idle();
    p4_bench_reply("{\"command\":\"CHECKPOINT\",\"rows\":[]}");
}

// The benchmark needs exactly one non-null int4. Consume it directly from
// the executor's slot without allocating an SPI tuple table for each read.
typedef struct {
    DestReceiver base;
    int32 value;
    unsigned rows;
} PointResult;

static bool point_value(TupleTableSlot *slot, DestReceiver *dest)
{
    PointResult *out = (PointResult *)dest;
    bool isnull;
    Datum datum = slot_getattr(slot, 1, &isnull);
    if (isnull || ++out->rows != 1) {
        elog(ERROR, "expected one integer");
    }
    out->value = DatumGetInt32(datum);
    return true;
}
static void point_start(DestReceiver *dest, int op, TupleDesc desc)
{
    if (desc->natts != 1 || TupleDescAttr(desc, 0)->atttypid != INT4OID) {
        elog(ERROR, "expected int4");
    }
}
static void point_done(DestReceiver *dest) {}

static uint32 next_random(uint32 *p)
{
    uint32 x = *p;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return *p = x;
}

static int cmp_time(const void *a, const void *b)
{
    unsigned x = *(const unsigned *)a, y = *(const unsigned *)b;
    return (x > y) - (x < y);
}

static void begin_tx(void)
{
    SetCurrentStatementStartTimestamp();
    StartTransactionCommand();
    if (SPI_connect() != SPI_OK_CONNECT) {
        elog(ERROR, "SPI connect failed");
    }
}
static void finish_tx(void)
{
    if (SPI_finish() != SPI_OK_FINISH) {
        elog(ERROR, "SPI finish failed");
    }
    CommitTransactionCommand();
}

void p4_benchmark(const char *args)
{
    static SPIPlanPtr plans[NUM_PLANS];
    char name[24], tail, report[512];
    unsigned count, seed, batch;
    const Workload *w = NULL;
    if (IsTransactionOrTransactionBlock()) {
        elog(ERROR, "finish the transaction first");
    }
    if (sscanf(args, "%23s %u %u %u %c", name, &count, &seed, &batch, &tail) != 4 || !seed ||
        !count || count > MAX_TX || !batch || batch > 16) {
        elog(ERROR, "expected workload, 1..1024 transactions, nonzero seed and 1..16 operations");
    }
    for (int i = 0; i < lengthof(workloads); i++) {
        if (!strcmp(name, workloads[i].name)) {
            w = workloads + i;
        }
    }
    if (!w) {
        elog(ERROR, "unknown benchmark");
    }
    if (w->n > 1 && (count > 128 || batch != 1 || ram_used() > 3200)) {
        elog(ERROR, "write benchmark outside resource limits");
    }

    MemoryContext caller = CurrentMemoryContext;
    int64 start = bench_time();
    begin_tx();
    Oid types[] = {INT4OID, INT4OID, INT4OID};
    for (int i = 0; i < w->n; i++) {
        int k = w->order[i];
        if (plans[k]) {
            continue;
        }
        SPIPlanPtr p = SPI_prepare_cursor(statements[k], 3, types, CURSOR_OPT_GENERIC_PLAN);
        if (!p || SPI_keepplan(p) != 0) {
            elog(ERROR, "cannot cache SPI plan");
        }
        plans[k] = p;
    }
    finish_tx();

    MemoryContextSwitchTo(caller);
    ParamListInfo params = makeParamList(3);
    for (int i = 0; i < 3; i++) {
        params->params[i].isnull = false;
        params->params[i].ptype = INT4OID;
        params->params[i].pflags = PARAM_FLAG_CONST;
    }
    PointResult point = {{point_value, point_start, point_done, point_done, DestDebug}};
    SPIExecuteOptions options = {.read_only = w->n == 1, .params = params};
    unsigned samples[MAX_TX], done = 0;
    int64 sum = 0, begin = bench_time(), now = begin;
    while (done < count && now - start < 700000) {
        int64 before = now;
        begin_tx();
        PushActiveSnapshot(GetTransactionSnapshot());
        for (int j = 0; j < batch; j++) {
            int aid = 1 + next_random(&seed) % ACCOUNTS;
            int delta = (int)(next_random(&seed) % 10001) - 5000;
            int tid = 1 + next_random(&seed) % 10;
            params->params[0].value = Int32GetDatum(aid);
            params->params[1].value = Int32GetDatum(delta);
            params->params[2].value = Int32GetDatum(tid);
            for (int i = 0; i < w->n; i++) {
                int k = w->order[i];
                point.rows = 0;
                options.dest = k == FIXED || k == READ ? &point.base : NULL;
                int rc = SPI_execute_plan_extended(plans[k], &options);
                int expect = (k == FIXED || k == READ) ? SPI_OK_SELECT
                             : (k == HIST)             ? SPI_OK_INSERT
                                                       : SPI_OK_UPDATE;
                if (rc != expect || (rc == SPI_OK_SELECT ? point.rows : SPI_processed) != 1) {
                    elog(ERROR, "benchmark schema or row count mismatch");
                }
                if (rc == SPI_OK_SELECT) {
                    sum += point.value;
                }
            }
        }
        PopActiveSnapshot();
        finish_tx();
        now = bench_time();
        samples[done++] = now - before;
    }
    MemoryContextSwitchTo(caller);
    pfree(params);
    if (!done) {
        elog(ERROR, "benchmark setup timeout");
    }
    qsort(samples, done, sizeof(*samples), cmp_time);
    snprintf(report, sizeof(report),
             "{\"command\":\"BENCH\",\"workload\":\"%s\",\"transactions\":%u,"
             "\"operations\":%u,\"us\":" INT64_FORMAT ",\"setup_us\":" INT64_FORMAT
             ",\"p50_us\":%u,\"p95_us\":%u,\"max_us\":%u,\"seed\":%u,\"sum\":" INT64_FORMAT "}",
             name, done, done * batch, now - begin, begin - start, samples[(done - 1) / 2],
             samples[(done * 95 - 1) / 100], samples[done - 1], seed, sum);
    p4_bench_reply(report);
}
