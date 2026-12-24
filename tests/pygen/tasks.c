/* <threads.h>: tasks preempted at the compiler's points (tools/pytask.py, libpy/tasks.py);
   the same output from gcc -pthread, and with any PYGEN_SEED */
#include <errno.h>
#include <setjmp.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <threads.h>

static mtx_t m, rec, timed;
static cnd_t c;
static int turn, shared;
static atomic_int hits, late;
static atomic_ulong where[4];
static once_flag once = ONCE_FLAG_INIT;
static tss_t key;

static int cmp(const void *a, const void *b)
{
    int x = *(const int *)a, y = *(const int *)b, r = 0;
    for (int k = 0; k < x % 90; k++)        /* a generator, called by qsort */
        r += k & 1;
    return (x > y) - (x < y) + r * 0;
}

static unsigned mix(unsigned h, int i)
{
    unsigned b[8];
    for (int k = 0; k < 8; k++)
        b[k] = h ^ (unsigned)(k * i);
    return h * 31u + b[i & 7];
}

static unsigned fib(unsigned n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
static void first(void) { for (int i = 0; i < 1000; i++) shared++; }
static void drop(void *p) { hits += *(int *)p; free(p); }

/* yields nowhere */
static int work(void *arg)
{
    int id = (int)(long)arg, v[50];
    unsigned h = id * 1000003u;
    call_once(&once, first);
    int *own = malloc(sizeof *own);
    *own = 1000;
    tss_set(key, own);
    errno = id + 1;
    for (int i = 0; i < 6000; i++) {
        h = mix(h, i);
        hits++;
        where[id]++;
        if (i % 500 == 0) {
            mtx_lock(&m);
            int s = shared;
            for (int k = 0; k < 70; k++)
                s += k == 3;
            shared = s;
            mtx_unlock(&m);
        }
    }
    for (int i = 0; i < 50; i++)
        v[i] = (h >> (i % 20)) % 1000;
    qsort(v, 50, sizeof *v, cmp);
    for (int i = 1; i < 50; i++)
        if (v[i - 1] > v[i])
            abort();
    if (errno != id + 1 || tss_get(key) != own)
        abort();
    return h % 1000 + fib(12);
}

/* the memory grows while others are in the middle of a loop over it */
static int fill(void *arg)
{
    int *p = arg, r = 0;
    for (int n = 0; n < 8; n++)
        for (int i = 0; i < 4000; i++)
            p[i] = (p[i] * 3 + i + n) & 0xffffff;
    for (int i = 0; i < 4000; i++)
        r ^= p[i];
    return r;
}

static int grow(void *arg)
{
    unsigned long sum = 0;
    for (int i = 0; i < 20; i++) {
        size_t n = 500000 + i * 50000;
        char *p = malloc(n);
        memset(p, i, n);
        for (int k = 0; k < 200; k++)
            sum += p[k * 100];
        thrd_yield();
        if (i & 1)
            free(p);
    }
    return (int)(sum & 0xffff);
}

static int ping(void *arg)
{
    int me = (int)(long)arg;
    for (int i = 0; i < 5; i++) {
        mtx_lock(&m);
        while (turn != me)
            cnd_wait(&c, &m);
        printf("%s ", me ? "pong" : "ping");
        turn = !me;
        cnd_broadcast(&c);
        mtx_unlock(&m);
    }
    thrd_exit(me + 7);
}

static int jumps(void *arg)
{
    jmp_buf b;
    volatile int n = 0;
    if (setjmp(b) < 50) {
        for (int k = 0; k < 100; k++)
            hits++;
        n++;
        longjmp(b, n);
    }
    return n;
}

static int holds(void *arg)
{
    struct timespec t = { 0, 30000000 };
    mtx_lock(&timed);
    late = 1;
    thrd_sleep(&t, 0);
    mtx_unlock(&timed);
    return 0;
}

static void soon(struct timespec *t, long ns)
{
    timespec_get(t, TIME_UTC);
    t->tv_nsec += ns;
    if (t->tv_nsec >= 1000000000) {
        t->tv_nsec -= 1000000000;
        t->tv_sec++;
    }
}

int main(void)
{
    thrd_t t[4];
    int r;
    struct timespec ts;
    mtx_init(&m, mtx_plain);
    mtx_init(&rec, mtx_plain | mtx_recursive);
    mtx_init(&timed, mtx_timed);
    cnd_init(&c);
    tss_create(&key, drop);
    for (long i = 0; i < 4; i++)
        thrd_create(&t[i], work, (void *)i);
    while (!where[3])                       /* the others go on by themselves */
        ;
    for (int i = 0; i < 4; i++) {
        thrd_join(t[i], &r);
        printf("work %d: %d\n", i, r);
    }
    printf("shared %d hits %d\n", shared, atomic_load(&hits));

    thrd_create(&t[0], fill, calloc(4000, 4));
    thrd_create(&t[1], grow, 0);
    thrd_create(&t[2], fill, calloc(4000, 4));
    thrd_create(&t[3], jumps, 0);
    for (int i = 0; i < 4; i++) {
        thrd_join(t[i], &r);
        printf("%d\n", r);
    }
    for (long i = 0; i < 2; i++)
        thrd_create(&t[i], ping, (void *)i);
    thrd_join(t[0], &r);
    thrd_join(t[1], &turn);                 /* both have printed by now */
    printf("= %d %d\n", r, turn);

    printf("%d %d ", mtx_lock(&rec), mtx_trylock(&rec));
    printf("%d %d\n", mtx_unlock(&rec), mtx_unlock(&rec));
    thrd_create(&t[0], holds, 0);
    while (!late)
        thrd_yield();
    printf("%d ", mtx_trylock(&timed) == thrd_busy);
    soon(&ts, 1000000);
    printf("%d ", mtx_timedlock(&timed, &ts) == thrd_timedout);
    soon(&ts, 900000000);
    printf("%d ", mtx_timedlock(&timed, &ts) == thrd_success);
    soon(&ts, 1000000);
    printf("%d\n", cnd_timedwait(&c, &timed, &ts) == thrd_timedout);
    mtx_unlock(&timed);
    thrd_join(t[0], 0);
    printf("%d %d\n", thrd_equal(thrd_current(), thrd_current()), thrd_equal(t[0], thrd_current()));
    thrd_create(&t[0], fill, calloc(4000, 4));
    thrd_detach(t[0]);
    mtx_destroy(&m);
    cnd_destroy(&c);
    return 3;                               /* the detached task dies with the program */
}
