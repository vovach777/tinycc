/* pyinline: calls whose bodies replace them, wherever they stand; the order of side effects
   and what is evaluated at all must stay */
#include <stdio.h>
#include <stdlib.h>

static int trace[64], nt, g = 3;

static int say(int x) { if (nt < 64) trace[nt++] = x; return x; }
static int bump(int by) { g += by; return g; }
static int clip(int v) { if (v & ~255) return ~v >> 31 & 255; return v; }
static int sign(int v) { if (v < 0) return -1; if (v > 0) return 1; return 0; }
static int pick(int k, int a, int b)
{
    if (k == 0) return a;
    if (k == 1) { if (a > b) return b; a += 1; } else a -= 1;
    return a * 2 + b;
}
static void setp(int *p, int v) { *p = v; }
static unsigned char narrow(int v) { return v; }
static int once(int n) { int i, s = 0; for (i = 0; i < n; i++) s += clip(i * 40 - 300); return s; }
static int find(const int *a, int n, int v) { int i; for (i = 0; i < n; i++) if (a[i] == v) return i; return -1; }
static int fact(int n) { return n < 2 ? 1 : n * fact(n - 1); }
static int even(int n);
static int odd(int n) { return n ? even(n - 1) : 0; }
static int even(int n) { return n ? odd(n - 1) : 1; }
static int local(int v) { int a[2]; setp(a, v); setp(a + 1, a[0] + 1); return a[0] * a[1]; }
static char *grow(int n) { char *p = malloc(n); if (p) p[0] = n; return p; }
static double half(double x) { return x / 2; }
static int same(int v) { return v; }                    /* its parameter is another v */

static void dump(const char *what)
{
    int i;
    printf("%s:", what);
    for (i = 0; i < nt; i++) printf(" %d", trace[i]);
    printf(" g=%d\n", g);
    nt = 0;
}

int main(void)
{
    int i, v = 5, s = 0, a[8];
    int (*fp)(int) = sign;
    static char *cell[3];

    s = g + bump(4) * 100;           dump("load before call");
    v = same(9);
    s = say(1) + say(2) * say(3) - clip(say(400));      printf("%d", s); dump(" args");
    if (say(0) && say(1)) say(99);                      dump("and");
    if (say(1) && say(0) && say(5)) say(99);            dump("and3");
    if (say(0) || say(7)) say(98);                      dump("or");
    if ((say(0) || say(1)) && !say(0)) say(97);         dump("mixed");
    s = say(1) ? say(2) : say(3);                       dump("ternary");
    s = v > 100 ? say(4) + 1 : v > 8 ? say(5) + bump(1) : say(6);   printf("%d", s); dump(" chain");
    for (i = 0; say(i) < 3 && bump(1) < 1000; i++) say(-1);         dump("for");
    i = 4;
    while (i-- && say(i) != 1) { if (i == 3) continue; say(50); }   dump("while");
    do { i++; } while (clip(say(i)) < 4);               dump("do");
    a[bump(-10) & 7] = bump(5);                         printf("%d", a[(g - 5) & 7]); dump(" index");
    for (i = -2; i < 3; i++) printf("%d%d ", sign(i), fp(i));
    for (i = 0; i < 4; i++) printf("%d ", pick(i, i + 3, 4) + pick(1, 9, i));
    printf("\n%d %d %d\n", once(20), fact(6), even(7) + 2 * even(8));
    for (i = 0; i < 8; i++) a[i] = i * i;
    printf("%d %d %d\n", find(a, 8, 25), find(a, 8, 26), local(6));
    for (i = 0; i < 3; i++) cell[i] = grow(100000 << i);
    printf("%d %d %g\n", cell[0][0] == (char)100000, cell[2] != 0, half(5) + half(half(3)));
    printf("%d %d\n", narrow(-1) + narrow(256 + 7), narrow(clip(1000)) == 255);
    switch (say(2)) { case 1: say(1); case 2: say(22); case 3: say(33); break; default: say(9); }
    dump("switch");
    return 0;
}
