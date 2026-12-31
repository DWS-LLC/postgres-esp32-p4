// Embedded plan construction and table access. All persistent pointers stay
// out of the statement arena. A failed write never commits its staging table.
#include "local.h"
#include "access/htup_details.h"
#include "executor/nodeResult.h"
#include "executor/nodeNestloop.h"
#include "lib/stringinfo.h"
#include "nodes/makefuncs.h"
#include "nodes/nodeFuncs.h"
#include "parser/parser.h"
#include "storage/bufpage.h"

enum { TABLES = 8, PAGES = 16, COLS = 12, MAX_ROWS = 2048, MAX_READS = 32768 };
typedef struct {
    char name[NAMEDATALEN];
    char names[COLS][NAMEDATALEN];
    Oid types[COLS];
    int cols, pages;
    _Alignas(8) char data[PAGES][BLCKSZ];
} Table;

static Table *tables, *staged;
static unsigned reads;

size_t tables_bytes(void)
{
    return (TABLES + 1) * sizeof(Table);
}
void init_tables(void *storage)
{
    tables = memset(storage, 0, tables_bytes());
    staged = &tables[TABLES];
}
size_t p4pg_pages(void)
{
    size_t n = 0;
    for (int i = 0; i < TABLES; ++i) {
        n += tables[i].pages;
    }
    return n;
}

static TupleDesc descriptor(Table *t)
{
    TupleDesc desc = CreateTemplateTupleDesc(t->cols);
    for (int i = 0; i < t->cols; ++i) {
        TupleDescInitBuiltinEntry(desc, i + 1, t->names[i], t->types[i], -1, 0);
    }
    return desc;
}

static Table *find_table(char *name)
{
    for (int i = 0; i < TABLES; ++i) {
        if (tables[i].cols && !strcmp(name, tables[i].name)) {
            return &tables[i];
        }
    }
    fail("unknown table");
}

static Source source(RangeVar *range)
{
    if (!IsA(range, RangeVar) || range->schemaname || range->catalogname ||
        (range->alias && range->alias->colnames)) {
        fail("expected a local table");
    }
    Table *t = find_table(range->relname);
    return (Source){descriptor(t), range->alias ? range->alias->aliasname : t->name, t - tables};
}

// PostgreSQL ScanState plus our PSRAM page cursor. ExecScan owns all
// qualification and projection, including the no-projection fast path.
typedef struct {
    ScanState scan;
    Table *table;
    int page, offset;
    HeapTupleData tuple;
} Cursor;

static TupleTableSlot *next_tuple(ScanState *scan)
{
    Cursor *c = (Cursor *)scan;
    TupleTableSlot *slot = ExecClearTuple(scan->ss_ScanTupleSlot);
    if (++reads > MAX_READS) {
        fail("scan budget exceeded");
    }
    while (c->page < c->table->pages) {
        Page page = c->table->data[c->page];
        if (++c->offset > PageGetMaxOffsetNumber(page)) {
            ++c->page;
            c->offset = 0;
            continue;
        }
        ItemId line = PageGetItemId(page, c->offset);
        c->tuple.t_data = (HeapTupleHeader)PageGetItem(page, line);
        c->tuple.t_len = ItemIdGetLength(line);
        ItemPointerSet(&c->tuple.t_self, c->page, c->offset);
        return ExecStoreHeapTuple(&c->tuple, slot, false);
    }
    return slot;
}

static TupleTableSlot *scan_next(PlanState *ps)
{
    return ExecScan((ScanState *)ps, next_tuple, NULL);
}

void ExecReScan(PlanState *ps)
{
    if (!IsA(ps, ScanState)) {
        fail("unsupported rescan");
    }
    Cursor *c = (Cursor *)ps;
    c->page = c->offset = 0;
}

