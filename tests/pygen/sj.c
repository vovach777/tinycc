/* stage 6: setjmp / longjmp (ISO C 7.13) against gcc — every allowed context of
   setjmp (statement, if/switch/while/for alone, under `!`, compared with a constant),
   longjmp up through frames with their own frame memory, through a function with its
   own setjmp, through the C library (qsort's comparator), from recursion into the right
   activation, longjmp(env, 0) giving 1, locals and frame objects after the jump. */
#include <stdio.h>
#include <stdlib.h>
#include <setjmp.h>

static jmp_buf top, inner;
static int depth;

static void deep(int n, int v)
{
    char pad[32];
    pad[0] = (char)n;
    depth++;
    if (n == 0)
        longjmp(top, v);
    deep(n - 1, v + pad[0] * 0);
}

static int with_inner(int v)
{
    volatile int x = 10;
    if (setjmp(inner) == 0) {
        x = 20;
        deep(3, v);             /* jumps past this activation to top */
    }
    return x;
}

/* recursion: each level has its own activation; a longjmp from below returns to the
   level that owns the jmp_buf, not to the newest */
static int rec(int n, jmp_buf *outer)
{
    jmp_buf mine;
    volatile int got = -1;
    if (n == 0)
        longjmp(*outer, 40);
    if (setjmp(mine) == 0) {
        got = rec(n - 1, n == 2 ? &mine : outer);
        return got + 1;
    }
    return 1000 + n;            /* only level 2 catches */
}

static jmp_buf cmpj;
static int ncmp;
static int cmp(const void *a, const void *b)
{
    if (++ncmp == 5)
        longjmp(cmpj, 9);       /* out of qsort, through LibPy */
    return *(const int *)a - *(const int *)b;
}

static double fsum;
static int floats(void)
{
    double d = 1.5;
    volatile double vd = 2.25;
    for (;;) {
        if (setjmp(inner) >= 3)
            break;
        d += 1;
        vd += 1;
        fsum = d + vd;
        longjmp(inner, (int)vd);
    }
    /* d changed between setjmp and longjmp without volatile: indeterminate here */
    printf("floats %g %g\n", (double)vd, fsum);
    return (int)vd;
}

int main(void)
{
    volatile int count = 0, vi;
    int r, i, arr[8] = {5, 3, 8, 1, 9, 2, 7, 4};
    char big[100];
    big[0] = 1;
    switch (setjmp(top)) {
    case 0:
        count++;
        printf("first %d\n", count);
        deep(5, 7);
        printf("not reached\n");
        break;
    case 7:
        count++;
        printf("back 7, count %d depth %d\n", count, depth);
        with_inner(0);          /* longjmp(top, 0) gives 1 */
        break;
    case 1:
        count++;
        printf("back 1, count %d depth %d big %d\n", count, depth, big[0]);
        break;
    }
    r = 0;
    while (!setjmp(inner)) {
        if (++r < 3)
            longjmp(inner, 0);
        printf("not reached either\n");
    }
    printf("r %d count %d\n", r, count);
    printf("rec %d\n", rec(4, &top));
    if (!setjmp(cmpj))
        qsort(arr, 8, sizeof arr[0], cmp);
    else
        printf("out of qsort after %d compares\n", ncmp);
    for (vi = 0; setjmp(inner) != 4; vi++)
        if (vi < 9) {
            vi++;
            longjmp(inner, vi % 5);
        }
    printf("for %d\n", vi);
    printf("floats ret %d\n", floats());
    setjmp(inner);
    if (count++ < 6)
        longjmp(inner, 1);
    printf("statement count %d\n", count);
    if (setjmp(inner) > 2) {
        printf("gt2 %d\n", r);
        return 3;
    }
    r += 5;
    longjmp(inner, r);
}
