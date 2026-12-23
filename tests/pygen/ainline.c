/* always_inline goes through the IR to pyinline: no key, no estimate.  run.sh checks that
   in_* are gone from the module and out_* are still there */
#include <stdio.h>
#define AI __attribute__((always_inline)) inline

static AI int in_a(int x) { return x * 3 + 1; }
static inline __attribute__((__always_inline__)) int in_b(int x) { return in_a(x) ^ 5; }
static AI int in_c(int x);                      /* only the prototype is marked */
static int in_c(int x) { if (x > 3) return in_b(x); return -x; }
static int in_d(int x);                         /* only the definition */
static AI int in_d(int x) { return in_c(x) + in_c(x + 9); }
static AI int in_big(int k, int a, int b)       /* more than the estimate would take */
{
    switch (k) {
    case 0: a += b; break;
    case 1: a = a * 7 ^ b >> 2; b = b * 5 ^ a >> 1; a = a * 3 ^ b >> 3; b = b * 9 ^ a >> 4; break;
    case 2: a = a * 5 ^ b >> 1; b = b * 3 ^ a >> 2; a = a * 9 ^ b >> 4; b = b * 7 ^ a >> 3; break;
    default: a = a * 11 ^ b >> 3; b = b * 13 ^ a >> 1; a = a * 5 ^ b >> 2; b = b * 3 ^ a >> 1;
    }
    a &= 0xffff; b &= 0xffff;
    a = a * 7 ^ b >> 2; b = b * 5 ^ a >> 1; a = a * 3 ^ b >> 3; b = b * 9 ^ a >> 4;
    return a - b;
}
static inline int out_plain(int x) { return x + 1; }
static AI int out_ptr(int x) { return x * 2; }  /* inlined, but its address is taken too */
static AI int out_fact(int n) { return n < 2 ? 1 : n * out_fact(n - 1); }       /* cannot be */
static AI int out_find(const char *s, int c)    /* cannot be: return inside a loop */
{
    int i;
    for (i = 0; s[i]; i++)
        if (s[i] == c)
            return i;
    return -1;
}

int main(void)
{
    int i, s = 0;
    int (*fp)(int) = out_ptr;
    for (i = 0; i < 9; i++)
        s += in_d(i) + out_plain(i) + in_big(i & 3, i, s & 255);
    printf("%d %d %d\n", s, in_big(1, 2, 3), in_big(2, s & 15, 1));
    printf("%d %d %d %d\n", fp(4) + out_ptr(5), out_fact(6), out_find("inline", 'l'), out_find("a", 'b'));
    return 0;
}