PlanState *ExecInitNode(Plan *plan, EState *estate, int flags)
{
    if (!plan) {
        return NULL;
    }
    if (IsA(plan, Result)) {
        return (PlanState *)ExecInitResult((Result *)plan, estate, flags);
    }
    if (IsA(plan, NestLoop)) {
        return (PlanState *)ExecInitNestLoop((NestLoop *)plan, estate, flags);
    }
    if (!IsA(plan, SeqScan)) {
        fail("unsupported plan");
    }
    Cursor *c = palloc0(sizeof(*c));
    c->table = &tables[((Scan *)plan)->scanrelid - 1];
    TupleDesc desc = descriptor(c->table);
    PlanState *ps = &c->scan.ps;
    ps->type = T_ScanState;
    ps->plan = plan;
    ps->state = estate;
    ps->ExecProcNode = scan_next;
    ExecAssignExprContext(estate, ps);
    ExecInitScanTupleSlot(estate, &c->scan, desc, &TTSOpsHeapTuple);
    ps->qual = ExecInitQual(plan->qual, ps);
    if (plan->targetlist) {
        ExecInitResultTupleSlotTL(ps, &TTSOpsVirtual);
        ExecAssignProjectionInfo(ps, desc);
    } else {
        ps->ps_ResultTupleDesc = desc;
        ps->resultops = &TTSOpsHeapTuple;
        ps->resultopsfixed = ps->resultopsset = true;
    }
    return ps;
}

static Plan *scan_plan(Source *r)
{
    SeqScan *node = makeNode(SeqScan);
    node->scan.scanrelid = r->id + 1;
    return (Plan *)node;
}

static List *qualification(Node *node, Scope *scope)
{
    return node ? list_make1(bind_expr(node, scope, BOOLOID)) : NIL;
}

static Plan *select_plan(SelectStmt *stmt, Scope *scope)
{
    if (stmt->distinctClause || stmt->intoClause || stmt->havingClause || stmt->windowClause ||
        stmt->valuesLists || stmt->lockingClause || stmt->withClause || stmt->op != SETOP_NONE ||
        list_length(stmt->fromClause) > 1 || !stmt->targetList) {
        fail("unsupported SELECT clause");
    }
    if (!stmt->fromClause) {
        Result *result = makeNode(Result);
        result->resconstantqual = (Node *)qualification(stmt->whereClause, scope);
        return (Plan *)result;
    }
    Node *from = linitial(stmt->fromClause);
    Plan *plan;
    if (IsA(from, JoinExpr)) {
        JoinExpr *join = (JoinExpr *)from;
        if ((join->jointype != JOIN_INNER && join->jointype != JOIN_LEFT) || join->isNatural ||
            join->usingClause || join->alias) {
            fail("expected INNER or LEFT JOIN with ON");
        }
        scope->count = 2;
        scope->rel[0] = source((RangeVar *)join->larg);
        scope->rel[1] = source((RangeVar *)join->rarg);
        if (!strcmp(scope->rel[0].name, scope->rel[1].name)) {
            fail("duplicate relation");
        }
        NestLoop *loop = makeNode(NestLoop);
        loop->join.jointype = join->jointype;
        loop->join.joinqual = qualification(join->quals, scope);
        plan = (Plan *)loop;
        outerPlan(plan) = scan_plan(&scope->rel[0]);
        innerPlan(plan) = scan_plan(&scope->rel[1]);
    } else {
        scope->count = 1;
        scope->rel[0] = source((RangeVar *)from);
        plan = scan_plan(&scope->rel[0]);
    }
    plan->qual = qualification(stmt->whereClause, scope);
    return plan;
}

static void quote(StringInfo out, const char *str, size_t n)
{
    appendStringInfoChar(out, '"');
    for (size_t i = 0; i < n; ++i) {
        unsigned char c = str[i];
        if (c < 32) {
            appendStringInfo(out, "\\u%04x", c);
        } else {
            if (c == '"' || c == '\\') {
                appendStringInfoChar(out, '\\');
            }
            appendStringInfoChar(out, c);
        }
    }
    appendStringInfoChar(out, '"');
}

static void emit(StringInfo out, Datum d, bool null, Oid type)
{
    if (null) {
        appendStringInfoString(out, "null");
    } else if (type == INT4OID) {
        appendStringInfo(out, "%d", DatumGetInt32(d));
    } else if (type == INT8OID) {
        appendStringInfo(out, INT64_FORMAT, DatumGetInt64(d));
    } else if (type == BOOLOID) {
        appendStringInfoString(out, DatumGetBool(d) ? "true" : "false");
    } else if (type == TEXTOID) {
        text *v = DatumGetTextPP(d);
        quote(out, VARDATA_ANY(v), VARSIZE_ANY_EXHDR(v));
    } else {
        fail("unexpected output type");
    }
}

