/* PostgreSQL 16.13 backend subset, ESP-IDF RV32 little-endian ABI. */
#define ALIGNOF_DOUBLE 8
#define ALIGNOF_INT 4
#define ALIGNOF_LONG 4
#define ALIGNOF_SHORT 2
#define MAXIMUM_ALIGNOF 8
#define SIZEOF_BOOL 1
#define SIZEOF_LONG 4
#define SIZEOF_SIZE_T 4
#define SIZEOF_VOID_P 4
#define SIZEOF_OFF_T 4
#define BLCKSZ 4096
#define XLOG_BLCKSZ 8192
#define RELSEG_SIZE 262144
#define DEF_PGPORT 5432
#define DEF_PGPORT_STR "5432"
#define HAVE_LONG_LONG_INT_64 1
#define PG_INT64_TYPE long long int
#define INT64_MODIFIER "ll"
#define PG_PRINTF_ATTRIBUTE printf
#define PG_USE_STDBOOL 1
#define PG_VERSION "16.13"
#define PG_VERSION_NUM 160013
#define PG_MAJORVERSION "16"
#define HAVE_UNISTD_H 1
#define HAVE_STRINGS_H 1
#define HAVE_INTTYPES_H 1
#define HAVE_DECL_STRLCPY 1
#define HAVE_DECL_STRLCAT 1
#define HAVE_STRLCPY 1
#define HAVE_STRLCAT 1
#define HAVE_DECL_STRNLEN 1
#define HAVE_STRNLEN 1
#define HAVE_SOCKLEN_T 1
#define HAVE_TYPEOF 1
#define HAVE__STATIC_ASSERT 1
#define HAVE__BUILTIN_BSWAP16 1
#define HAVE__BUILTIN_BSWAP32 1
#define HAVE__BUILTIN_BSWAP64 1
#define HAVE__BUILTIN_CONSTANT_P 1
#define HAVE__BUILTIN_CLZ 1
#define HAVE__BUILTIN_CTZ 1
#define HAVE__BUILTIN_POPCOUNT 1
#define HAVE__BUILTIN_TYPES_COMPATIBLE_P 1
#define HAVE__BUILTIN_UNREACHABLE 1
#define HAVE__BUILTIN_OP_OVERFLOW 1
#define pg_restrict __restrict
#define HAVE_INET_ATON 1
#define MEMSET_LOOP_LIMIT 1024
#define PACKAGE_BUGREPORT "pgsql-bugs@lists.postgresql.org"
#define PACKAGE_NAME "PostgreSQL"
#define PACKAGE_URL "https://www.postgresql.org/"
#ifdef P4_SERVER
#define PG_VERSION_STR "PostgreSQL 16.13 (ESP32-P4 RV32 standalone)"
#else
#define PG_VERSION_STR "PostgreSQL 16.13 (RV32 subset)"
#endif
#define sigjmp_buf jmp_buf
#define sigsetjmp(env,mask) setjmp(env)
#define siglongjmp longjmp
#include <sys/socket.h>
#undef closesocket
#undef likely
#undef unlikely
