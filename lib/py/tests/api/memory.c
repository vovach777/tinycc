#include <memory.h>
_Static_assert(sizeof(size_t) == 8, "size_t");
void api_memory(void) {
    void *(*p_memcpy)(void *restrict, const void *restrict, size_t) = memcpy;
    (void)p_memcpy;
}
