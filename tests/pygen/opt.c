/* pyopt, the optimizer of pymat: what it knows must hold where it is used. */
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <limits.h>
static unsigned h = 1;
static void put(long v) { h = (h ^ (unsigned)v) * 16777619u; h = (h ^ h >> 13 ^ (unsigned)(v >> 32)) * 31u; }
/* a range from a condition holds only in its branch (ffmpeg, decode_cabac_residual) */
static int branch(int a, int b, int n)
{
    int i, r = 0;
    if (!a && n == 64) { for (i = 0; i < 63; i++) r += i; if (i == n - 1) r++; }
    else if (a && b) { for (i = 0; i < 7; i++) r += i; if (i == n - 1) r += 2; }
    else { for (i = 0; i < n - 1; i++) r += i; if (i == n - 1) r += 4; }
    return r + (n - 1);
}
/* all views see the same bytes; a store through one changes what the others load */
union u { uint8_t b[16]; int8_t c[16]; uint16_t s[8]; int32_t i[4]; uint32_t w[4]; int64_t l[2]; };
static void views(union u *u, union u *v, int k)
{
    int32_t x = u->i[0], y = u->i[1];
    u->b[1] = 200; put(u->i[0]); put(x); put(u->s[0]); put(u->c[1]); put(u->b[1]);
    u->i[1] = -5; put(u->b[4]); put(u->l[0]); put(y); put(u->w[1]);
    v->s[k] = 0x1234; put(u->i[0]); put(u->i[1]); put(u->l[1]); put(v->s[k]);
    u->c[k] = -1; put(u->b[k]); put(v->w[k / 4]); put(v->i[k / 4]);
    memset(u, k, 5); put(u->l[0]); put(u->i[0]);
}
static int *pp;
static void clob(void) { *pp += 3; }
static int calls(int *p) { int a = *p; clob(); int b = *p; clob(); return a * 100 + b * 10 + *p; }
/* bytes to words, both orders, and what only looks like it */
static void words(const uint8_t *p)
{
    put(p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24);
    put((uint32_t)p[0] << 24 | p[1] << 16 | p[2] << 8 | p[3]);
    put(p[5] | p[6] << 8); put(p[5] << 8 | p[6]); put(p[5] | p[7] << 8); put(p[1] | p[1] << 8);
    put((int)(p[3] | p[4] << 8 | p[5] << 16 | (uint32_t)p[6] << 24));
    put(p[0] | p[1] << 8 | p[2] << 16 | (uint64_t)p[3] << 24 | (uint64_t)p[4] << 32 | (uint64_t)p[5] << 40
        | (uint64_t)p[6] << 48 | (uint64_t)p[7] << 56);
}
/* conversions at the edges; counters that wrap on purpose */
static void edges(int a, unsigned b, long c, unsigned long d)
{
    put(a ^ b); put((int)(a ^ b) * 3); put((int)(b | a) >> 1); put((short)(a ^ (unsigned short)b));
    put((short)a); put((signed char)(a + 1)); put((unsigned char)-a); put((int)b < 0); put((long)d < 0);
    put(d == 0); put((long)d == -1); put((int)b == -1); put(b + 1); put(b - 1); put(b * b); put((int)(b * 3));
    put((int)c); put((unsigned)c); put(-(long)a); put(~a); put((int)(b << 5)); put(a >> 3); put(b >> 3);
    if (a >= 0 && a < 100) { put(a * a - 7); put((short)(a * 300)); }
    if (a > INT_MAX - 2) put((long)a + 1); else put(a + 1);
    if (b < 10) put(b - 11); else if (b > UINT_MAX - 10) put(b + 20);
}
static int loops(int n, unsigned m, const int *t)
{
    int i, j, r = 0; unsigned k; unsigned char c;
    for (i = 0; i < n; i++) { for (j = i; j < n; j += 3) r += t[(i + j) & 7] * (i - j); if (r > 100000) break; }
    for (k = m; k < m + 5; k++) r ^= k << 3;
    for (c = 250; c; c++) r += c;
    for (i = n; i--;) { if (i & 1) continue; r = r * 5 + i; }
    for (i = 0, j = n; i < j; i++, j--) r += t[i & 7] << (j & 3);
    do { r--; if (r % 7 == 0) break; } while (i-- > -20);
    while (n > 0) { n -= 2; if (n == 1) { r += 1000; continue; } r ^= n; }
    return r + i * 3 + n;
}
static int post(int *a, int i) { int r = a[i++]; r += a[i++] * 10; a[i--] = r; r += i; return r + a[i + 1]; }
static double fl(double x, float y) { double z = x * y; float w = x * y; z += x * y; return z - w + (0 - x) + (x + 1.5) + (x + 1.5 + 2.5); }
struct s { int a; short b; unsigned char c[6]; struct s *n; };
static int fields(struct s *p, struct s *q) { p->a = 5; q->a = 6; p->b = -3; q->c[0] = p->b; p->n = q; p->n->b = 9; return p->a * 1000 + p->b * 100 + q->c[0] + p->n->a + (p->n == q) * 7; }
/* loops that become `for ... in range`, and those that must not */
static int L;
static int count(int a, int n, const int *t)
{
    int i, j, k, r = 0;
    for (i = a; i < n; i++) r += i; put(i);
    for (i = a; i <= n; i++) r += i; put(i);
    for (i = n; i > a; i--) r ^= i; put(i);
    for (i = n; i >= a; i -= 2) r ^= i; put(i);
    for (i = a; i < n; i += 3) { if (t[i & 7] < 0) continue; r += t[i & 7]; } put(i);
    for (i = a; i < n; i++) { if (t[i & 7] == 9) break; r -= i; } put(i);
    for (i = a; i < n; i++) { r += i; if (r & 4) i++; } put(i);
    for (i = a; i < n; i++) { r += n; if (r & 1) n--; } put(i); put(n);
    for (i = a, j = n; i < j; i++, j--) r += i * j; put(i); put(j);
    for (i = a; i < n; i++) { for (j = 0; j < i; j++) { if (j == 5) break; r += j; } r += j; } put(i);
    for (i = a; i < n; i++) { if (i == 11) return r; L += i; } put(i);
    for (i = 0; i < L; i++) { r += i; if (i > 3) L = 2; } put(i); L = 9;
    for (i = 0; i < L; i++) r += i * 2; put(i);
    for (i = a, k = 0; i < n; i++) { if (i & 1) { k += i; } else { k -= 1; if (k > 50) continue; } r += k; } put(i); put(k);
    i = a; while (i < n) { i++; if (i & 2) continue; r += i; } put(i);
    return r;
}
/* counting down from a constant: the variable does not stay above it (ffmpeg, pred8x8_plane) */
static int down(int n, const int *t)
{
    int i, r = 0; short k; long l;
    for (i = 8; i > 0; --i) r += t[i & 7] * i; put(i);
    for (i = 5; i >= 0; i--) r = r * 3 + i; put(i); put((unsigned)i);
    for (i = 7; i; i--) r ^= i << i; put(i);
    for (k = 3; k > -4; k--) r += k * n; put(k);
    for (l = 2; l > -3; l -= 1) r += t[l & 7]; put(l); put((unsigned)l);
    for (i = 6, k = 0; i > 0; i--) { r += i; if (r & 1) i++, r += 4; if (++k > 30) break; } put(i);
    i = 4; do { r += i; } while (--i > n); put(i); put((unsigned)i >> 1);
    return r;
}
static int jump(int a, int n) { int i, j, r = 0; for (i = a; i < n; i++) { for (j = 0; j < i; j++) { if (j == 5) goto next; r += j; } r++; next:; } return r * 3 + i; }
/* values that do not change in a loop are computed before it, if it is safe */
static long invariant(const int *p, int a, int b, int n, unsigned s, const int *null)
{
    long r = 0; int i, j;
    for (i = 0; i < n; i++) {
        r += p[(a + b) & 7] * (long)(a * b) + ((a + b) << (s & 31) >> 3);
        for (j = 0; j < 3; j++) r += (a ^ b) + i * (a - b) + p[(i * a + j) & 7];
        if (i == 2) a += 5;
        if (null) r += null[a & 7];
        if (b) r += 1000 / b; else r -= a;
    }
    return r;
}
static int seven(int x, int k, int m) { if (k == 7) x += m; else x -= k; return x * k + (m > 2 ? m : -m); }
static int sixteen(short x, unsigned char n) { int i, r = 0; for (i = 0; i < n; i++) r += (short)(x * i) + (n == 16); return r; }
static int rec(int n, int k) { return n <= 0 ? k : rec(n - 1, k + n) + 1; }
static int byptr(int x, int k) { return x * k; }
static const short TAB[8] = {-1, 2, -300, 32767, -32768, 5, 0, 7}; static const float FT[3] = {.5f, 1e30f, -0.f};
static const struct { const short *p; int n; } TT[2] = {{TAB + 2, 3}, {TAB, 8}};
static int VAR[4] = {1, 2, 3, 4};
static int tables(int i) { VAR[1]++; return TAB[3] + TAB[4] + TT[0].p[i & 3] * TT[1].n + VAR[1] + (FT[1] > 1e29f) + (1 / FT[2] < 0); }
int main(void)
{
    static const int V[] = {0, 1, -1, 2, 7, 63, 64, 99, 100, 127, 128, 255, 256, 32767, 32768, 65535, INT_MAX, INT_MIN, INT_MAX - 1, -128, -32769};
    int a, b, i; union u u, v; uint8_t by[16]; int t[8] = {3, -1, 4, 1, -5, 9, 2, 6};
    for (a = 0; a < 2; a++) for (b = 0; b < 2; b++) for (i = 62; i < 67; i++) put(branch(a, b, i)), put(branch(a, b, 8));
    for (i = 0; i < 16; i++) by[i] = i * 57 + 131;
    for (i = 0; i < 8; i++) { memcpy(&u, by, 16); memcpy(&v, by, 16); views(&u, &v, i); views(&u, &u, i); }
    printf("%08x\n", h);
    pp = &a; put(calls(&a)); pp = &b; put(calls(&a)); for (i = 0; i < 8; i++) words(by + i);
    printf("%08x\n", h);
    for (i = 0; i < 21; i++) for (b = 0; b < 21; b++) edges(V[i], V[b], V[i] * 65537L * (b + 1), (unsigned long)V[b] - (i & 1));
    printf("%08x\n", h);
    for (i = 0; i < 40; i++) put(loops(i, UINT_MAX - i, t));
    for (i = 0; i < 5; i++) put(post(t, i));
    printf("%08x\n", h);
    for (a = -3; a < 14; a++) for (b = -2; b < 15; b += 3) put(count(a, b, t)), put(L), put(jump(a, b)), put(down(b, t));
    printf("%08x\n", h);
    for (i = 0; i < 21; i++) for (b = -1; b < 6; b++) put(invariant(t, V[i] % 40000, V[(i * 5 + 1) % 21] % 40000, b, V[i], b & 1 ? 0 : t));
    printf("%08x\n", h);
    int (*volatile fp)(int, int) = byptr;
    for (i = 0; i < 6; i++) { put(seven(i, 7, i)); put(seven(i * 9, 7, 3)); put(sixteen(i * 7001, 16)); put(rec(i, 3)); put(fp(i, 4)); put(byptr(i, 3)); put(tables(i)); }
    printf("%08x\n", h);
    for (i = 0; i < 9; i++) printf("%.17g ", fl(V[i] / 3.0, i * .1f));
    struct s p = {0}, q = {0}; printf("%d %d %d\n", fields(&p, &q), fields(&p, &p), fields(&q, &p));
    return 0;
}
