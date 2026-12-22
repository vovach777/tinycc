/* && and || of any shape fold into one test; found by ffmpeg (libswscale), where a tail
   that did not fold was translated again for both branches: 2**n */
#include <stdio.h>
static int calls;
static int t(int m, int k) { calls++; return m >> k & 1; }
static int f1(int m) { return (t(m,0) || t(m,1)) && (t(m,2) || t(m,3)) ? 5 : 7; }
static int f2(int m) { if (((t(m,0) && t(m,1)) || t(m,2)) && t(m,3)) return 1; else if (t(m,4)) return 2; return 3; }
static int f3(int m) { return t(m,0) || ((t(m,1) && !t(m,2)) || t(m,3)) && t(m,4); }
static int f4(int m) { return !(t(m,0) && (t(m,1) || t(m,2) && (t(m,3) || t(m,4)))); }
static int g1(int m) { int a = m & 1, b = m & 2, c = m & 4, d = m & 8, e = m & 16;
    if ((a || b) && (c || d)) m += 100; else m += 200;
    if ((a && !b || c) && (d || !e)) m += 1000;
    while ((a || c) && (b || d) && m < 5000) m += 1500;
    return m; }
#define P(n) if ((x == n || x == n + 40) && (y == n + 1 || y == n + 2)) r = n; else
#define P4(n) P(n) P(n + 1) P(n + 2) P(n + 3)
static int chain(int x, int y) { int r = -1; P4(0) P4(4) P4(8) P4(12) P4(16) P4(20) P4(24) P4(28) r = -2; return r; }
static int isx(int f) { return f == 3 || f == 7 || f == 12 || f == 31 || f == 45; }
#define ISX(f) (f == 3 || f == 7 || f == 12 || f == 31 || f == 45 || f == 46 || f == 47 || f == 60)
static int conv(int s, int d) { int r = 0;
    if (ISX(s) && ISX(d) && (s == d || !ISX(d)) || s == 9 && (ISX(d) || d == 9)) r |= 1;
    if ((ISX(s) || s == 5 || s == 6) && (ISX(d) || d == 5) && !(s == 5 && d == 5)) r |= 2;
    if (!ISX(s) && (ISX(d) || (d == 8 || d == 9) && (s == 8 || s == 9))) r |= 4;
    return r; }
int main(void)
{
    int m, x, y; unsigned h = 0;
    for (m = 0; m < 32; m++) {
        calls = 0;
        printf("%d%d%d%d", f1(m), f2(m), f3(m), f4(m));
        printf(" %d %d\n", calls, g1(m));
    }
    for (x = 0; x < 75; x++) for (y = 0; y < 62; y++) h = h * 31 + chain(x, y) * 8 + conv(x, y) + isx(y);
    printf("%08x\n", h);
    return 0;
}