// Upper operations are local. PostgreSQL evaluates the projected arguments.
// SUM and COUNT use PG's transition functions, with 64-bit results even on RV32.
typedef enum { PLAIN, COUNT, SUM, MINIMUM, MAXIMUM } Aggregate;
typedef struct {
    Datum v[COLS];
    bool null[COLS];
} Row;
typedef struct {
    int n;
    char *names[COLS];
    Oid types[COLS];
    Aggregate agg[COLS];
    int keys[COLS], nkeys;
    bool desc[COLS], nulls_first[COLS];
} Output;

static void target(Plan *plan, Output *o, Expr *expr, char *name, Aggregate agg)
{
    if (o->n == COLS) {
        fail("too many result columns");
    }
    int i = o->n++;
    o->names[i] = name;
    o->types[i] = agg == COUNT || agg == SUM ? INT8OID : exprType((Node *)expr);
    o->agg[i] = agg;
    plan->targetlist = lappend(plan->targetlist, makeTargetEntry(expr, i + 1, name, false));
}

static void add_target(Plan *plan, Output *o, Scope *scope, ResTarget *res)
{
    Node *raw = res->val;
    char *name = res->name;
    Aggregate agg = PLAIN;
    if (IsA(raw, ColumnRef)) {
        List *fields = ((ColumnRef *)raw)->fields;
        if (IsA(llast(fields), A_Star)) {
            if (name || list_length(fields) > 2) {
                fail("unsupported star");
            }
            int before = o->n;
            for (int i = 0; i < scope->count; ++i) {
                Source *r = &scope->rel[i];
                if (list_length(fields) == 2 && strcmp(strVal(linitial(fields)), r->name)) {
                    continue;
                }
                int slot = scope->count == 1 ? 1 : (i == 0 ? OUTER_VAR : INNER_VAR);
                for (int j = 0; j < r->desc->natts; ++j) {
                    Form_pg_attribute a = TupleDescAttr(r->desc, j);
                    Var *v = makeVar(slot, j + 1, a->atttypid, -1, a->attcollation, 0);
                    target(plan, o, (Expr *)v, NameStr(a->attname), PLAIN);
                }
            }
            if (before == o->n) {
                fail("unknown table for star");
            }
            return;
        }
        if (!name) {
            name = strVal(llast(fields));
        }
    }
    if (IsA(raw, FuncCall)) {
        FuncCall *f = (FuncCall *)raw;
        char *func = function_name(f);
        if (!name) {
            name = func;
        }
        if (!strcmp(func, "count")) {
            agg = COUNT;
        }
        if (!strcmp(func, "sum")) {
            agg = SUM;
        }
        if (!strcmp(func, "min")) {
            agg = MINIMUM;
        }
        if (!strcmp(func, "max")) {
            agg = MAXIMUM;
        }
        if (agg != PLAIN) {
            if (agg == COUNT && f->agg_star) {
                Expr *one = (Expr *)makeConst(INT4OID, -1, 0, 4, Int32GetDatum(1), false, true);
                target(plan, o, one, name, COUNT);
                return;
            }
            if (list_length(f->args) != 1) {
                fail("expected one aggregate argument");
            }
            raw = linitial(f->args);
        }
    }
    Expr *expr = bind_expr(raw, scope, agg == PLAIN || agg == COUNT ? InvalidOid : INT4OID);
    target(plan, o, expr, name ? name : "?column?", agg);
}

static int literal_number(Node *node)
{
    if (!IsA(node, A_Const)) {
        fail("expected integer constant");
    }
    A_Const *c = (A_Const *)node;
    if (c->isnull || !IsA(&c->val, Integer) || intVal(&c->val) < 0) {
        fail("expected nonnegative integer");
    }
    return intVal(&c->val);
}

static int output_index(Output *o, Node *node)
{
    if (IsA(node, A_Const)) {
        int n = literal_number(node);
        if (n && n <= o->n) {
            return n - 1;
        }
    }
    if (!IsA(node, ColumnRef) || list_length(((ColumnRef *)node)->fields) != 1 ||
        !IsA(linitial(((ColumnRef *)node)->fields), String)) {
        fail("use output name or position");
    }
    char *name = strVal(linitial(((ColumnRef *)node)->fields));
    int found = -1;
    for (int i = 0; i < o->n; ++i) {
        if (!strcmp(o->names[i], name)) {
            if (found >= 0) {
                fail("ambiguous output column");
            }
            found = i;
        }
    }
    if (found < 0) {
        fail("unknown output column");
    }
    return found;
}

