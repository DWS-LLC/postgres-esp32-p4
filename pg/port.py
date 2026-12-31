"""Prepare a private, reproducible subset. Never edit the reference source."""
from pathlib import Path
import shutil

here = Path(__file__).resolve().parent
work = here.parent / ".pg"
src = work / "postgresql-16.13/src"
out = work / "port"
out.mkdir(exist_ok=True)
shutil.copytree(src / "include", out / "include", dirs_exist_ok=True)
inc = out / "include"
# Use the switch interpreter so excluded opcodes can fail closed.
config = (inc / "pg_config.h").read_text().replace("#define HAVE_COMPUTED_GOTO 1", "")
(inc / "pg_config.h").write_text('#ifdef ESP_PLATFORM\n#include "rv32.h"\n#else\n' + config + '\n#endif\n')
(inc / "pg_config_os.h").write_text('#ifndef ESP_PLATFORM\n' + (src / 'include/pg_config_os.h').read_text() + '\n#endif\n')
(inc / "pg_config_ext.h").write_text('#ifdef ESP_PLATFORM\n#define PG_INT64_TYPE long long int\n#else\n' + (src / 'include/pg_config_ext.h').read_text() + '\n#endif\n')

def omit(start, end, replacement=""):
    global code
    a = code.index(start)
    b = code.index(end, a + len(start))
    code = code[:a] + replacement + code[b:]

def edit(old, new):
    global code
    assert old in code, old
    code = code.replace(old, new, 1)

for name in (here / 'sources.txt').read_text().split():
    file = src / name
    code = file.read_text()
    if file.name == "execTuples.c":
        edit("TupleDescInitEntry(typeInfo,", "TupleDescInitBuiltinEntry(typeInfo,")
    if file.name in ("numeric.c", "int8.c"):
        # Only the builtin SUM(int4) and COUNT transitions.
        func = "int4_sum" if file.name == "numeric.c" else "int8inc"
        start = code.index("Datum\n" + func + "(PG_FUNCTION_ARGS)")
        end = code.index("\n}\n", start) + 3
        code = code[:code.index("#include")] + ('#include "postgres.h"\n#include "fmgr.h"\n#include "common/int.h"\n#include "utils/builtins.h"\n') + code[start:end]
    if file.name == "execExpr.c":
        # Keep PG's expression compiler. No subplans, system columns, JIT,
        # or catalog lookups. Only functions in our local fmgr can be called.
        omit("if (jit_compile_expr(state))", "ExecReadyInterpretedExpr(state);")
        omit("case T_Param:", "case T_FuncExpr:")
        omit("case T_DistinctExpr:", "case T_BoolExpr:")
        omit("case T_SubPlan:", "case T_CoalesceExpr:")
        omit("case T_MinMaxExpr:", "case T_NullTest:")
        omit("case T_CoerceToDomain:", "\n\t\tdefault:")
        omit("if (variable->varattno == InvalidAttrNumber)", "/* regular user column */", "{\n\t\t\t\t\t")
        omit("/* Check permission to call function */", "/*\n\t * Safety check on nargs.")
        omit("if (flinfo->fn_retset)", "/* Build code to evaluate arguments")
        omit("foreach(lc, info->multiexpr_subplans)", "\n}\n")
        edit('AclResult\taclresult;', '')
        edit("if (pgstat_track_functions <= flinfo->fn_stats)", "if (true)")
    if file.name == "execExprInterp.c":
        for first, after in [('INNER_SYSVAR','ASSIGN_INNER_VAR'),
                             ('FUNCEXPR_FUSAGE','BOOL_AND_STEP_FIRST'),
                             ('NULLTEST_ROWISNULL','BOOLTEST_IS_TRUE'),
                             ('PARAM_EXEC','LAST')]:
            omit('EEO_CASE(EEOP_' + first + ')', 'EEO_CASE(EEOP_' + after + ')')
        omit("EEO_CASE(EEOP_LAST)", "\n\t}\n\nout:", 'default: elog(ERROR, "unsupported expression opcode");')
    dest = out / file.name
    if not dest.exists() or dest.read_text() != code:
        dest.write_text(code)
for header in ["backend/parser/gram.h", "backend/parser/gramparse.h", "common/kwlist_d.h", "backend/utils/adt/levenshtein.c"]:
    shutil.copy(src / header, inc if header.endswith(".c") else out)
