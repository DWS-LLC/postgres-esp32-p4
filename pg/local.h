#pragma once
#include "postgres.h"
#include "p4pg.h"
#include "executor/executor.h"
#include "utils/builtins.h"
#include "utils/memutils.h"
#include "miscadmin.h"
#include "catalog/pg_type.h"

_Noreturn void fail(const char *message);
void execute(const char *sql, char *reply, size_t capacity);
void init_tables(void *storage);
size_t tables_bytes(void);

typedef struct {
    TupleDesc desc;
    char *name;
    int id;
} Source;

typedef struct {
    Source rel[2];
    int count;
} Scope;

Expr *bind_expr(Node *raw, Scope *scope, Oid expected);
char *function_name(FuncCall *call);