static int compare(Datum a, Datum b, Oid type)
{
    if (type == TEXTOID) {
        text *x = DatumGetTextPP(a), *y = DatumGetTextPP(b);
        size_t m = VARSIZE_ANY_EXHDR(x), n = VARSIZE_ANY_EXHDR(y);
        int cmp = memcmp(VARDATA_ANY(x), VARDATA_ANY(y), Min(m, n));
        return cmp ? (cmp > 0 ? 1 : -1) : (m > n) - (m < n);
    }
    int64 x = type == INT8OID ? DatumGetInt64(a) : DatumGetInt32(a);
    int64 y = type == INT8OID ? DatumGetInt64(b) : DatumGetInt32(b);
    return (x > y) - (x < y);
}

static int order_rows(const void *left, const void *right, void *arg)
{
    const Row *a = *(Row *const *)left, *b = *(Row *const *)right;
    Output *o = arg;
    for (int j = 0; j < o->nkeys; ++j) {
        int i = o->keys[j];
        if (a->null[i] != b->null[i]) {
            return a->null[i] == o->nulls_first[j] ? -1 : 1;
        }
        if (a->null[i]) {
            continue;
        }
        int cmp = compare(a->v[i], b->v[i], o->types[i]);
        if (cmp) {
            return o->desc[j] ? -cmp : cmp;
        }
    }
    return 0;
}

static Row *new_group(Output *o)
{
    Row *r = palloc0(sizeof(Row));
    for (int i = 0; i < o->n; ++i) {
        if (o->agg[i] == COUNT) {
            r->v[i] = Int64GetDatum(0);
        } else {
            r->null[i] = true;
        }
    }
    return r;
}

static void accumulate(Output *o, Row *r, TupleTableSlot *slot)
{
    LOCAL_FCINFO(fc, 2);
    for (int i = 0; i < o->n; ++i) {
        Datum v = slot->tts_values[i];
        if (slot->tts_isnull[i]) {
            continue;
        }
        InitFunctionCallInfoData(*fc, NULL, 2, InvalidOid, NULL, NULL);
        fc->args[0] = (NullableDatum){r->v[i], r->null[i]};
        fc->args[1] = (NullableDatum){v, false};
        switch (o->agg[i]) {
            case COUNT:
                fc->nargs = 1;
                r->v[i] = int8inc(fc);
                break;
            case SUM:
                r->v[i] = int4_sum(fc);
                break;
            case MINIMUM:
                r->v[i] = r->null[i] ? v : int4smaller(fc);
                break;
            case MAXIMUM:
                r->v[i] = r->null[i] ? v : int4larger(fc);
                break;
            case PLAIN:
                r->v[i] = v;
                break;
        }
        r->null[i] = false;
    }
}

