/* stage 4: memory without calls — locals with their address taken, arrays,
   structs, unions, bitfields, packed structs, globals (data, rodata, bss),
   pointers.  Every function takes (int a, int b); globals keep their state
   between calls, so the reference calls in the same order. */

struct pt { int x, y; };
struct box { struct pt lo, hi; char tag; long long area; };
struct bits { unsigned u : 3; int s : 5; unsigned w : 12; int t : 1; };
struct __attribute__((packed)) pk { char c; int i; long long l; short h; };
union pun { unsigned u; unsigned char b[4]; short h[2]; };

static const int primes[8] = { 2, 3, 5, 7, 11, 13, 17, 19 };
int counters[16];
long long acc = 1;
static unsigned char bytes[] = "pygen\x01\x80\xff";
struct box gbox = { { 1, 2 }, { 30, 40 }, 'B', 0 };

int m_local_array(int a, int b)
{
    int v[9], i, j, t;
    for (i = 0; i < 9; i++)
        v[i] = (a * (i + 3) ^ b * (7 - i)) & 1023;
    for (i = 0; i < 9; i++)
        for (j = 0; j + 1 < 9 - i; j++)
            if (v[j] > v[j + 1]) { t = v[j]; v[j] = v[j + 1]; v[j + 1] = t; }
    return v[0] + v[4] * 3 + v[8] * 7;
}

int m_globals(int a, int b)
{
    counters[a & 15] += b;
    acc = acc * 31 + primes[b & 7] - counters[(a + b) & 15];
    return (int)(acc ^ (acc >> 29));
}

int m_struct(int a, int b)
{
    struct box x, y;
    struct pt *p = &x.hi;
    x.lo.x = a; x.lo.y = b;
    p->x = a + 10; p->y = b - 10;
    x.tag = (char)(a ^ b);
    x.area = (long long)(p->x - x.lo.x) * (p->y - x.lo.y);
    y = x;
    y.lo = gbox.hi;
    gbox.area += y.area & 0xffff;
    return y.lo.x + y.hi.y + y.tag + (int)(y.area >> 3) + (int)gbox.area;
}

int m_ptr(int a, int b)
{
    short s[12];
    short *p, *q, **pp = &p;
    int i, n = 0;
    for (i = 0; i < 12; i++)
        s[i] = (short)(a * i - b);
    p = s + (a & 7);
    q = &s[11 - (b & 3)];
    while (*pp < q) { n += **pp; (*pp)++; }
    return n + (int)(q - s) * 1000 + (p == q) + (p > s);
}

int m_union(int a, int b)
{
    union pun u;
    u.u = (unsigned)a * 2654435761u + (unsigned)b;
    u.b[1] ^= 0x5a;
    u.h[1] += 3;
    return (int)u.u + u.b[0] + u.b[3] * 256;
}

int m_bits(int a, int b)
{
    struct bits x;
    x.u = a; x.s = b; x.w = a * b; x.t = a ^ b;
    x.u += 5;
    x.s -= 7;
    return x.u + x.s * 8 + x.w * 256 + x.t * 1000000;
}

int m_packed(int a, int b)
{
    struct pk q[3];
    int i;
    long long s = 0;
    for (i = 0; i < 3; i++) {
        q[i].c = (char)(a + i);
        q[i].i = a * 1000 + b * i;
        q[i].l = (long long)a * b * (i + 1) - i;
        q[i].h = (short)(b - i);
    }
    for (i = 0; i < 3; i++)
        s += q[i].c + q[i].i + q[i].l + q[i].h;
    return (int)(s ^ (s >> 32)) + (int)sizeof(struct pk);
}

int m_string(int a, int b)
{
    const char *s = "Hello, pygen!";
    char buf[16];
    int i, n = 0;
    for (i = 0; s[i]; i++)
        buf[i] = s[i] ^ (char)(a & 31);
    buf[i] = 0;
    for (i = 0; buf[i]; i++)
        n = n * 7 + (unsigned char)buf[i];
    return n + bytes[b & 7] + "abc"[a & 1];
}

int m_2d(int a, int b)
{
    int m[4][5], i, j, s = 0;
    for (i = 0; i < 4; i++)
        for (j = 0; j < 5; j++)
            m[i][j] = (i + 1) * (j + a) - b;
    for (i = 0; i < 4; i++)
        s += m[i][(i + b) & 3] * (i + 1);
    return s;
}

int m_addr_param(int a, int b)
{
    int *p = &a;
    *p += b;
    p = &b;
    *p *= 3;
    return a - b;
}

int m_static(int a, int b)
{
    static int calls, last;
    int r = last * 3 + calls;
    calls++;
    last = a ^ b;
    return r;
}

long long m_ll_array(int a, int b)
{
    long long v[6];
    unsigned char c[6];
    int i;
    for (i = 0; i < 6; i++) {
        v[i] = ((long long)a << (i * 7)) + b;
        c[i] = (unsigned char)(v[i] >> 5);
    }
    return v[a & 3] - v[5] + c[b & 3] + c[5];
}

/* a union of a float and an integer whose address is never taken */
int m_union_f32(int a, int b)
{
    union { float f; unsigned u; } x, y;
    x.f = a;
    y.u = x.u ^ (b & 0x7fffff);
    return x.u + (y.f > x.f) + 2 * (y.f == x.f);
}

long long m_union_f64(int a, int b)
{
    union { double d; long long i; } x;
    x.d = (double)a * b;
    return x.i;
}

int main(void)
{
    return 0;
}
