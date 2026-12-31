// Resolve a deliberately small type and function catalog. The resulting
// typed PostgreSQL expressions go through ExecInitExprRec and ExecInterpExpr.
#include "local.h"
#include "catalog/pg_collation_d.h"
#include "nodes/makefuncs.h"
#include "nodes/nodeFuncs.h"
#include "utils/fmgroids.h"
#include "utils/lsyscache.h"

typedef struct {
    const char *name;
    Oid arg, result, oid;
    PGFunction fn;
    int arity;
} Builtin;

static const Builtin builtins[] = {
    {"+", INT4OID, INT4OID, F_INT4PL, int4pl, 2},
    {"-", INT4OID, INT4OID, F_INT4MI, int4mi, 2},
    {"*", INT4OID, INT4OID, F_INT4MUL, int4mul, 2},
    {"/", INT4OID, INT4OID, F_INT4DIV, int4div, 2},
    {"%", INT4OID, INT4OID, F_INT4MOD, int4mod, 2},
    {"-", INT4OID, INT4OID, F_INT4UM, int4um, 1},
    {"+", INT4OID, INT4OID, F_INT4UP, int4up, 1},
    {"abs", INT4OID, INT4OID, F_ABS_INT4, int4abs, 1},
    {"gcd", INT4OID, INT4OID, F_GCD_INT4_INT4, int4gcd, 2},
    {"=", INT4OID, BOOLOID, F_INT4EQ, int4eq, 2},
    {"<>", INT4OID, BOOLOID, F_INT4NE, int4ne, 2},
    {"<", INT4OID, BOOLOID, F_INT4LT, int4lt, 2},
    {"<=", INT4OID, BOOLOID, F_INT4LE, int4le, 2},
    {">", INT4OID, BOOLOID, F_INT4GT, int4gt, 2},
    {">=", INT4OID, BOOLOID, F_INT4GE, int4ge, 2},
    {"=", BOOLOID, BOOLOID, F_BOOLEQ, booleq, 2},
    {"<>", BOOLOID, BOOLOID, F_BOOLNE, boolne, 2},
    {"=", TEXTOID, BOOLOID, F_TEXTEQ, texteq, 2},
    {"<>", TEXTOID, BOOLOID, F_TEXTNE, textne, 2},
    {"<", TEXTOID, BOOLOID, F_TEXT_LT, text_lt, 2},
    {"<=", TEXTOID, BOOLOID, F_TEXT_LE, text_le, 2},
    {">", TEXTOID, BOOLOID, F_TEXT_GT, text_gt, 2},
    {">=", TEXTOID, BOOLOID, F_TEXT_GE, text_ge, 2},
    {"||", TEXTOID, TEXTOID, F_TEXTCAT, textcat, 2},
    {"length", TEXTOID, INT4OID, F_LENGTH_TEXT, textlen, 1},
};

void fmgr_info(Oid oid, FmgrInfo *info)
{
    for (size_t i = 0; i < lengthof(builtins); ++i) {
        const Builtin *f = &builtins[i];
        if (f->oid == oid) {
            *info = (FmgrInfo){.fn_addr = f->fn,
                               .fn_oid = oid,
                               .fn_nargs = f->arity,
                               .fn_strict = true,
                               .fn_mcxt = CurrentMemoryContext};
            return;
        }
    }
    fail("function unavailable");
}

char *function_name(FuncCall *f)
{
    if (list_length(f->funcname) != 1 || f->agg_order || f->agg_filter || f->over ||
        f->agg_distinct || f->agg_within_group || f->func_variadic) {
        fail("unsupported function syntax");
    }
    return strVal(linitial(f->funcname));
}

static Expr *column(ColumnRef *c, Scope *scope)
{
    List *names = c->fields;
    if (!scope || list_length(names) > 2 || !IsA(llast(names), String)) {
        fail("invalid column reference");
    }
    char *name = strVal(llast(names));
    char *qual = list_length(names) == 2 ? strVal(linitial(names)) : NULL;
    Var *var = NULL;
    for (int i = 0; i < scope->count; ++i) {
        Source *r = &scope->rel[i];
        if (qual && strcmp(r->name, qual)) {
            continue;
        }
        for (int j = 0; j < r->desc->natts; ++j) {
            Form_pg_attribute a = TupleDescAttr(r->desc, j);
            if (strcmp(name, NameStr(a->attname))) {
                continue;
            }
            if (var) {
                fail("ambiguous column");
            }
            int slot = scope->count == 1 ? 1 : (i == 0 ? OUTER_VAR : INNER_VAR);
            var = makeVar(slot, j + 1, a->atttypid, -1, a->attcollation, 0);
        }
    }
    if (!var) {
        fail("unknown column");
    }
    return (Expr *)var;
}