static void select_rows(SelectStmt *stmt, StringInfo out)
{
    Scope scope = {0};
    Plan *plan = select_plan(stmt, &scope);
    Output o = {0};
    ListCell *cell;
    foreach (cell, stmt->targetList) {
        add_target(plan, &o, &scope, lfirst(cell));
    }
    if (list_length(stmt->groupClause) > 1 || stmt->groupDistinct ||
        list_length(stmt->sortClause) > COLS || stmt->limitOption == LIMIT_OPTION_WITH_TIES) {
        fail("unsupported grouping, sort or limit");
    }
    int key = stmt->groupClause ? output_index(&o, linitial(stmt->groupClause)) : -1;
    bool aggregate = key >= 0;
    for (int i = 0; i < o.n; ++i) {
        aggregate |= o.agg[i] != PLAIN;
    }
    for (int i = 0; i < o.n; ++i) {
        if (aggregate && ((o.agg[i] == PLAIN) != (i == key))) {
            fail("expected aggregates and at most one projected group key");
        }
    }
    foreach (cell, stmt->sortClause) {
        SortBy *sort = lfirst(cell);
        if (sort->useOp) {
            fail("unsupported sort operator");
        }
        int j = o.nkeys++;
        o.keys[j] = output_index(&o, sort->node);
        o.desc[j] = sort->sortby_dir == SORTBY_DESC;
        o.nulls_first[j] = sort->sortby_nulls == SORTBY_NULLS_DEFAULT
                               ? o.desc[j]
                               : sort->sortby_nulls == SORTBY_NULLS_FIRST;
    }
    int limit = stmt->limitCount ? literal_number(stmt->limitCount) : MAX_ROWS;
    int offset = stmt->limitOffset ? literal_number(stmt->limitOffset) : 0;
    PlanState *ps = ExecInitNode(plan, CreateExecutorState(), 0);
    Row **rows = palloc_array(Row *, MAX_ROWS);
    int n = 0;
    if (aggregate && key < 0) {
        rows[n++] = new_group(&o);
    }
    unsigned comparisons = 0;
    for (;;) {
        if (!aggregate && !o.nkeys && n >= offset && n - offset >= limit && stmt->limitCount) {
            break;
        }
        TupleTableSlot *slot = ExecProcNode(ps);
        if (TupIsNull(slot)) {
            break;
        }
        if (!aggregate) {
            if (n == MAX_ROWS) {
                fail("row limit");
            }
            Row *r = rows[n++] = palloc(sizeof(Row));
            memcpy(r->v, slot->tts_values, o.n * sizeof(Datum));
            memcpy(r->null, slot->tts_isnull, o.n * sizeof(bool));
            continue;
        }
        int j = 0;
        if (key >= 0) {
            for (; j < n; ++j) {
                if (++comparisons > 65536) {
                    fail("group budget exceeded");
                }
                if (slot->tts_isnull[key] == rows[j]->null[key] &&
                    (slot->tts_isnull[key] ||
                     !compare(slot->tts_values[key], rows[j]->v[key], o.types[key]))) {
                    break;
                }
            }
            if (j == n) {
                if (n == MAX_ROWS) {
                    fail("group limit");
                }
                rows[n++] = new_group(&o);
            }
        }
        accumulate(&o, rows[j], slot);
    }
    if (o.nkeys) {
        qsort_arg(rows, n, sizeof(*rows), order_rows, &o);
    }
    appendStringInfoString(out, "{\"columns\":[");
    for (int i = 0; i < o.n; ++i) {
        if (i) {
            appendStringInfoChar(out, ',');
        }
        quote(out, o.names[i], strlen(o.names[i]));
    }
    appendStringInfoString(out, "],\"rows\":[");
    for (int j = offset; j < n && j - offset < limit; ++j) {
        if (j != offset) {
            appendStringInfoChar(out, ',');
        }
        appendStringInfoChar(out, '[');
        for (int i = 0; i < o.n; ++i) {
            if (i) {
                appendStringInfoChar(out, ',');
            }
            emit(out, rows[j]->v[i], rows[j]->null[i], o.types[i]);
        }
        appendStringInfoChar(out, ']');
        if (out->len >= PG_REPLY_MAX) {
            fail("result too large");
        }
    }
    appendStringInfoString(out, "]}");
}

static void store_tuple(TupleDesc desc, Datum *values, bool *nulls)
{
    HeapTuple tuple = heap_form_tuple(desc, values, nulls);
    if (!staged->pages ||
        PageGetHeapFreeSpace(staged->data[staged->pages - 1]) < MAXALIGN(tuple->t_len)) {
        if (staged->pages >= PAGES) {
            fail("table full");
        }
        PageInit(staged->data[staged->pages++], BLCKSZ, 0);
    }
    if (!PageAddItem(staged->data[staged->pages - 1], (Item)tuple->t_data, tuple->t_len,
                     InvalidOffsetNumber, false, true)) {
        fail("tuple too large");
    }
}

static int column_index(Table *t, ResTarget *r)
{
    if (!r->name || r->indirection) {
        fail("invalid column");
    }
    for (int j = 0; j < t->cols; ++j) {
        if (!strcmp(r->name, t->names[j])) {
            return j;
        }
    }
    fail("unknown column");
}

