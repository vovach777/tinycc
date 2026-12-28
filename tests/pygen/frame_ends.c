/* The address just behind an array is allowed (C11 6.5.6p8): of the first object of a frame, of one with a gap
   behind it, of a scalar, of a member, of a parameter. */
#include <stdio.h>

static int sum(const int *p, const int *e) { int s = 0; while (p < e) s += *p++; return s; }
static void fill(int *p, int n, int v) { for (int i = 0; i < n; i++) p[i] = v + i; }
static long dist(const void *a, const void *b) { return (const char *)b - (const char *)a; }

struct S { int h, v[4]; };

static int first(void) { int d[5]; fill(d, 5, 1); return sum(d, d + 5); }
static int gap(void)
{
    int a[5];
    char s[3];
    int b[4];
    fill(a, 5, 1); fill(b, 4, 10); s[0] = 1;
    return sum(a, &a[5]) + sum(b, b + 4) + (int)dist(s, &s[3]) + s[0];
}
static int scalar(int n) { int x = n; long y = n; return sum(&x, &x + 1) + (int)dist(&y, &y + 1); }
static int member(void) { struct S s, t; fill(&s.h, 5, 1); fill(&t.h, 5, 50); return sum(s.v, s.v + 4) + sum(t.v, t.v + 4) + (int)dist(&s, &s + 1); }
static int param(struct S s, int k) { return sum(s.v, s.v + 4) + sum(&k, &k + 1); }

/* only the end goes out: the array is in memory all the same, and so is its neighbour or not */
static int back(const int *e, int n) { int s = 0; while (n--) s = s * 10 + *--e; return s; }
static int only_end(int x) { int b = x, a[3]; a[0] = 1; a[1] = 2; a[2] = 3; return back(a + 3, 3) + b; }
static int both(int x) { int b = x, a[3]; a[0] = 4; a[1] = 5; a[2] = 6; return back(a + 3, 3) + back(&b + 1, 1); }
static int one(int x) { int a = x + 1; return back(&a + 1, 1); }

int main(void)
{
    struct S s = { 1, { 2, 3, 4, 5 } };
    printf("%d %d %d %d %d\n", first(), gap(), scalar(7), member(), param(s, 9));
    printf("%d %d %d\n", only_end(0), both(1), one(6));
    return 0;
}
