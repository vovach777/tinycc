#include <alloca.h>
_Static_assert(sizeof(size_t) == 8, "size_t");
void *api_alloca(size_t n) {
    return alloca(n) ? (void *)0 : (void *)1;
}
