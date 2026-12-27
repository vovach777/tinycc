/* A cast promises alignment, the promise is false, and the access is not where the cast is:
   the pointer leaves the function through a return, a parameter, memory.  gcc's
   -fsanitize=alignment looks at every access; so must ours.  main(argc): the way is
   argc - 1, `off` (volatile) makes the address crooked; built with -DOFF=0 the same
   program is right and nothing may trap. */
#ifndef OFF
# define OFF 1
#endif
struct S { long a; int b[2]; };
struct N { struct S *s; };
static char buf[64] __attribute__((aligned(8)));
static volatile int off = OFF;
static struct S *global;
static struct N node;
static struct S *table[2];

static __attribute__((noinline)) struct S *cast(char *p) { return (struct S *)p; }
static __attribute__((noinline)) long load(struct S *s) { return s->a; }
static __attribute__((noinline)) void store(struct S *s, long v) { s->a = v; }
static __attribute__((noinline)) int elem(struct S *s, int i) { return s->b[i]; }
static __attribute__((noinline)) struct S copy(struct S *s) { return *s; }
static __attribute__((noinline)) long loop(struct S *s, int n)
{
    long r = 0;
    int i;
    for (i = 0; i < n; i++)
        r += s->a + s->b[i & 1];
    return r;
}
static __attribute__((noinline)) long assumed(char *p)
{
    long *q = __builtin_assume_aligned(p, 8);
    return *q;
}
static __attribute__((noinline)) double dbl(double *d) { return *d; }

int main(int argc, char **argv)
{
    char *p = buf + 8 + off;
    struct S *s;
    int i;

    for (i = 0; i < 64; i++)
        buf[i] = 0;
    *p = 5;
    switch (argc - 1) {
    case 0: return cast(p)->a != 5;                             /* a return */
    case 1: return load((struct S *)p) != 5;                    /* a parameter */
    case 2: store((struct S *)p, 7); return *p != 7;            /* a store */
    case 3: global = (struct S *)p; return load(global) != 5;   /* a global */
    case 4: node.s = (struct S *)p; return node.s->a != 5;      /* a field */
    case 5: table[1] = (struct S *)p; return table[1]->a != 5;  /* an array */
    case 6: return elem((struct S *)p, 1) != 0;                 /* s->b[i]: 4 bytes */
    case 7: return copy((struct S *)p).a != 5;                  /* a structure copied */
    case 8: return loop((struct S *)p, 3) != 15;                /* in a loop */
    case 9: return assumed(p) != 5;                             /* a false assume */
    case 10: return dbl((double *)(p + 8)) != 0;                /* a double */
    case 11: s = (struct S *)p; return s == (struct S *)buf;    /* no access: no trap */
    }
    return 99;
}
