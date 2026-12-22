/* variable length arrays against gcc: scopes left in every way, sizes, parameters, reuse
   of the stack, setjmp.  vla_ub.c: what is UB */
#include <setjmp.h>
#include <stdio.h>
#include <string.h>

static int sum(int n, int m, int a[n][m])
{
    int i, j, s = 0;
    for (i = 0; i < n; i++)
        for (j = 0; j < m; j++)
            s = s * 3 + a[i][j];
    return s + (int)sizeof(a[0]);
}

static int two(int n, int m)
{
    int a[n][m], (*p)[m] = a, i, j;
    for (i = 0; i < n; i++)
        for (j = 0; j < m; j++)
            a[i][j] = i * 7 - j;
    p++;
    return sum(n, m, a) + (int)(sizeof a) + (int)((char *)p - (char *)a) + p[-1][m - 1];
}

/* mixed element types: neighbours must not overlap */
static double mix(int n)
{
    char c[n];
    double d[n];
    short s[n * 3];
    struct { char k; long v; } t[n];
    double r = 0;
    int i;
    memset(c, 0x55, sizeof c);
    for (i = 0; i < n; i++)
        d[i] = i + 0.25, t[i].k = i, t[i].v = -i;
    memset(s, 0x11, sizeof s);
    for (i = 0; i < n; i++)
        r += c[i] + d[i] * t[i].k + t[i].v;
    return r + sizeof t + ((unsigned long)d % sizeof(double)) + ((unsigned long)t % 8);
}

/* every way out of the scope; without the release the stack (1 MB) would not last */
static long ways(int rounds)
{
    long s = 0;
    int i, k;
    for (i = 0; i < rounds; i++) {
        char a[1000 + i % 7];
        a[i % 1000] = i;
        if (i % 5 == 1)
            continue;
        {
            int b[i % 50 + 1];
            b[i % 50] = i;
            if (i % 5 == 2)
                goto out;
            s += b[i % 50];
        }
        for (k = 0; k < 3; k++) {
            short c[k + 200];
            c[k] = k;
            if (c[k] == i % 4)
                break;
            s += c[k];
        }
        switch (i % 3) {
        case 0: { int d[i % 9 + 1]; d[0] = 5; s += d[0]; break; }
        default: s++;
        }
    out:
        s += a[i % 1000];
    }
    return s;
}

static int back(int n)
{
    int k = 0, s = 0;
again: ;
    int a[n + k];
    a[n + k - 1] = k;
    s += a[n + k - 1] + (int)sizeof a;
    if (++k < 2000)
        goto again;
    return s;
}

static int rec(int n)
{
    int a[n], i, r = 0;
    for (i = 0; i < n; i++)
        a[i] = n * i;
    if (n > 1)
        r = rec(n - 1);
    for (i = 0; i < n; i++)
        r += a[i];
    return r;
}

static int calls;
static int count(void) { return ++calls; }

static int sizes(int n)
{
    int a[count() + n];             /* evaluated once */
    typedef int row[n];
    row r;
    n += 100;                       /* the type keeps its size */
    return (int)(sizeof a + sizeof a + sizeof(row) * 1000 + sizeof r * 7
                 + sizeof(char[n]) + sizeof(int[count()][3])) + calls;
}

/* values that leave the scope of their array: taken before it is gone */
struct P { int x, y[3]; };
static int exg(int n) { return ({ int a[n]; a[0] = n; a[0]; }) + 100 * ({ int b[n]; b[0] = n + 1; b[0]; }); }
static struct P exh(int n) { struct P a[n]; a[1].x = n; a[1].y[2] = 7; return a[1]; }
static double exd(int n) { double a[n]; a[n - 1] = n + .5; return a[n - 1]; }
static int exk(int n) { int s = 0; for (int i = 0; i < 3; i++) s = s * 10 + ({ int a[n + i]; a[i] = i + 1; a[i]; }) * ({ char b[n + i]; b[i] = 2; b[i]; }); return s; }
static struct P exe(int n) { return ({ struct P a[n]; a[1].x = n; a[1].y[2] = 8; a[1]; }); }

static unsigned long wide(int n) { int (*p)[n]; return sizeof *p; }    /* not in 32 bits */

static jmp_buf jb;
static void jump(int v) { int a[v + 10]; a[v] = v; longjmp(jb, a[v]); }

static int jumps(int n)
{
    volatile int turns = 0;
    int keep[n];
    keep[n - 1] = 77;
    if (setjmp(jb) < 3) {           /* keep is alive all the time */
        int inner[n * 2];
        inner[0] = turns++;
        jump(inner[0] + 1);
    }
    {
        int after[n];
        memset(after, 0, sizeof after);
    }
    return keep[n - 1] + turns;
}

int main(void)
{
    int n, m;
    for (n = 1; n < 6; n++)
        for (m = 1; m < 6; m++)
            printf("%d ", two(n, m));
    for (n = 1; n < 20; n++)
        printf("%g %d %d ", mix(n), rec(n), back(n));
    printf("%ld ", ways(5000));
    printf("%d ", sizes(3));
    printf("%d ", sizes(8));
    for (n = 3; n < 300; n *= 9) {
        printf("%d %d %g ", exg(n), exh(n).x + exh(n).y[2], exd(n));
        printf("%d %d ", exk(n), exe(n).x + exe(n).y[2]);
    }
    printf("%lu ", wide((1 << 30) + 1));
    printf("%d\n", jumps(4));
    return 0;
}
