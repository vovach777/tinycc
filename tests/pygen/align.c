/* alignment (docs/PYGEN.md, 21.12): casts the compiler cannot prove are forks —
   a flag outside loops, a versioned loop, slow where the check cannot leave the
   loop — proven addresses are fast, packed fields fork.  The addresses are
   misaligned on purpose: gcc on x86-64 reads them as they are, and so must the
   fork.  Every gate function takes (int a, int b). */

static unsigned char mem[512] __attribute__((aligned(16)));
static unsigned char out[512] __attribute__((aligned(16)));

static void fill(int a, int b)
{
    int i;
    for (i = 0; i < 512; i++) {
        mem[i] = (unsigned char)(a * 31 + b * 7 + i * 13);
        out[i] = 0;
    }
}

static unsigned mix(unsigned char *p, int n)
{
    unsigned h = 2166136261u;
    int i;
    for (i = 0; i < n; i++)
        h = (h ^ p[i]) * 16777619u;
    return h;
}

static int rd2(void *v) { int *p = v; return p[0] + p[1] * 3; }
static void wr2(void *v, int x) { int *p = v; p[0] = x; p[1] = x ^ 0x5a5a5a5a; }
static int sum(void *v, int n) { int *p = v, s = 0, i; for (i = 0; i < n; i++) s += p[i] * (i + 1); return s; }
static int shorts(char *c, int n) { int s = 0, i; for (i = 0; i < n; i++) s += *(short *)(c + i) * (i + 1); return s; }
static void copy(void *d, void *s, int n) { int *q = d, *p = s, i; for (i = 0; i < n; i++) q[i] = p[i] + i; }
static long long nest(void *v, int n)
{
    long long *p = v, t = 0;
    int i, j;
    for (i = 0; i < n; i++)
        for (j = 0; j < 3; j++)
            t = t * 3 + p[i * 3 + j];
    return t;
}
struct __attribute__((packed)) pk { char c; int x; short h; long long l; };
static long long packed(struct pk *p, int n)
{
    long long t = 0;
    int i;
    for (i = 0; i < n; i++)
        t += p[i].x + p[i].h * 7 + p[i].l;
    return t + p->x;
}

int n_flag(int a, int b)
{
    fill(a, b);
    return rd2(mem + (a & 7)) ^ rd2(mem + 64 + (b & 7));
}

int n_store(int a, int b)
{
    fill(a, b);
    wr2(out + (a & 7), b);
    wr2(out + 32 + (b & 3), a);
    return (int)mix(out, 64);
}

int n_loop(int a, int b)
{
    fill(a, b);
    return sum(mem + (a & 7), b & 15) + sum(mem + 16, (a ^ b) & 7);
}

int n_slow(int a, int b)
{
    fill(a, b);
    return shorts((char *)mem + (a & 3), b & 15);
}

int n_versions(int a, int b)
{
    fill(a, b);
    copy(out + (a & 7), mem + (b & 7), 20);
    copy(out + 200, mem + 100, (a & 15));
    return (int)mix(out, 300);
}

int n_nested(int a, int b)
{
    long long t;
    fill(a, b);
    t = nest(mem + (a & 7), b & 7) + nest(mem + 128, 2);
    return (int)(t ^ (t >> 32));
}

int n_packed(int a, int b)
{
    long long t;
    fill(a, b);
    t = packed((struct pk *)(mem + (a & 7)), 1 + (b & 7));
    return (int)(t ^ (t >> 32));
}

int n_proven(int a, int b)
{
    fill(a, b);
    return *(int *)(mem + 4 * (a & 31)) + *(short *)(mem + 2 * (b & 63)) + *(long long *)(mem + 8 * (a & 3) + 16) % 1000;
}

int main(void)
{
    return 0;
}
