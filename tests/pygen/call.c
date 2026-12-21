/* stage 5: calls — recursion, parameters and results of every integer width,
   structures by value and as results, `...` with va_list, function pointers
   (tables, parameters, results, compares), calls in conditions.  Every gate
   function takes (int a, int b); globals keep their state between calls, so
   the reference calls in the same order. */

typedef __builtin_va_list va_list;
#define va_start(ap, last) __builtin_va_start(ap, last)
#define va_arg(ap, t) __builtin_va_arg(ap, t)
#define va_end(ap) __builtin_va_end(ap)
#define va_copy(d, s) __builtin_va_copy(d, s)

struct pt { int x, y; };
struct big { long long a; int v[5]; char tag; short h; };
static struct pt mkpt(int x, int y);
static struct big mkbig(int a, int b);
struct wrap { struct pt p; struct big b; unsigned char c; };

static int iabs(int x) { return x < 0 ? -x : x; }
static int fib(int n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
static unsigned gcd(unsigned a, unsigned b) { return b ? gcd(b, a % b) : a; }
static int ack(int m, int n)
{
    if (m == 0) return n + 1;
    if (n == 0) return ack(m - 1, 1);
    return ack(m - 1, ack(m, n - 1));
}
static int is_odd(int n);
static int is_even(int n) { return n == 0 ? 1 : is_odd(n - 1); }
static int is_odd(int n) { return n == 0 ? 0 : is_even(n - 1); }
static long long sum_to(int n) { return n <= 0 ? 0 : n + sum_to(n - 1); }

int k_recursion(int a, int b)
{
    unsigned ua = a, ub = b;
    return fib(iabs(a % 16)) * 7 + (int)gcd(ua | 1, ub | 2) + ack(2, iabs(b % 5))
           + is_even(iabs(a % 60)) * 1000 + (int)(sum_to(iabs(b % 200)) & 0xffff);
}

/* parameters are converted to their types at the call */
static long long many(char c, unsigned char uc, short s, unsigned short us, int i,
                      unsigned u, long long ll, unsigned long long ull, _Bool z,
                      signed char sc, long l)
{
    return c * 3 + uc * 5 + s * 7 + us * 11 + i * 13 + (long long)u * 17 + ll * 19
           + (long long)(ull >> 3) + z * 23 + sc * 29 + l * 31;
}

int k_params(int a, int b)
{
    long long r = many(a, a, b, b, a * b, a - b, (long long)a << 20, (unsigned long long)b << 33,
                       a & 4, b, (long)a * b);
    return (int)(r ^ (r >> 32));
}

static char rc(int x) { return x; }
static unsigned char ruc(int x) { return x; }
static short rs(int x) { return x; }
static unsigned short rus(int x) { return x; }
static _Bool rz(int x) { return x; }
static unsigned ru(long long x) { return x; }
static long long rll(int x, int y) { return (long long)x * y; }

int k_results(int a, int b)
{
    int t = rc(a) + ruc(b) * 3 + rs(a * 300) * 5 + rus(b * 300) * 7 + rz(a & b) * 11;
    t += (int)ru((long long)a * 100000) + (int)(rll(a, b) >> 7);
    t ^= rc(a + 200) == (char)(a + 200);
    return t;
}

static struct pt mkpt(int x, int y) { struct pt p; p.x = x; p.y = y; return p; }
static struct big mkbig(int a, int b)
{
    struct big r;
    int i;
    r.a = (long long)a * b;
    for (i = 0; i < 5; i++)
        r.v[i] = a + i * b;
    r.tag = a;
    r.h = b;
    return r;
}
static struct pt addpt(struct pt p, struct pt q) { p.x += q.x; p.y += q.y; return p; }

int k_struct_ret(int a, int b)
{
    struct pt p = mkpt(a, b), q;
    struct big g = mkbig(a, b);
    q = addpt(p, mkpt(b, 3));
    return q.x * 3 + q.y + mkpt(b, a).x * 5 + (int)(g.a >> 3) + g.v[4] + g.tag + g.h
           + mkbig(b, a).v[2];
}

/* the callee owns its copy */
static int spoil(struct big g, struct pt p)
{
    int i, t = 0;
    for (i = 0; i < 5; i++) {
        g.v[i] *= 2;
        t += g.v[i];
    }
    p.x = 99;
    return t + p.x + g.tag;
}
static int nested(struct wrap w) { return w.p.x + w.b.v[1] + w.c + spoil(w.b, w.p); }

int k_struct_param(int a, int b)
{
    struct big g = mkbig(a, b);
    struct pt p = mkpt(a, b);
    struct wrap w;
    int r = spoil(g, p);
    w.p = p;
    w.b = g;
    w.c = b;
    r += g.v[1] + p.x;             /* unchanged by spoil */
    return r + nested(w) * 3 + w.b.v[3];
}

/* `...`: a tiny formatter over va_list, va_copy, passing va_list on */
static long long vsum(const char *fmt, va_list ap)
{
    long long t = 0;
    for (; *fmt; fmt++) {
        switch (*fmt) {
        case 'i': t = t * 3 + va_arg(ap, int); break;
        case 'u': t = t * 5 + va_arg(ap, unsigned); break;
        case 'l': t = t * 7 + va_arg(ap, long long); break;
        case 'c': t = t * 11 + (char)va_arg(ap, int); break;
        case 'p': t = t * 13 + *va_arg(ap, int *); break;
        case 's': { struct pt q = va_arg(ap, struct pt); t = t * 17 + q.x - 3 * q.y; break; }
        case 'B': { struct big g = va_arg(ap, struct big); t = t * 19 + g.a + g.v[4] + g.h; break; }
        }
    }
    return t;
}
static long long fsum(const char *fmt, ...)
{
    va_list ap, aq;
    long long r, s;
    va_start(ap, fmt);
    va_copy(aq, ap);
    r = vsum(fmt, ap);
    s = vsum(fmt, aq);
    va_end(aq);
    va_end(ap);
    return r * 2 - s;
}
static int count(int n, ...)
{
    va_list ap;
    int i, t = 0;
    va_start(ap, n);
    for (i = 0; i < n; i++)
        t = t * 31 + va_arg(ap, int);
    va_end(ap);
    return t;
}

int k_varargs(int a, int b)
{
    int x = a ^ b;
    long long r = fsum("iulcp", a, (unsigned)b, (long long)a * b, a + 1, &x);
    r += fsum("") + fsum("ll", (long long)b << 40, (long long)a);
    r += fsum("sBi", mkpt(a, b), mkbig(b, a), 5) + fsum("isi", 1, mkpt(b, -a), 2);
    return (int)(r ^ (r >> 29)) + count(0) + count(3, a, b, 7) + count(1, (char)a);
}

/* function pointers */
typedef int (*binop)(int, int);
static int op_add(int x, int y) { return x + y; }
static int op_sub(int x, int y) { return x - y; }
static int op_mul(int x, int y) { return x * y; }
static int op_xor(int x, int y) { return x ^ y; }
static binop ops[4] = { op_add, op_sub, op_mul, op_xor };
struct vt { binop f; const char *name; int bias; };
static struct vt table[] = { { op_sub, "sub", 1 }, { op_mul, "mul", 2 }, { 0, "none", 3 } };
static int apply(binop f, int x, int y) { return f ? f(x, y) : -1; }
static binop pick(int k) { return k & 1 ? op_xor : ops[k & 3]; }

static void bsort(int *v, int n, int (*cmp)(const int *, const int *))
{
    int i, j, t;
    for (i = 0; i < n; i++)
        for (j = 0; j + 1 < n - i; j++)
            if (cmp(&v[j], &v[j + 1]) > 0) {
                t = v[j]; v[j] = v[j + 1]; v[j + 1] = t;
            }
}
static int up(const int *x, const int *y) { return (*x > *y) - (*x < *y); }
static int down(const int *x, const int *y) { return up(y, x); }

int k_fnptr(int a, int b)
{
    int v[6], i, r = 0;
    binop f = ops[(unsigned)a % 4], g = pick(b);
    struct vt *t;
    r += f(a, b) + g(b, a) * 3 + apply(op_mul, a, 3) + apply(0, a, b);
    r += (f == g) * 100 + (f != op_add) * 200 + (pick(a) == op_xor) * 400;
    for (t = table; t < table + 3; t++)
        r += t->bias * apply(t->f, a, b) + t->name[0];
    for (i = 0; i < 6; i++)
        v[i] = (a * (i + 1)) ^ (b >> (i & 3));
    bsort(v, 6, (a & 1) ? up : down);
    for (i = 0; i < 6; i++)
        r = r * 7 + v[i];
    return r + (int)((ops[0] == op_add) + (table[2].f == 0));
}

/* calls in conditions: short circuit decides which calls run */
static int calls;
static int tick(int x) { calls++; return x; }
static void bump(int *p, int k) { *p += k; calls += 10; }

int k_cond_calls(int a, int b)
{
    int r = 0, i;
    calls = 0;
    if (tick(a > 0) && tick(b > 0))
        r += 1;
    if (tick(a & 1) || tick(b & 1))
        r += 2;
    r += tick(a) ? tick(b) : tick(a + b);
    for (i = 0; tick(i < (a & 7)); i++)
        bump(&r, i);
    i = 0;
    while (tick(r & 3) && i++ < 20)
        r += tick(5);
    return r * 1000 + calls;
}

/* state across calls: a static counter, a global accumulator */
static long long total;
static int seq(void) { static int n; return ++n; }
static void add_total(long long x) { total += x; }

int k_state(int a, int b)
{
    add_total(a);
    add_total((long long)b * seq());
    return (int)(total % 1000003) + seq();
}

/* results through pointers */
static void divmod(int x, int y, int *q, int *r) { *q = x / y; *r = x % y; }
static void swap(long long *x, long long *y) { long long t = *x; *x = *y; *y = t; }

int k_out_params(int a, int b)
{
    int q = 0, r = 0;
    long long x = a, y = (long long)b << 16;
    if (b != 0 && !(a == (-2147483647 - 1) && b == -1))
        divmod(a, b, &q, &r);
    swap(&x, &y);
    return q * 31 + r + (int)(x >> 8) + (int)y;
}

int main(void)
{
    return 0;
}
