#include "postgres.h"
#include "bootstrap/bootstrap.h"
#include "miscadmin.h"
#include "storage/spin.h"
#include "tcop/tcopprot.h"
#include "utils/memutils.h"

const char *progname = "postgres";
static char *bootstrap[] = {"/pg/bin/postgres", "--boot", "-D", "/data", "-X",
                            "1048576",          "-F",     NULL};
static char *single[] = {"/pg/bin/postgres", "--single", "-D", "/data", "-F", "template1", NULL};

static void init(void)
{
    MyProcPid = 42;
    set_stack_base();
    strlcpy(my_exec_path, "/pg/bin/postgres", MAXPGPATH);
    strlcpy(pkglib_path, "/pg/lib", MAXPGPATH);
    SpinLockInit(&dummy_spinlock);
    MemoryContextInit();
}

void full_boot(void)
{
    init();
    BootstrapModeMain(lengthof(bootstrap) - 1, bootstrap, false);
}

void full_start(void)
{
    init();
    PostgresSingleUserMain(lengthof(single) - 1, single, "postgres");
}

void full_setup(void)
{
    char *args[] = {"/pg/bin/postgres",
                    "--single",
                    "-D",
                    "/data",
                    "-F",
                    "-O",
                    "-j",
                    "-c",
                    "search_path=pg_catalog",
                    "-c",
                    "exit_on_error=true",
                    "template1",
                    NULL};
    init();
    PostgresSingleUserMain(lengthof(args) - 1, args, "postgres");
}
void full_serve(void)
{
    extern bool serving;
    serving = true;
    full_start();
}
