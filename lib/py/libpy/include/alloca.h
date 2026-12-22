#ifndef _LIBPY_ALLOCA_H
#define _LIBPY_ALLOCA_H
#include "_types.h"
void *alloca(size_t n);     /* on the stack while there is room, else in the heap; both until
                               the function returns */
#endif