static Table *create_table(CreateStmt *stmt)
{
    RangeVar *r = stmt->relation;
    if (r->schemaname || r->catalogname || stmt->inhRelations || stmt->partbound ||
        stmt->partspec || stmt->ofTypename || stmt->constraints || stmt->options ||
        stmt->tablespacename || stmt->accessMethod || stmt->if_not_exists ||
        stmt->oncommit != ONCOMMIT_NOOP || !stmt->tableElts ||
        list_length(stmt->tableElts) > COLS) {
        fail("expected a simple local table with 1-12 columns");
    }
    Table *dest = NULL;
    for (int i = 0; i < TABLES; ++i) {
        if (!tables[i].cols) {
            dest = &tables[i];
        } else if (!strcmp(r->relname, tables[i].name)) {
            fail("duplicate table");
        }
    }
    if (!dest) {
        fail("table limit");
    }
    memset(staged, 0, offsetof(Table, data));
    strlcpy(staged->name, r->relname, NAMEDATALEN);
    ListCell *cell;
    foreach (cell, stmt->tableElts) {
        ColumnDef *col = lfirst(cell);
        if (!IsA(col, ColumnDef) || col->constraints || col->collClause || col->compression ||
            col->storage_name || !col->typeName) {
            fail("unsupported column option or constraint");
        }
        TypeName *type = col->typeName;
        if (!type->names || type->arrayBounds || type->typmods || type->setof ||
            (list_length(type->names) != 1 &&
             (list_length(type->names) != 2 ||
              strcmp(strVal(linitial(type->names)), "pg_catalog")))) {
            fail("unsupported type");
        }
        char *name = strVal(llast(type->names));
        Oid oid;
        if (!strcmp(name, "int4")) {
            oid = INT4OID;
        } else if (!strcmp(name, "text")) {
            oid = TEXTOID;
        } else if (!strcmp(name, "bool")) {
            oid = BOOLOID;
        } else {
            fail("supported types are int4, text, boolean");
        }
        for (int j = 0; j < staged->cols; ++j) {
            if (!strcmp(staged->names[j], col->colname)) {
                fail("duplicate column");
            }
        }
        strlcpy(staged->names[staged->cols], col->colname, NAMEDATALEN);
        staged->types[staged->cols++] = oid;
    }
    return dest;
}

static Table *insert_rows(InsertStmt *stmt, int *count)
{
    Source r = source(stmt->relation);
    Table *dest = &tables[r.id];
    if (stmt->withClause || stmt->returningList || stmt->onConflictClause || stmt->override ||
        !stmt->selectStmt || !IsA(stmt->selectStmt, SelectStmt)) {
        fail("expected INSERT VALUES");
    }
    SelectStmt *in = (SelectStmt *)stmt->selectStmt;
    if (!in->valuesLists || in->sortClause || in->limitOffset || in->limitCount || in->withClause ||
        in->lockingClause || in->op != SETOP_NONE) {
        fail("expected simple VALUES");
    }
    int mapping[COLS];
    bool assigned[COLS] = {0};
    int width = stmt->cols ? list_length(stmt->cols) : dest->cols;
    if (width > dest->cols) {
        fail("too many columns");
    }
    for (int i = 0; i < width; ++i) {
        int j = stmt->cols ? column_index(dest, list_nth(stmt->cols, i)) : i;
        if (assigned[j]) {
            fail("duplicate column");
        }
        mapping[i] = j;
        assigned[j] = true;
    }
    memcpy(staged, dest, offsetof(Table, data) + dest->pages * BLCKSZ);
    ExprContext *ctx = CreateExprContext(CreateExecutorState());
    ListCell *cell;
    foreach (cell, in->valuesLists) {
        List *row = lfirst(cell);
        if (list_length(row) != width) {
            fail("wrong number of values");
        }
        Datum values[COLS] = {0};
        bool nulls[COLS];
        memset(nulls, true, sizeof(nulls));
        for (int i = 0; i < width; ++i) {
            int j = mapping[i];
            Expr *expr = bind_expr(list_nth(row, i), NULL, dest->types[j]);
            ExprState *state = ExecInitExpr(expr, NULL);
            values[j] = ExecEvalExprSwitchContext(state, ctx, &nulls[j]);
        }
        store_tuple(r.desc, values, nulls);
        ++*count;
    }
    return dest;
}

