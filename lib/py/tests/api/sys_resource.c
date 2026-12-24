#include <sys/resource.h>
#include <stddef.h>
_Static_assert(sizeof(struct rusage) == 144 && offsetof(struct rusage, ru_maxrss) == 32, "struct rusage: posix.py getrusage");
_Static_assert(RUSAGE_SELF == 0 && RUSAGE_CHILDREN == -1, "RUSAGE_*");
void api_sys_resource(void) {
    int (*p_getrusage)(int, struct rusage *) = getrusage;
    (void)p_getrusage;
}
