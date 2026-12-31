#pragma once
#include <sys/stat.h>
#include <sys/resource.h>
#include <netdb.h>
#include <sys/socket.h>
#include <fcntl.h>
#include <unistd.h>
#define lstat stat
#define NI_NUMERICHOST 1
#define NI_NAMEREQD 2
#define gai_strerror(x) "resolver disabled"
#define DLSUFFIX ".so"
#define PG_KRB_SRVNAM "postgres"
#define CONFIGURE_ARGS "ESP32-P4 single user"
#define HAVE_GETOPT 1
#define HAVE_DECL_FDATASYNC 0
#define HAVE_GETOPT_LONG 1
#define HAVE_GETOPT_H 1
#define HAVE_STRUCT_OPTION 1
#define HAVE_DECL_POSIX_FADVISE 0
#define HAVE_FSEEKO 1

// All PG state belongs to a single worker. The HTTP task only sees the
// queue buffers, never these locks. This is invalid for multiple backends.
// Track ownership and retain compiler barriers without a semaphore per lock.
#define HAVE_SPINLOCKS 1
#define HAS_TEST_AND_SET 1
typedef int slock_t;
static inline int p4_try_lock(volatile slock_t *word)
{
    if (*word) {
        return 1;
    }
    *word = 1;
    __asm__ __volatile__("" ::: "memory");
    return 0;
}
#define TAS(lock) p4_try_lock(lock)
#define S_UNLOCK(lock)                                                                             \
    do {                                                                                           \
        __asm__ __volatile__("" ::: "memory");                                                     \
        *(lock) = 0;                                                                               \
    } while (0)

// PG's private buffer and lock headers have just one owner, including during
// interrupt polling. No shared FreeRTOS or HTTP data uses these operations.
// Supply the two primitive 32-bit operations, leaving PG's 64-bit fallback.
#include <stdint.h>
#define PG_HAVE_ATOMIC_U32_SUPPORT
typedef struct {
    volatile unsigned int value;
} pg_atomic_uint32;
#define PG_HAVE_ATOMIC_COMPARE_EXCHANGE_U32
static inline _Bool pg_atomic_compare_exchange_u32_impl(volatile pg_atomic_uint32 *ptr,
                                                        unsigned int *expected,
                                                        unsigned int desired)
{
    __asm__ __volatile__("" ::: "memory");
    unsigned int old = ptr->value;
    _Bool matched = old == *expected;
    if (matched) {
        ptr->value = desired;
    } else {
        *expected = old;
    }
    __asm__ __volatile__("" ::: "memory");
    return matched;
}
#define PG_HAVE_ATOMIC_FETCH_ADD_U32
static inline unsigned int pg_atomic_fetch_add_u32_impl(volatile pg_atomic_uint32 *ptr, int add)
{
    __asm__ __volatile__("" ::: "memory");
    unsigned int old = ptr->value;
    ptr->value = old + (unsigned int)add;
    __asm__ __volatile__("" ::: "memory");
    return old;
}