static Table *rewrite_rows(RangeVar *range, Node *where, List *changes, int *count)
{
    Scope scope = {.count = 1, .rel = {source(range)}};
    Table *dest = &tables[scope.rel[0].id];
    memcpy(staged, dest, offsetof(Table, data));
    staged->pages = 0;
    PlanState *ps = ExecInitNode(scan_plan(&scope.rel[0]), CreateExecutorState(), 0);
    ExprContext *ctx = ps->ps_ExprContext;
    ExprState *qual = ExecInitQual(qualification(where, &scope), ps);
    ExprState *updates[COLS] = {0};
    ListCell *cell;
    foreach (cell, changes) {
        ResTarget *target = lfirst(cell);
        int j = column_index(dest, target);
        if (updates[j]) {
            fail("duplicate assignment");
        }
        updates[j] = ExecInitExpr(bind_expr(target->val, &scope, dest->types[j]), ps);
    }
    for (;;) {
        TupleTableSlot *slot = ExecProcNode(ps);
        if (TupIsNull(slot)) {
            break;
        }
        ctx->ecxt_scantuple = slot;
        bool match = ExecQual(qual, ctx);
        if (match) {
            ++*count;
        }
        if (match && !changes) {
            continue;
        }
        slot_getallattrs(slot);
        Datum values[COLS];
        bool nulls[COLS];
        for (int i = 0; i < dest->cols; ++i) {
            if (match && updates[i]) {
                values[i] = ExecEvalExprSwitchContext(updates[i], ctx, &nulls[i]);
            } else {
                values[i] = slot->tts_values[i];
                nulls[i] = slot->tts_isnull[i];
            }
        }
        store_tuple(scope.rel[0].desc, values, nulls);
    }
    return dest;
}

void execute(const char *sql, char *reply, size_t capacity)
{
    reads = 0;
    List *parsed = raw_parser(sql, RAW_PARSE_DEFAULT);
    if (list_length(parsed) != 1) {
        fail("expected one statement");
    }
    Node *stmt = ((RawStmt *)linitial(parsed))->stmt;
    StringInfo out = makeStringInfo();
    int count = 0;
    Table *dest = NULL;
    const char *command = NULL;
    if (IsA(stmt, SelectStmt)) {
        select_rows((SelectStmt *)stmt, out);
    } else if (IsA(stmt, CreateStmt)) {
        dest = create_table((CreateStmt *)stmt);
        command = "CREATE TABLE";
    } else if (IsA(stmt, InsertStmt)) {
        dest = insert_rows((InsertStmt *)stmt, &count);
        command = "INSERT";
    } else if (IsA(stmt, DeleteStmt)) {
        DeleteStmt *d = (DeleteStmt *)stmt;
        if (d->usingClause || d->withClause || d->returningList) {
            fail("unsupported DELETE clause");
        }
        dest = rewrite_rows(d->relation, d->whereClause, NIL, &count);
        command = "DELETE";
    } else if (IsA(stmt, UpdateStmt)) {
        UpdateStmt *u = (UpdateStmt *)stmt;
        if (u->fromClause || u->withClause || u->returningList) {
            fail("unsupported UPDATE clause");
        }
        dest = rewrite_rows(u->relation, u->whereClause, u->targetList, &count);
        command = "UPDATE";
    } else if (IsA(stmt, DropStmt)) {
        DropStmt *d = (DropStmt *)stmt;
        if (d->removeType != OBJECT_TABLE || list_length(d->objects) != 1 ||
            list_length((List *)linitial(d->objects)) != 1 || d->behavior != DROP_RESTRICT ||
            d->missing_ok) {
            fail("expected DROP TABLE name");
        }
        dest = find_table(strVal(linitial((List *)linitial(d->objects))));
        memset(staged, 0, offsetof(Table, data));
        command = "DROP TABLE";
    } else {
        fail("unsupported statement");
    }
    if (command) {
        appendStringInfo(out, "{\"command\":\"%s\",\"affected\":%d}", command, count);
    }
    if ((size_t)out->len >= capacity) {
        fail("result too large");
    }
    memcpy(reply, out->data, out->len + 1);
    if (dest) {
        memcpy(dest, staged, offsetof(Table, data) + staged->pages * BLCKSZ);
    }
}
