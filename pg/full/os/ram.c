#include <sys/resource.h>
/* Single-task PGDATA. No host paths, VFS registrations, or flash writes.
 * Image contains only offsets so it can move between two RV32 processes. */
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <dirent.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <locale.h>

enum { BLOCK = 4096, BLOCKS = 4096, FILES = 1536, PATHLEN = 160, FDS = 96, DIRS = 16 };
// Two 1 MiB WAL segments. Leave space to log an abort when extending a
// relation fails. PostgreSQL also creates xlogtemp files in this directory.
enum { WAL_RESERVE = 2 * 1024 * 1024 / BLOCK };
typedef struct {
    char path[PATHLEN];
    unsigned size, mode, refs;
    uint16_t first;
} Node;
typedef struct {
    Node nodes[FILES];
    uint16_t next[BLOCKS + 1];
    unsigned used;
    unsigned char pages[BLOCKS][BLOCK];
} Disk;
typedef struct {
    Node *node;
    int pos, flags, err, eof;
    unsigned cached, index;
} Handle;
typedef struct {
    int cursor;
    char prefix[PATHLEN];
    struct dirent entry;
} Directory;
static Disk *disk;
static Handle handles[FDS];
static Directory dirs[DIRS];
static const char *input;
static int remaining;
extern void pg_console(const void *, unsigned);
extern void pg_random(void *, unsigned);
#define FAIL(e) (errno = (e), -1)

