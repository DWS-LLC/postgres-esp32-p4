#define RTLD_NOW 0
#define RTLD_GLOBAL 0
static inline void *dlopen(const char *s, int flags) { return NULL; }
static inline void *dlsym(void *handle, const char *s) { return NULL; }
static inline int dlclose(void *handle) { return -1; }
static inline char *dlerror(void) { return "loadable modules unavailable"; }
