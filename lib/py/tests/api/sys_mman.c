#include <sys/mman.h>
_Static_assert(PROT_READ == 1 && PROT_WRITE == 2 && MAP_SHARED == 1 && MAP_PRIVATE == 2, "PROT_*, MAP_*");
void api_sys_mman(void) {
    void *(*p_mmap)(void *, size_t, int, int, int, off_t) = mmap;
    int (*p_munmap)(void *, size_t) = munmap;
    (void)p_mmap;
    (void)p_munmap;
}
