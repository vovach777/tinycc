/* no room on the stack (1 MB): frames, variable length arrays, alloca and va_start go to
   the heap and come back; the globals next to the stack keep their values */
#include <alloca.h>
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

int guard[1000];

static int deep(int n)                  /* 4 KB a frame: 12 MB */
{
    char b[4096];
    memset(b, n, sizeof b);
    return (n ? deep(n - 1) : 0) + b[4095] + b[0];
}

static int big(int n)                   /* one frame larger than the stack */
{
    int a[600000], *p = a, i;
    for (i = 0; i < 600000; i += 1000)
        p[i] = i + n;
    return p[599000];
}

static int leaf(int *p) { int x[8]; x[p[0] & 7] = 3; return x[p[0] & 7] + p[1]; }

static long arrays(int n)               /* large and small arrays, left in every way */
{
    long s = 0;
    int i;
    for (i = 0; i < 40; i++) {
        int small[i + 2];
        small[0] = i, small[1] = 1;
        {
            int large[n];
            large[0] = i, large[n - 1] = 7;
            if (i % 4 == 1)
                continue;
            if (i % 4 == 2)
                goto out;
            {
                int inner[n + i], tail[3];
                inner[0] = 5, inner[1] = 6, tail[0] = 1, tail[1] = 2;
                s += leaf(inner) + leaf(tail) + large[n - 1];
            }
            s += leaf(large) * 0 + large[0];
        }
    out:
        s += leaf(small) + small[0];
    }
    return s;
}

static int inside(int n)                /* a goto that stays in the scope keeps the array */
{
    int a[n], k = 0;
    a[n - 1] = 0;
again:
    a[n - 1] += ++k;
    if (k < 5)
        goto again;
    {
        int b[n];
        b[n - 1] = 1;
        if (k++ < 8)
            goto again;
        return a[n - 1] + b[n - 1];
    }
}

static int allocas(int n, int size)     /* they live until the return, scopes or not */
{
    char *p[20];
    int i, s = 0;
    for (i = 0; i < n; i++) {
        int v[i + 1];
        v[i] = i;
        p[i] = alloca(size + v[i]);
        memset(p[i], i + 1, size);
    }
    for (i = 0; i < n; i++)
        s += p[i][0] + p[i][size - 1];
    return s;
}

static int plain(int n, int size)       /* no array in the function */
{
    char *last = 0, *p;
    int i, s = 0;
    for (i = 0; i < n; i++, last = p) {
        p = alloca(size);
        memset(p, i, size);
        if (last)
            s += last[0] + last[size - 1];
    }
    return s;
}

static int va(int n, ...)
{
    va_list ap;
    int s = 0, big[200000];
    big[199999] = 1;
    va_start(ap, n);
    while (n--)
        s += va_arg(ap, int);
    va_end(ap);
    return s + big[199999];
}

static jmp_buf jb;
static void hop(int n, int v) { int a[n]; a[n - 1] = v; if (v & 1) hop(n, v + 1); longjmp(jb, a[n - 1]); }

static int jumps(int n)
{
    int keep[n];
    volatile int t = 0;
    keep[0] = 40, keep[n - 1] = 2;
    if (setjmp(jb) < 8) {
        int more[n];
        more[n - 1] = ++t;
        hop(n, more[n - 1] * 2 - 1);
    }
    return keep[0] + keep[n - 1] + t;
}

int main(void)
{
    int i, bad = 0;
    for (i = 0; i < 1000; i++)
        guard[i] = i;
    printf("%d ", deep(3000));
    printf("%d ", big(3) + big(4));
    printf("%ld ", arrays(3));
    printf("%ld ", arrays(300000));
    printf("%d %d ", inside(4), inside(400000));
    printf("%d %d ", allocas(20, 100), allocas(20, 200000));
    printf("%d ", plain(50, 100) + plain(50, 100000));
    printf("%d ", va(5, 1, 2, 3, 4, 5));
    printf("%d %d ", jumps(5), jumps(300000));
    for (i = 0; i < 1000; i++)
        bad += guard[i] != i;
    printf("%d\n", bad);
    return 0;
}