unsigned ram_bytes(void)
{
    return sizeof(Disk);
}
unsigned ram_used(void)
{
    return disk->used;
}
int ram_last_wal_segment(void)
{
    return disk->used >= BLOCKS - WAL_RESERVE / 2;
}
void ram_init(void *ptr, const char *buf, int n)
{
    disk = ptr;
    input = buf;
    remaining = n;
}
static int absolute(const char *name, char *p)
{
    while (name[0] == '.' && name[1] == '/') {
        name += 2;
    }
    if (!strcmp(name, ".")) {
        name = "/data";
    }
    if (strlen(name) + 7 >= PATHLEN) {
        return FAIL(ENAMETOOLONG);
    }
    strcpy(p, *name == '/' ? "" : "/data/");
    strcat(p, name);
    size_t end = strlen(p);
    while (end > 1 && p[end - 1] == '/') {
        p[--end] = 0;
    }
    return 0;
}
static Node *lookup(const char *name, int mode)
{
    char p[PATHLEN];
    if (absolute(name, p) < 0) {
        return NULL;
    }
    Node *free_node = NULL;
    for (Node *f = disk->nodes; f < disk->nodes + FILES; f++) {
        if (f->mode) {
            if (!strcmp(f->path, p)) {
                return f;
            }
        } else if (!free_node) {
            free_node = f;
        }
    }
    if (!mode || !free_node) {
        errno = mode ? ENOSPC : ENOENT;
        return NULL;
    }
    free_node->mode = mode;
    strcpy(free_node->path, p);
    return free_node;
}
static int resize(Node *n, unsigned size)
{
    if (size > BLOCKS * BLOCK) {
        return FAIL(EFBIG);
    }
    unsigned old = (n->size + BLOCK - 1) / BLOCK, count = (size + BLOCK - 1) / BLOCK;
    if (count > old) {
        static const char wal[] = "/data/pg_wal/";
        unsigned ceiling = BLOCKS;
        if (strncmp(n->path, wal, sizeof(wal) - 1) != 0) {
            ceiling -= WAL_RESERVE;
        }
        // Shrinks and writes to existing blocks must work even in reserve.
        if (disk->used + (count - old) > ceiling) {
            return FAIL(ENOSPC);
        }
    }
    if (count != old) {
        uint16_t *p = &n->first;
        for (unsigned i = 0; i < old && i < count; ++i) {
            p = &disk->next[*p];
        }
        if (old > count) {
            unsigned id = *p;
            *p = 0;
            for (unsigned i = count; i < old; i++) {
                unsigned next = disk->next[id];
                disk->next[id] = 0;
                id = next;
                disk->used--;
            }
            for (int i = 3; i < FDS; i++) {
                if (handles[i].node == n) {
                    handles[i].cached = 0;
                }
            }
        } else {
            /* A last page uses UINT16_MAX. Zero means available. */
            unsigned id = 1;
            for (unsigned i = old; i < count; i++) {
                while (id <= BLOCKS && disk->next[id]) {
                    id++;
                }
                if (id > BLOCKS) {
                    return FAIL(EIO);
                }
                *p = id;
                p = &disk->next[id];
                *p = UINT16_MAX;
                disk->used++;
                memset(disk->pages[id - 1], 0, BLOCK);
            }
        }
        if (count && count < old) {
            *p = UINT16_MAX;
        }
    }
    n->size = size;
    if (size % BLOCK) {
        unsigned id = n->first;
        while (disk->next[id] != UINT16_MAX) {
            id = disk->next[id];
        }
        if (count <= old) {
            memset(disk->pages[id - 1] + size % BLOCK, 0, BLOCK - size % BLOCK);
        }
    }
    return 0;
}
static void reclaim(Node *n)
{
    if (n->refs == 0 && !*n->path) {
        resize(n, 0);
        *n = (Node){0};
    }
}
int ram_open(const char *path, int flags, ...)
{
    int fd = 3;
    while (fd < FDS && handles[fd].node) {
        fd++;
    }
    if (fd == FDS) {
        return FAIL(EMFILE);
    }
    Node *n = lookup(path, 0);
    if (n && (flags & O_EXCL) && (flags & O_CREAT)) {
        return FAIL(EEXIST);
    }
    if (!n && (flags & O_CREAT)) {
        n = lookup(path, S_IFREG | 0600);
    }
    if (!n) {
        return -1;
    }
    if (flags & O_TRUNC) {
        resize(n, 0);
    }
    handles[fd] = (Handle){.node = n, .flags = flags};
    n->refs++;
    return fd;
}
int ram_close(int fd)
{
    if (fd < 3 || fd >= FDS || !handles[fd].node) {
        return FAIL(EBADF);
    }
    Node *n = handles[fd].node;
    handles[fd] = (Handle){0};
    n->refs--;
    reclaim(n);
    return 0;
}
static int transfer(int fd, void *buf, unsigned len, int off, int write_op)
{
    if (fd < 3 || fd >= FDS || !handles[fd].node) {
        return FAIL(EBADF);
    }
    Handle *h = &handles[fd];
    Node *n = h->node;
    if (off < 0 || len > INT32_MAX - (unsigned)off) {
        return FAIL(EINVAL);
    }
    if (!strcmp(n->path, "/dev/urandom") && !write_op) {
        pg_random(buf, len);
        return len;
    }
    if (write_op) {
        if ((h->flags & O_ACCMODE) == O_RDONLY) {
            return FAIL(EBADF);
        }
        if (!len) {
            return 0;
        }
        if (off + len > n->size && resize(n, off + len) < 0) {
            return -1;
        }
    } else {
        if ((h->flags & O_ACCMODE) == O_WRONLY) {
            return FAIL(EBADF);
        }
        if (off >= n->size) {
            return 0;
        }
        if (off + len > n->size) {
            len = n->size - off;
        }
    }
    unsigned done = 0;
    while (done < len) {
        unsigned index = off / BLOCK, skip = off % BLOCK, chunk = BLOCK - skip;
        if (chunk > len - done) {
            chunk = len - done;
        }
        if (!h->cached || index < h->index) {
            h->index = 0;
            h->cached = n->first;
        }
        while (h->index < index && h->cached <= BLOCKS) {
            h->cached = disk->next[h->cached];
            h->index++;
        }
        if (!h->cached || h->cached > BLOCKS) {
            return FAIL(EIO);
        }
        void *ptr = disk->pages[h->cached - 1] + skip;
        if (write_op) {
            memcpy(ptr, (char *)buf + done, chunk);
        } else {
            memcpy((char *)buf + done, ptr, chunk);
        }
        off += chunk;
        done += chunk;
    }
    return done;
}
int ram_pread(int fd, void *buf, unsigned len, int off)
{
    return transfer(fd, buf, len, off, 0);
}
int ram_pwrite(int fd, const void *buf, unsigned len, int off)
{
    return transfer(fd, (void *)buf, len, off, 1);
}
int ram_read(int fd, void *buf, unsigned len)
{
    if (!fd) {
        if (len > remaining) {
            len = remaining;
        }
        if (len) {
            memcpy(buf, input, len);
            input += len;
            remaining -= len;
        }
        return len;
    }
    if (fd < 0 || fd >= FDS) {
        return FAIL(EBADF);
    }
    int n = ram_pread(fd, buf, len, handles[fd].pos);
    if (n >= 0) {
        handles[fd].pos += n;
    }
    return n;
}
int ram_write(int fd, const void *buf, unsigned len)
{
    if (fd == 1 || fd == 2) {
        pg_console(buf, len);
        return len;
    }
    if (fd < 3 || fd >= FDS || !handles[fd].node) {
        return FAIL(EBADF);
    }
    Handle *h = &handles[fd];
    if (h->flags & O_APPEND) {
        h->pos = h->node->size;
    }
    int n = ram_pwrite(fd, buf, len, h->pos);
    if (n >= 0) {
        h->pos += n;
    }
    return n;
}
int ram_lseek(int fd, int off, int whence)
{
    if (fd < 3 || fd >= FDS || !handles[fd].node) {
        return FAIL(EBADF);
    }
    Handle *h = &handles[fd];
    long long pos = off;
    if (whence == SEEK_END) {
        pos += h->node->size;
    }
    if (whence == SEEK_CUR) {
        pos += h->pos;
    }
    if (whence != SEEK_SET && whence != SEEK_CUR && whence != SEEK_END) {
        return FAIL(EINVAL);
    }
    if (pos < 0 || pos > INT32_MAX) {
        return FAIL(EINVAL);
    }
    h->eof = 0;
    return h->pos = pos;
}
int ram_ftruncate(int fd, int size)
{
    if (fd < 3 || fd >= FDS || !handles[fd].node) {
        return FAIL(EBADF);
    }
    if (size < 0 || (handles[fd].flags & O_ACCMODE) == O_RDONLY) {
        return FAIL(EINVAL);
    }
    return resize(handles[fd].node, size);
}
int ram_truncate(const char *path, int size)
{
    Node *n = lookup(path, 0);
    return n ? (size < 0 ? FAIL(EINVAL) : resize(n, size)) : -1;
}
int ram_unlink(const char *path)
{
    Node *n = lookup(path, 0);
    if (!n) {
        return -1;
    }
    *n->path = 0;
    reclaim(n);
    return 0;
}
int ram_rename(const char *old, const char *name)
{
    char p[PATHLEN];
    Node *n = lookup(old, 0);
    if (!n || absolute(name, p) < 0) {
        return -1;
    }
    Node *dst = lookup(name, 0);
    if (n == dst) {
        return 0;
    }
    if (dst) {
        ram_unlink(name);
    }
    strcpy(n->path, p);
    return 0;
}
int ram_mkdir(const char *path, int mode)
{
    if (lookup(path, 0)) {
        return FAIL(EEXIST);
    }
    return lookup(path, S_IFDIR | 0700) ? 0 : -1;
}
int ram_access(const char *path, int mode)
{
    return lookup(path, 0) ? 0 : -1;
}
static int info(Node *n, struct stat *s)
{
    if (!n) {
        return -1;
    }
    memset(s, 0, sizeof(*s));
    s->st_size = n->size;
    s->st_ino = n - disk->nodes + 1;
    s->st_uid = 100;
    s->st_mode = n->mode;
    s->st_nlink = 1;
    s->st_mtime = 1700000000;
    return 0;
}
int ram_stat(const char *p, struct stat *s)
{
    return info(lookup(p, 0), s);
}
int ram_fstat(int fd, struct stat *s)
{
    return fd >= 3 && fd < FDS && handles[fd].node ? info(handles[fd].node, s) : FAIL(EBADF);
}
Directory *ram_opendir(const char *path)
{
    Node *n = lookup(path, 0);
    if (!n) {
        return NULL;
    }
    if (!S_ISDIR(n->mode)) {
        errno = ENOTDIR;
        return NULL;
    }
    for (int i = 0; i < DIRS; i++) {
        if (!dirs[i].prefix[0]) {
            Directory *d = &dirs[i];
            d->cursor = 0;
            strlcpy(d->prefix, n->path, sizeof(d->prefix));
            if (strcmp(n->path, "/")) {
                strlcat(d->prefix, "/", sizeof(d->prefix));
            }
            return d;
        }
    }
    errno = EMFILE;
    return NULL;
}
struct dirent *ram_readdir(Directory *d)
{
    int len = strlen(d->prefix);
    while (d->cursor < FILES) {
        Node *n = disk->nodes + d->cursor++;
        if (strncmp(n->path, d->prefix, len)) {
            continue;
        }
        char *base = n->path + len;
        if (!*base || strchr(base, '/')) {
            continue;
        }
        strlcpy(d->entry.d_name, base, sizeof(d->entry.d_name));
        d->entry.d_ino = d->cursor;
        d->entry.d_type = S_ISDIR(n->mode) ? DT_DIR : DT_REG;
        return &d->entry;
    }
    errno = 0;
    return NULL;
}
int ram_closedir(Directory *d)
{
    d->prefix[0] = 0;
    return 0;
}
int ram_seed(const char *path, void *data, int len)
{
    if (len < 0) {
        return ram_mkdir(path, 0700);
    }
    int fd = ram_open(path, O_CREAT | O_WRONLY | O_TRUNC);
    if (fd < 0 || ram_write(fd, data, len) != len) {
        return -1;
    }
    return ram_close(fd);
}

