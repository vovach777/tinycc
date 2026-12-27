/* Memory from an allocator is aligned (C11 7.22.3), and it stays so on the way through
   `void *`: a wrapper, a wrapper of the wrapper, a function that gives back its argument.
   -Walign must have nothing to say here but about the lines marked UNPROVEN, and must
   still say it about those.  main compares with gcc. */
#ifdef OWN
/* the program has a malloc of its own: what LibPy promises is not said of it */
static char pool[64] __attribute__((aligned(8)));
void *malloc(unsigned long n) { return pool + 4; }
int main(void) { long *p = malloc(8); return *p; }
#else
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <alloca.h>
#include <sys/mman.h>

struct S { long a; int b; struct S *next; };

static __attribute__((noinline)) void die(const char *s) { puts(s); exit(1); }
static __attribute__((noinline)) void *xmalloc(size_t n)
{
    void *p = malloc(n);
    if (!p && n)
        die("no memory");
    return p;
}
static __attribute__((noinline)) void *xzalloc(size_t n) { return memset(xmalloc(n), 0, n); }
static __attribute__((noinline)) void *xrealloc(void *p, size_t n)
{
    p = realloc(p, n);
    if (!p)
        die("no memory");
    return p;
}
static __attribute__((noinline)) void *xmemdup(const void *s, size_t n) { return memcpy(xmalloc(n), s, n); }
static __attribute__((noinline)) void *maybe(int n) { return n ? xmalloc(n) : NULL; }
static __attribute__((noinline)) void *same(int n, void *p) { return n ? p : same(1, p); }
/* tries again with less: calls itself */
static __attribute__((noinline)) void *stubborn(size_t n) { void *p = malloc(n); return p || !n ? p : stubborn(n / 2); }
/* a header in front of the block */
static __attribute__((noinline)) void *headed(size_t n) { size_t *h = malloc(n + sizeof *h); *h = n; return h + 1; }
static __attribute__((noinline)) char *bytes(size_t n) { return malloc(n); }
/* nothing known: from memory, through a pointer to a function */
static void *kept;
static void *(*volatile get)(size_t) = xmalloc;
static __attribute__((noinline)) void *arena(void) { return kept; }

static __attribute__((noinline)) long direct(void)
{
    struct S *s = malloc(sizeof *s), *z = calloc(2, sizeof *z);
    long r;
    s->a = 1; s->b = 2;
    s = realloc(s, 3 * sizeof *s);
    s[2].a = 3;
    r = s[0].a + s[0].b + s[2].a + z[1].a;
    free(s); free(z);
    return r;
}
static __attribute__((noinline)) long wrapped(void)
{
    struct S *s = xmalloc(sizeof *s), *z = xzalloc(sizeof *z), *d, *m;
    long r;
    s->a = 10; s->b = 20; s->next = z;
    s = xrealloc(s, 2 * sizeof *s);
    s[1].a = 30;
    d = xmemdup(s, 2 * sizeof *s);
    m = maybe(sizeof *m);
    m->a = d[1].a + d->b + z->a;
    r = m->a;
    if (maybe(0))
        r = -1;
    free(s); free(z); free(d); free(m);
    return r;
}
static __attribute__((noinline)) long through(void)
{
    struct S *s = same(0, xmalloc(sizeof *s)), *t = stubborn(sizeof *t), *h = headed(sizeof *h);
    long *l = (long *)bytes(16), r;
    s->a = 100; t->a = 200; h->a = 300; l[1] = 400;
    r = s->a + t->a + h->a + l[1] + ((size_t *)h)[-1];
    free(s); free(t); free((size_t *)h - 1); free(l);
    return r;
}
static __attribute__((noinline)) long others(int n)
{
    long *a = alloca(n * sizeof *a), *m, r;
    int *i = (int *)strdup("abcdefg");
    double *d = aligned_alloc(64, 128);
    void *v;
    a[n - 1] = 7;
    m = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    m[3] = 8;
    d[1] = 0.5;
    if (posix_memalign(&v, 256, 64) || (size_t)v % 256 || (size_t)d % 64)
        return -1;
    r = a[n - 1] + m[3] + i[1] + (long)(d[1] * 2);
    munmap(m, 4096); free(i); free(d); free(v);
    return r;
}
static __attribute__((noinline)) long unknown(void)
{
    struct S *s, *g;
    kept = malloc(sizeof *s);
    s = arena();                    /* UNPROVEN */
    g = get(sizeof *g);             /* UNPROVEN */
    s->a = 1000; g->a = 2000;
    return s->a + g->a;
}

int main(void)
{
    printf("%ld %ld %ld %ld %ld\n", direct(), wrapped(), through(), others(5), unknown());
    printf("%d %d\n", aligned_alloc(3, 8) == NULL, posix_memalign(&kept, 4, 8));
    return 0;
}
#endif