static Expr *bind_checked(Node *raw, Scope *s, Oid type, unsigned depth);
static Expr *resolve(Node *raw, Scope *s, Oid expected, unsigned depth)
{
    if (!raw || depth > 24) {
        fail("invalid or too deeply nested expression");
    }
    if (IsA(raw, ColumnRef)) {
        return column((ColumnRef *)raw, s);
    }
    if (IsA(raw, A_Const)) {
        A_Const *c = (A_Const *)raw;
        Oid t = expected ? expected : INT4OID;
        Datum value = 0;
        if (!c->isnull) {
            if (IsA(&c->val, Integer)) {
                t = INT4OID;
                value = Int32GetDatum(intVal(&c->val));
            } else if (IsA(&c->val, String)) {
                t = TEXTOID;
                value = CStringGetTextDatum(strVal(&c->val));
            } else if (IsA(&c->val, Boolean)) {
                t = BOOLOID;
                value = BoolGetDatum(boolVal(&c->val));
            } else {
                fail("only int4, text and boolean literals are supported");
            }
        }
        return (Expr *)makeConst(t, -1, t == TEXTOID ? C_COLLATION_OID : InvalidOid, get_typlen(t),
                                 value, c->isnull, t != TEXTOID);
    }
    if (IsA(raw, BoolExpr)) {
        BoolExpr *b = (BoolExpr *)raw;
        List *args = NIL;
        ListCell *cell;
        foreach (cell, b->args) {
            args = lappend(args, bind_checked(lfirst(cell), s, BOOLOID, depth + 1));
        }
        return (Expr *)makeBoolExpr(b->boolop, args, b->location);
    }
    if (IsA(raw, NullTest)) {
        NullTest *n = (NullTest *)raw;
        n->arg = bind_checked((Node *)n->arg, s, InvalidOid, depth + 1);
        return (Expr *)n;
    }
    if (IsA(raw, BooleanTest)) {
        BooleanTest *n = (BooleanTest *)raw;
        n->arg = bind_checked((Node *)n->arg, s, BOOLOID, depth + 1);
        return (Expr *)n;
    }
    if (IsA(raw, CoalesceExpr)) {
        CoalesceExpr *co = (CoalesceExpr *)raw;
        List *args = NIL;
        Oid t = expected;
        ListCell *cell;
        foreach (cell, co->args) {
            Expr *arg = bind_checked(lfirst(cell), s, t, depth + 1);
            t = exprType((Node *)arg);
            args = lappend(args, arg);
        }
        co->args = args;
        co->coalescetype = t;
        return (Expr *)co;
    }
    char *name;
    List *inputs;
    if (IsA(raw, A_Expr)) {
        A_Expr *op = (A_Expr *)raw;
        if (op->kind != AEXPR_OP || list_length(op->name) != 1 || !op->rexpr) {
            fail("unsupported operator");
        }
        name = strVal(linitial(op->name));
        inputs = op->lexpr ? list_make2(op->lexpr, op->rexpr) : list_make1(op->rexpr);
    } else if (IsA(raw, FuncCall)) {
        FuncCall *f = (FuncCall *)raw;
        name = function_name(f);
        if (f->agg_star) {
            fail("unexpected star");
        }
        inputs = f->args;
    } else {
        fail("unsupported expression");
    }
    List *args = NIL;
    Oid t = InvalidOid;
    ListCell *cell;
    foreach (cell, inputs) {
        Expr *arg = bind_checked(lfirst(cell), s, t, depth + 1);
        t = exprType((Node *)arg);
        args = lappend(args, arg);
    }
    for (size_t i = 0; i < lengthof(builtins); ++i) {
        const Builtin *f = &builtins[i];
        if (f->arg == t && f->arity == list_length(args) && !strcmp(f->name, name)) {
            return (Expr *)makeFuncExpr(
                f->oid, f->result, args, f->result == TEXTOID ? C_COLLATION_OID : InvalidOid,
                t == TEXTOID ? C_COLLATION_OID : InvalidOid, COERCE_EXPLICIT_CALL);
        }
    }
    fail("unsupported function, operator or argument types");
}

static Expr *bind_checked(Node *raw, Scope *s, Oid expected, unsigned depth)
{
    Expr *expr = resolve(raw, s, expected, depth);
    if (expected && exprType((Node *)expr) != expected) {
        fail("type mismatch");
    }
    return expr;
}

Expr *bind_expr(Node *raw, Scope *scope, Oid expected)
{
    return bind_checked(raw, scope, expected, 0);
}
