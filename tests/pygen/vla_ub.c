/* variable length arrays: UB, and what does not fit; each case stops the program */
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>

static jmp_buf jb;
static int use(int *p) { return p[0]; }

static int one(int n) { int a[n]; a[0] = 1; return use(a); }
static int two(int n, int m) { int a[n][m]; a[0][0] = 1; return use(a[0]); }
static int par(int n, int a[2][n]) { return (int)sizeof a[0]; }
static int left(int n)
{
    int k;
    for (k = 0; k < 2; k++) {
        int a[n];
        a[0] = k;
        if (k == 0) {
            if (setjmp(jb))
                return 5;
        } else
            longjmp(jb, 1);         /* the array of the setjmp is gone, this is another */
    }
    return use(&k);
}

int main(int argc, char **argv)
{
    int zero = 0, r = 0, buf[4] = {0};
    switch (argv[1][0]) {
    case '0': r = one(zero); break;
    case '1': r = one(-1); break;
    case '2': r = two(-2, -3); break;
    case '3': r = par(zero, (void *)buf); break;
    case '4': r = two(2147483647, 2147483647); break;   /* 2^64 bytes */
    case '5': r = left(3); break;
    case '6': r = two(1 << 30, 1 << 30); break;         /* 2^62 bytes: no such memory */
    }
    printf("not stopped: %d\n", r);
    return 0;
}
