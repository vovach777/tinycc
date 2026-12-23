/* Branches with return, break, continue in them: the code behind the `if` is written
   once.  Found by ffmpeg (matroska_parse_tracks): every `if (a) { if (b) return; }`
   doubled the rest, 18 MB of Python for one function. */
#include <stdio.h>
static int n;
static int t(int m, int k) { n++; return m * 2654435761u >> (k + 7) & 1; }
#define R(k) if (t(m, k)) { r += k; if (t(m, k + 1)) return r; r ^= k; }
static int rets(int m) { int r = m;
    R(0) R(1) R(2) R(3) R(4) R(5) R(6) R(7) R(8) R(9) R(10) R(11) R(12) R(13) R(14) R(15) R(16) R(17) R(18) R(19)
    return -r; }
#define C(k) if (t(m + i, k)) { r += k; if (t(m, k + i)) continue; if (t(m - i, k)) break; r ^= i; } else if (r & 64) { if (r & 1) return r; r += 3; }
static int loop(int m) { int i, r = m;
    for (i = 0; i < 4; i++) { C(0) C(1) C(2) C(3) C(4) C(5) C(6) C(7) C(8) C(9) C(10) C(11) C(12) C(13) r += 7; }
    return r * 3; }
#define S(k) if (t(m, k + s)) { r += s; if (t(m, k)) break; if (r & 32) return r; if (r & 8) goto out; }
static int sw(int m, int s) { int r = m;
    switch (s) {
    case 0: S(1) S(2) S(3) S(4) S(5) S(6) S(7) S(8) S(9) S(10) S(11) S(12) r++;
    case 1: S(2) S(3) S(4) r += 2; break;
    case 2: while (r < 1000) { if (t(r, 1)) { if (t(r, 2)) goto out; r += 5; } r += r & 7 ? 11 : 13; if (t(r, 3)) break; }
    default: S(5) S(6) r += 9;
    }
    r += 100;
out:
    return r ^ s; }
static void v(int m, int *p) { if (t(m, 0)) { if (t(m, 1)) return; *p += 1; } if (t(m, 2)) { if (t(m, 3)) return; *p += 2; } *p += 4; }
int main(void)
{
    int m, s, p = 0; unsigned h = 0;
    for (m = 0; m < 3000; m++) {
        h = h * 31 + rets(m); h = h * 31 + loop(m); v(m, &p);
        for (s = 0; s < 4; s++) h = h * 31 + sw(m, s);
        if (m % 500 == 0) printf("%08x %d %d\n", h, n, p);
    }
    printf("%08x %d %d\n", h, n, p);
    return 0;
}
