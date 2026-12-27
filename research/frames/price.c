/* the price of a frame: one call, by its size; and a call at the very end of a piece of the stack */
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e9 + t.tv_nsec; }
static int none(int x) { return x + 1; }
#define L(n) static int leaf##n(int x) { char b[n]; char *p = b; p[x & 7] = x; p[8 + (x & 7)] = 1; return p[x & 7]; }
#define C(n) static int call##n(int x) { char b[n]; char *p = b; p[x & 7] = x; return none(p[x & 7]); }
L(64) L(240) L(500) L(2000) L(3000) L(8000) L(16000) L(20000)
C(64) C(240) C(500) C(2000) C(3000) C(8000)
typedef int F(int);
static int at(F *f, int left, int n) {      /* call f n times with about `left` bytes of the piece left */
    char pad[256]; pad[left & 63] = 1;
    if (left > 0) return at(f, left - 1, n);
    int s = 0; for (int i = 0; i < n; i++) s += f(i); return s + pad[0] * 0;
}
#define T(f) t = now(); for (int i = 0; i < N; i++) s += f(i); t = now() - t; printf("%-10s %6.0f ns\n", #f, t / N - base);
int main(int argc, char **argv) {
    int N = 20000, s = 0; double t, base = 0;
    T(none) base = t / N;
    T(leaf64) T(leaf240) T(leaf500) T(leaf2000) T(leaf3000) T(leaf8000) T(leaf16000) T(leaf20000)
    T(call64) T(call240) T(call500) T(call2000) T(call3000) T(call8000)
    F *f[] = { leaf240, leaf2000, leaf8000, call2000 }; const char *n[] = { "leaf240", "leaf2000", "leaf8000", "call2000" };
    for (int k = 0; k < 4; k++) { double lo = 1e18, hi = 0; int wh = 0; for (int d = 0; d < 66; d++) { t = now(); s += at(f[k], d, 1500); t = (now() - t) / 1500 - base; if (t < lo) lo = t; if (t > hi) hi = t, wh = d; }
        printf("%-10s at every depth: best %5.0f, worst %5.0f ns (depth %d)\n", n[k], lo, hi, wh); }
    return s == 42;
}
