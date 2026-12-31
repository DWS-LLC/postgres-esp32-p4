// Private shared memory for exactly one PostgreSQL backend. Never start workers.
#include "postgres.h"
#include "miscadmin.h"
#include "storage/latch.h"
#include "storage/pg_sema.h"
#include "storage/pg_shmem.h"
#include "storage/shmem.h"
#include "utils/guc.h"
#include "utils/guc_hooks.h"

unsigned long UsedShmemSegID;
void *UsedShmemSegAddr;
int min_dynamic_shared_memory;
int dynamic_shared_memory_type = DSM_IMPL_SYSV;
const struct config_enum_entry dynamic_shared_memory_options[] = {{"sysv", DSM_IMPL_SYSV, false},
                                                                  {NULL, 0, false}};

void GetHugePageSize(Size *size, int *flags)
{
    *size = 0;
    if (flags) {
        *flags = 0;
    }
}
bool check_huge_page_size(int *v, void **extra, GucSource src)
{
    return !*v;
}
bool PGSharedMemoryIsInUse(unsigned long id, unsigned long id2)
{
    return false;
}
void PGSharedMemoryDetach(void) {}
PGShmemHeader *PGSharedMemoryCreate(Size size, PGShmemHeader **shim)
{
    unsigned char *raw = calloc(1, size + PG_CACHE_LINE_SIZE);
    if (!raw) {
        elog(FATAL, "no room for shared memory");
    }
    PGShmemHeader *h = (PGShmemHeader *)TYPEALIGN(PG_CACHE_LINE_SIZE, raw);
    h->magic = PGShmemMagic;
    h->creatorPID = MyProcPid;
    h->totalsize = size;
    h->freeoffset = MAXALIGN(sizeof(*h));
    UsedShmemSegAddr = *shim = h;
    return h;
}

typedef struct {
    dsm_handle id;
    void *ptr;
    Size size;
} Block;
static Block blocks[32];
bool dsm_impl_op(dsm_op op, dsm_handle id, Size request, void **priv, void **addr, Size *size,
                 int level)
{
    Block *b = NULL;
    for (int i = 0; i < lengthof(blocks); i++) {
        if (blocks[i].id == id) {
            b = &blocks[i];
            break;
        }
    }
    if (op == DSM_OP_CREATE) {
        if (b) {
            return false;
        }
        for (int i = 0; i < lengthof(blocks); i++) {
            if (!blocks[i].id) {
                b = &blocks[i];
                break;
            }
        }
        if (!b || !(b->ptr = calloc(1, request))) {
            elog(ERROR, "DSM full");
        }
        b->id = id;
        b->size = request;
    }
    if (!b) {
        return false;
    }
    if (op == DSM_OP_DESTROY) {
        free(b->ptr);
        *b = (Block){0};
    }
    *addr = op == DSM_OP_DETACH ? NULL : b->ptr;
    *size = *addr ? b->size : 0;
    return true;
}
void dsm_impl_pin_segment(dsm_handle id, void *priv, void **pm)
{
    *pm = NULL;
}
void dsm_impl_unpin_segment(dsm_handle id, void **priv) {}

struct PGSemaphoreData {
    int count;
};
static PGSemaphore sems;
static int left;
Size PGSemaphoreShmemSize(int n)
{
    return n * sizeof(*sems);
}
void PGReserveSemaphores(int n)
{
    sems = calloc(n, sizeof(*sems));
    if (!sems) {
        elog(FATAL, "no semaphores");
    }
    left = n;
}
PGSemaphore PGSemaphoreCreate(void)
{
    if (!left) {
        elog(FATAL, "semaphore budget");
    }
    sems[--left].count = 1;
    return &sems[left];
}
void PGSemaphoreReset(PGSemaphore s)
{
    s->count = 0;
}
bool PGSemaphoreTryLock(PGSemaphore s)
{
    if (!s->count) {
        return false;
    }
    --s->count;
    return true;
}
void PGSemaphoreUnlock(PGSemaphore s)
{
    ++s->count;
}
void PGSemaphoreLock(PGSemaphore s)
{
    if (!PGSemaphoreTryLock(s)) {
        elog(ERROR, "cannot block on another backend");
    }
}

void InitializeLatchSupport(void) {}
void InitializeLatchWaitSet(void) {}
void InitLatch(Latch *l)
{
    *l = (Latch){.owner_pid = MyProcPid};
}
void InitSharedLatch(Latch *l)
{
    *l = (Latch){.is_shared = true};
}
void OwnLatch(Latch *l)
{
    l->owner_pid = MyProcPid;
}
void DisownLatch(Latch *l)
{
    l->owner_pid = 0;
}
void SetLatch(Latch *l)
{
    l->is_set = true;
}
void ResetLatch(Latch *l)
{
    l->is_set = false;
}
int WaitLatch(Latch *l, int events, long timeout, uint32 info)
{
    if (l && l->is_set) {
        return WL_LATCH_SET;
    }
    if ((events & WL_TIMEOUT) && timeout >= 0 && timeout <= 1000) {
        pg_usleep(timeout * 1000);
        return WL_TIMEOUT;
    }
    elog(ERROR, "unsupported standalone wait");
}
int WaitLatchOrSocket(Latch *l, int e, pgsocket s, long t, uint32 i)
{
    return WaitLatch(l, e, t, i);
}
WaitEventSet *CreateWaitEventSet(MemoryContext c, int n)
{
    elog(ERROR, "no network backends");
}
void FreeWaitEventSet(WaitEventSet *s) {}
void FreeWaitEventSetAfterFork(WaitEventSet *s) {}
int AddWaitEventToSet(WaitEventSet *s, uint32 e, pgsocket fd, Latch *l, void *d)
{
    elog(ERROR, "no event sets");
}
void ModifyWaitEvent(WaitEventSet *s, int pos, uint32 e, Latch *l)
{
    elog(ERROR, "no event sets");
}
int WaitEventSetWait(WaitEventSet *s, long t, WaitEvent *ev, int n, uint32 i)
{
    elog(ERROR, "no event sets");
}
int GetNumRegisteredWaitEvents(WaitEventSet *s)
{
    return 0;
}
pqsigfunc pqsignal(int sig, pqsigfunc handler)
{
    return SIG_DFL;
}
bool WaitEventSetCanReportClosed(void)
{
    return false;
}