int ram_fileno(FILE *f)
{
    if (f == stdin) {
        return 0;
    }
    if (f == stdout) {
        return 1;
    }
    if (f == stderr) {
        return 2;
    }
    return (Handle *)f - handles;
}
FILE *ram_fopen(const char *p, const char *mode)
{
    int flags =
        (*mode == 'r' ? 0 : O_CREAT) | (*mode == 'w' ? O_TRUNC : 0) | (*mode == 'a' ? O_APPEND : 0);
    flags |= strchr(mode, '+') ? O_RDWR : *mode == 'r' ? O_RDONLY : O_WRONLY;
    int fd = ram_open(p, flags);
    return fd < 0 ? NULL : (FILE *)(handles + fd);
}
int ram_fclose(FILE *f)
{
    return ram_close(ram_fileno(f));
}
int ram_feof(FILE *f)
{
    return f == stdin ? !remaining : handles[ram_fileno(f)].eof;
}
int ram_ferror(FILE *f)
{
    return handles[ram_fileno(f)].err;
}
void ram_clearerr(FILE *f)
{
    Handle *h = handles + ram_fileno(f);
    h->eof = h->err = 0;
}
size_t ram_fread(void *buf, size_t size, size_t count, FILE *f)
{
    if (!size || count > UINT32_MAX / size) {
        return 0;
    }
    int fd = ram_fileno(f), n = ram_read(fd, buf, size * count);
    if (n < 0) {
        handles[fd].err = 1;
        return 0;
    }
    if (n < size * count) {
        handles[fd].eof = 1;
    }
    return n / size;
}
size_t ram_fwrite(const void *buf, size_t size, size_t count, FILE *f)
{
    if (!size || count > UINT32_MAX / size) {
        return 0;
    }
    int fd = ram_fileno(f), n = ram_write(fd, buf, size * count);
    if (n < 0) {
        handles[fd].err = 1;
        return 0;
    }
    return n / size;
}
int ram_getc(FILE *f)
{
    unsigned char c;
    return ram_fread(&c, 1, 1, f) ? c : EOF;
}
int ram_fputc(int c, FILE *f)
{
    unsigned char ch = c;
    return ram_fwrite(&ch, 1, 1, f) ? ch : EOF;
}
char *ram_fgets(char *p, int len, FILE *f)
{
    int i = 0;
    while (i + 1 < len) {
        int ch = ram_getc(f);
        if (ch == EOF) {
            break;
        }
        p[i++] = ch;
        if (ch == '\n') {
            break;
        }
    }
    p[i] = 0;
    return i ? p : NULL;
}
int ram_fscanf(FILE *f, const char *fmt, ...)
{
    char line[256];
    if (!ram_fgets(line, sizeof(line), f)) {
        return EOF;
    }
    va_list ap;
    va_start(ap, fmt);
    int n = vsscanf(line, fmt, ap);
    va_end(ap);
    return n;
}
int ram_fseek(FILE *f, long off, int whence)
{
    return ram_lseek(ram_fileno(f), off, whence) < 0 ? -1 : 0;
}
long ram_ftell(FILE *f)
{
    return ram_lseek(ram_fileno(f), 0, SEEK_CUR);
}
int ram_puts(const char *p)
{
    pg_console(p, strlen(p));
    pg_console("\n", 1);
    return 0;
}
int ram_chdir(const char *p)
{
    return strcmp(p, "/data") ? FAIL(EACCES) : 0;
}
char *ram_getcwd(char *p, size_t len)
{
    return len >= 6 ? strcpy(p, "/data") : NULL;
}
char *ram_realpath(const char *p, char *dst)
{
    if (!lookup(p, 0)) {
        return NULL;
    }
    return absolute(p, dst) < 0 ? NULL : dst;
}
int ram_no(void)
{
    return FAIL(ENOSYS);
}
int ram_ok(void)
{
    return 0;
}
int ram_uid(void)
{
    return 100;
}
int ram_pid(void)
{
    return 42;
}
void *ram_null(void)
{
    errno = ENOSYS;
    return NULL;
}
char *ram_setlocale(int category, const char *locale)
{
    return "C";
}
char *ram_environ[] = {NULL};
void ram_bzero(void *p, size_t n)
{
    volatile unsigned char *q = p;
    while (n--) {
        *q++ = 0;
    }
}
int ram_readlink(void)
{
    return FAIL(EINVAL);
}
int ram_kill(int pid, int signo)
{
    return FAIL(ESRCH);
}
int ram_rusage(int who, struct rusage *r)
{
    memset(r, 0, sizeof(*r));
    return 0;
}

#ifndef P4_RAM_TEST
#include "aliases.h"
#endif
