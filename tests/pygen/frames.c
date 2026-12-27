/* What a frame takes and where it lies.  Only what lives in memory is in the frame, the
   other locals are Python's.  A function that calls nobody may have the whole stack, the
   others FRAME_LIMIT bytes; more goes to the heap.  The lines `@ function place bytes`
   are checked by run.sh against the module (stack: at most so many bytes; a piece may cost
   up to 15 more for its alignment). */
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct P { long a, b; };
struct B { char c[3]; double d; int i; };

/* @ sparse stack 48   (24 longs and an array of 5 ints) */
static __attribute__((noinline)) long sparse(long n, int *out)
{
    long a = n, b = a * 2, c = b + 1, d = c * 3, e = d - a, f = e ^ b, g = f + c, h = g * 5,
         i = h + 1, j = i * 2, k = j - h, l = k + g, m = l * 3, o = m ^ n, p = o + a, q = p * 7,
         r = q - 1, s = r + b, t = s * 2, u = t ^ q, v = u + k, w = v * 3, x = w - n;
    int five[5], z;
    for (z = 0; z < 5; z++)
        five[(z * 2) % 5] = z + n;
    out[0] = five[n % 5];
    return a + b + c + d + e + f + g + h + i + j + k + l + m + o + p + q + r + s + t + u + v + w + x;
}
/* the pieces keep their alignment and do not touch
   @ mixed stack 160 */
static __attribute__((noinline)) long mixed(struct P by, char c, int n)
{
    char s1[3], *pc = &c;
    double d[2];
    char s2[1];
    struct B b, bb;
    short sh[3];
    long g1 = n, g2 = n * 2, g3 = g1 + g2, g4 = g3 * 2, g5 = g4 + 1;
    memset(s1, 1, sizeof s1); memset(s2, 2, sizeof s2); memset(sh, 3, sizeof sh);
    memset(&b, 4, sizeof b); memset(&bb, 5, sizeof bb);
    d[0] = 1.5; d[1] = 2.5; b.d = 6.25; bb.i = 9;
    by.b += *pc; *pc = 7;
    return s1[n] + s2[0] + sh[2] + b.c[n] + (long)(b.d * 4) + bb.i + bb.c[2] + by.a + by.b + c +
        (long)(d[n & 1] * 2) + g5 + ((size_t)d % 8) + ((size_t)&b % 8) + ((size_t)sh % 2);
}
/* @ leaf stack 12016 */
static __attribute__((noinline)) int leaf(int n)
{
    int a[3000], i, r = 0;
    for (i = 0; i < 3000; i += 100)
        a[i] = i + n;
    for (i = 0; i < 3000; i += 100)
        r += a[i];
    return r;
}
/* LibPy below, not the program: still a leaf
   @ leaf_lib stack 6016 */
static __attribute__((noinline)) int leaf_lib(int n) { char b[6000]; memset(b, n, sizeof b); return b[5999] + (int)strlen("ab"); }
/* @ too_large heap */
static __attribute__((noinline)) int too_large(int n) { int a[5000]; a[n] = n; a[4999] = 1; return a[n] + a[4999]; }
/* somebody below: @ middle stack 2048 */
static __attribute__((noinline)) int middle(int n) { int a[500]; a[n] = n; a[499] = leaf(n); return a[n] + a[499]; }
/* @ caller heap */
static __attribute__((noinline)) int caller(int n) { int a[600]; a[n] = n; a[599] = leaf(n); return a[n] + a[599]; }
/* @ pointer heap */
static int (*volatile fn)(int) = leaf;
static __attribute__((noinline)) int pointer(int n) { int a[600]; a[n] = n; a[599] = fn(n); return a[n] + a[599]; }
/* the library calls the program back: @ sorter heap */
static int cmp(const void *a, const void *b) { int k[4]; k[0] = *(int *)a; k[1] = *(int *)b; return k[0] - k[1]; }
static __attribute__((noinline)) int sorter(int n)
{
    int a[600], i;
    for (i = 0; i < 600; i++)
        a[i] = (i * 7919 + n) % 600;
    qsort(a, 600, sizeof *a, cmp);
    return a[0] + a[599] * 2 + a[300];
}
/* deep: the stack is full many times over */
static __attribute__((noinline)) int deep(int n) { int a[400]; a[n % 400] = n; a[399] = 1; return (n ? deep(n - 1) : leaf(3)) + a[n % 400] + a[399]; }
static jmp_buf jb;
static __attribute__((noinline)) int thrower(int n) { int a[450]; a[n] = n; if (n > 20) longjmp(jb, 1); a[449] = thrower(n + 1); return a[n] + a[449]; }
static __attribute__((noinline)) int catcher(void)
{
    volatile int k = 0;
    int a[100];
    a[5] = 40;
    if (setjmp(jb) == 0)
        k = thrower(0);
    else
        k += 2;
    return k + a[5] + leaf(1);
}
static __attribute__((noinline)) int vsum(int n, ...)
{
    int a[700], i, s = 0;
    va_list ap;
    va_start(ap, n);
    for (i = 0; i < n; i++)
        a[i * 100] = va_arg(ap, int);
    va_end(ap);
    for (i = 0; i < n; i++)
        s += a[i * 100];
    return s;
}

int main(void)
{
    int o, i;
    struct P p = {10, 20};
    long s = sparse(3, &o);
    printf("%ld %d %ld\n", s, o, mixed(p, 5, 1));
    printf("%d %d %d %d %d %d\n", leaf(2), leaf_lib(3), too_large(4), middle(5), caller(6), pointer(7));
    printf("%d %d\n", sorter(11), deep(200));
    for (i = 0; i < 30; i++)
        s += catcher();
    printf("%ld %d\n", s, vsum(5, 1, 2, 3, 4, 5));
    return 0;
}
