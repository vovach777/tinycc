/* qsort on descending, equal and sawtooth inputs, up to 200000 elements */
#include <stdio.h>
#include <stdlib.h>

#define N 200000
static long a[N];

static int cmp_long(const void *x, const void *y)
{
    long p = *(const long *)x, q = *(const long *)y;
    return (p > q) - (p < q);
}

static unsigned long long hash(long *v, int n)
{
    unsigned long long h = 1469598103934665603ULL;
    for (int i = 0; i < n; i++) {
        h ^= (unsigned long long)v[i];
        h *= 1099511628211ULL;
    }
    return h;
}

static void fill(int kind)
{
    for (int i = 0; i < N; i++) {
        switch (kind) {
        case 0: a[i] = N - i; break;                 /* descending */
        case 1: a[i] = 42; break;                   /* all equal */
        case 2: a[i] = i % 1000; break;             /* sawtooth up */
        case 3: a[i] = 999 - (i % 1000); break;     /* sawtooth down */
        default: a[i] = (i * 7919L) % 100003L; break; /* pseudo random */
        }
    }
}

int main(void)
{
    for (int kind = 0; kind < 5; kind++) {
        fill(kind);
        qsort(a, N, sizeof(a[0]), cmp_long);
        int sorted = 1;
        for (int i = 1; i < N; i++)
            if (a[i - 1] > a[i]) sorted = 0;
        printf("kind %d sorted %d first %ld mid %ld last %ld hash %llu\n",
               kind, sorted, a[0], a[N / 2], a[N - 1], hash(a, N));
    }
    long s[] = { 5, -1, 3, 3, 0, 9, -7 };
    qsort(s, sizeof(s) / sizeof(s[0]), sizeof(s[0]), cmp_long);
    printf("small");
    for (unsigned i = 0; i < sizeof(s) / sizeof(s[0]); i++) printf(" %ld", s[i]);
    printf("\n");
    return 0;
}
