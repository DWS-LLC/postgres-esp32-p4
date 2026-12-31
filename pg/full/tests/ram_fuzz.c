/* Seeded differential test. Only the oracle file goes through host libc. */
#include <assert.h>
#define P4_RAM_TEST
#include "../os/ram.c"

void pg_console(const void *p, unsigned n)
{
    abort();
}
void pg_random(void *p, unsigned n)
{
    abort();
}

static uint32_t state;
static unsigned random_word(void)
{
    state ^= state << 13;
    state ^= state >> 17;
    state ^= state << 5;
    return state;
}

static unsigned offset(unsigned limit)
{
    unsigned n = random_word() % limit;
    // Exercise both ends of pages and zero-length operations frequently.
    switch (random_word() % 5) {
    case 0:
        return 0;
    case 1:
        return n / BLOCK * BLOCK;
    case 2:
        return n / BLOCK * BLOCK + BLOCK - 1;
    default:
        return n;
    }
}

static void compare(int r, int f, int full)
{
    struct stat a, b;
    assert(!ram_fstat(r, &a) && !fstat(f, &b));
    assert(a.st_size == b.st_size);
    assert(ram_lseek(r, 0, SEEK_CUR) == lseek(f, 0, SEEK_CUR));
    if (full) {
        unsigned char x[BLOCK], y[BLOCK];
        for (int pos = 0; pos < a.st_size; pos += BLOCK) {
            int n = pread(f, x, BLOCK, pos);
            assert(n > 0 && ram_pread(r, y, BLOCK, pos) == n);
            assert(!memcmp(x, y, n));
        }
    }
}

static void fuzz(unsigned seed, unsigned steps)
{
    printf("ram_fuzz seed=%u steps=%u\n", seed, steps);
    fflush(stdout);
    state = seed;
    char path[] = "/tmp/p4-ram-XXXXXX";
    int f[2], r[2];
    f[0] = mkstemp(path);
    assert(f[0] >= 0);
    f[1] = open(path, O_RDWR);
    assert(f[1] >= 0 && !unlink(path));
    r[0] = ram_open("test", O_CREAT | O_EXCL | O_RDWR);
    r[1] = ram_open("./test", O_RDWR);
    assert(r[0] >= 3 && r[1] >= 3);
    assert(!ram_rename("test", "renamed") && !ram_unlink("renamed"));
    unsigned char x[BLOCK * 3], y[sizeof(x)];
    for (unsigned step = 0; step < steps; step++) {
        int i = random_word() & 1;
        int pos = offset(24 * BLOCK), len = offset(sizeof(x));
        int op = random_word() % 8;
        if (op <= 1) {
            int n = op ? pread(f[i], x, len, pos) : read(f[i], x, len);
            int m = op ? ram_pread(r[i], y, len, pos) : ram_read(r[i], y, len);
            assert(n >= 0 && m == n && !memcmp(x, y, n));
        } else if (op <= 3) {
            for (int j = 0; j < len; j++) {
                x[j] = random_word();
            }
            int n = op == 2 ? pwrite(f[i], x, len, pos) : write(f[i], x, len);
            int m = op == 2 ? ram_pwrite(r[i], x, len, pos) : ram_write(r[i], x, len);
            assert(n == len && n == m);
        } else if (op == 4) {
            assert(!ftruncate(f[i], pos) && !ram_ftruncate(r[i], pos));
        } else {
            int whence = op == 5 ? SEEK_SET : op == 6 ? SEEK_CUR : SEEK_END;
            int delta = whence == SEEK_SET ? pos : len - BLOCK;
            assert(lseek(f[i], delta, whence) == ram_lseek(r[i], delta, whence));
        }
        compare(r[i], f[i], step % 113 == 0);
        compare(r[1 - i], f[1 - i], 0);
    }
    for (int i = 0; i < 2; i++) {
        compare(r[i], f[i], 1);
        assert(!close(f[i]) && !ram_close(r[i]));
    }
    assert(!ram_used());
}

static void limits(void)
{
    int heap = ram_open("heap", O_RDWR | O_CREAT);
    int wal = ram_open("pg_wal/xlogtemp.1", O_RDWR | O_CREAT);
    int size = (BLOCKS - WAL_RESERVE) * BLOCK;
    assert(!ram_pwrite(heap, "", 0, size));
    assert(!ram_used());
    assert(ram_lseek(heap, 1, -1) < 0 && errno == EINVAL);
    assert(ram_ftruncate(heap, -1) < 0 && errno == EINVAL);
    assert(ram_pwrite(heap, "x", 1, INT32_MAX) < 0 && errno == EINVAL);
    assert(!ram_ftruncate(heap, size));
    assert(ram_pwrite(heap, "x", 1, size) < 0 && errno == ENOSPC);
    assert(!ram_ftruncate(wal, WAL_RESERVE * BLOCK));
    assert(ram_used() == BLOCKS && ram_last_wal_segment());
    assert(ram_pwrite(heap, "x", 1, size - 1) == 1);
    assert(ram_ftruncate(wal, (WAL_RESERVE + 1) * BLOCK) < 0 && errno == ENOSPC);
    assert(!ram_rename("heap", "pg_wal/xlogtemp.1"));
    assert(!ram_close(wal) && ram_used() == BLOCKS - WAL_RESERVE);
    assert(!ram_close(heap) && !ram_unlink("pg_wal/xlogtemp.1"));
    assert(!ram_used());
}

int main(int argc, char **argv)
{
    void *memory = calloc(1, ram_bytes());
    assert(memory);
    ram_init(memory, NULL, 0);
    limits();
    if (argc > 1) {
        fuzz(strtoul(argv[1], NULL, 0), argc > 2 ? strtoul(argv[2], NULL, 0) : 25000);
    } else {
        for (unsigned i = 1; i <= 4; i++) {
            fuzz(i * 0x9e3779b9u, 25000);
        }
    }
    free(memory);
    puts("PASS RAM disk vs host file, descriptor lifetime and WAL reserve");
    return 0;
}
