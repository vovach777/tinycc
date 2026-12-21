#include <stdio.h>
#include <stdlib.h>
#define main ref_main_unused
#include "arith1.c"
#undef main

int main(void)
{
    unsigned s = 12345;
    for (int i = 0; i < 20000; i++) {
        s = s * 1103515245u + 12345u; int a = (int)s;
        s = s * 1103515245u + 12345u; int b = (int)s >> (i % 31);
        long long A = ((long long)a << (i % 33)) ^ b;
        printf("%d %d %d %lld %u %lld\n", a, b, f(a, b), A, (unsigned)b, g(A, (unsigned)b));
    }
    return 0;
}
