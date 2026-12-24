/* <pthread.h>, <semaphore.h>, thread-local objects on tasks (libpy/posix.py): the same output
   from gcc -pthread, and with any PYGEN_SEED */
#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define N 4
#define SHOW(x) printf("%s: %d\n", #x, x)
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER, rec = PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP;
static pthread_cond_t c = PTHREAD_COND_INITIALIZER;
static pthread_rwlock_t rw = PTHREAD_RWLOCK_INITIALIZER;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static pthread_barrier_t bar;
static pthread_spinlock_t spin;
static pthread_key_t key;
static sem_t empty, full;
static long sum, dropped, inits, serial, pairs[2];
static int ring[5], in, out;

static _Thread_local int tl = 5;
static __thread long zeros[300];
static __thread struct { char c; double d; int *p; } st = { 'x', 2.5, 0 };
extern _Thread_local int ext;
_Thread_local int ext = 9;

static void init(void) { for (int i = 0; i < 200; i++) inits++; pthread_key_create(&key, 0); }
static void drop(void *p) { pthread_mutex_lock(&m); dropped += *(long *)p; pthread_mutex_unlock(&m); free(p); }

static int *address(void) { return &tl; }

static void *locals(void *arg)
{
    long id = (long)arg, r = 0;
    int *mine = address();
    st.p = mine;
    for (int i = 0; i < 300; i++) {
        zeros[i] += id * i;
        tl += id;
        *mine += 1;
        ext ^= i;
        if (i % 64 == 0)
            sched_yield();
    }
    for (int i = 0; i < 300; i++)
        r += zeros[i];
    pthread_barrier_wait(&bar);
    if (st.p != address() || st.d != 2.5 || st.c != 'x')
        abort();
    return (void *)(r * 10000 + tl + ext);
}

static void *adder(void *arg)
{
    long *own = malloc(sizeof *own);
    pthread_once(&once, init);
    *own = (long)arg;
    pthread_setspecific(key, own);
    for (int i = 0; i < 400; i++) {
        pthread_mutex_lock(&m);
        long s = sum;
        for (int k = 0; k < 66; k++)
            s += k == 1;
        sum = s;
        pthread_mutex_unlock(&m);
        pthread_spin_lock(&spin);
        serial++;
        pthread_spin_unlock(&spin);
    }
    if (pthread_getspecific(key) != own)
        abort();
    return arg;
}

static void *reader(void *arg)
{
    long bad = 0;
    for (int i = 0; i < 100; i++) {
        pthread_rwlock_rdlock(&rw);
        long a = pairs[0];
        for (int k = 0; k < 70; k++)
            a += 0;
        bad += a != pairs[1];
        pthread_rwlock_unlock(&rw);
    }
    return (void *)bad;
}

static void *writer(void *arg)
{
    for (int i = 0; i < 100; i++) {
        pthread_rwlock_wrlock(&rw);
        pairs[0]++;
        for (int k = 0; k < 70; k++)
            if (k == 69)
                pairs[1]++;
        pthread_rwlock_unlock(&rw);
    }
    pthread_exit((void *)0L);
}

static void *producer(void *arg)
{
    for (int i = 1; i <= 100; i++) {
        sem_wait(&empty);
        ring[in] = i;
        in = (in + 1) % 5;
        sem_post(&full);
    }
    return 0;
}

static void *consumer(void *arg)
{
    long s = 0;
    for (int i = 1; i <= 100; i++) {
        sem_wait(&full);
        s = s * 3 % 1000003 + ring[out];
        out = (out + 1) % 5;
        sem_post(&empty);
    }
    return (void *)s;
}

static void *naps(void *arg)
{
    struct timespec t = { 0, 40000000 };
    usleep(20000);
    nanosleep(&t, 0);
    return 0;
}

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

static void after(struct timespec *t, clockid_t clock, long ns)
{
    clock_gettime(clock, t);
    t->tv_nsec += ns;
    t->tv_sec += t->tv_nsec / 1000000000;
    t->tv_nsec %= 1000000000;
}

static void *late(void *arg) { usleep(30000); printf("after main\n"); return 0; }

int main(void)
{
    pthread_t t[2 * N];
    void *r;
    pthread_attr_t at;
    pthread_mutexattr_t ma;
    pthread_condattr_t ca;
    pthread_mutex_t chk;
    pthread_cond_t mono;
    struct timespec ts;
    int v;

    pthread_barrier_init(&bar, 0, N);
    pthread_spin_init(&spin, PTHREAD_PROCESS_PRIVATE);
    tl = 77;
    for (long i = 0; i < N; i++)
        pthread_create(&t[i], 0, locals, (void *)i);
    for (int i = 0; i < N; i++) {
        pthread_join(t[i], &r);
        printf("%ld ", (long)r);
    }
    printf("main %d %d %ld\n", tl, ext, zeros[299]);

    for (long i = 0; i < N; i++)
        pthread_create(&t[i], 0, adder, (void *)i);
    for (int i = 0; i < N; i++)
        pthread_join(t[i], 0);
    printf("%ld %ld %ld\n", sum, serial, inits);

    for (long i = 0; i < N; i++)
        pthread_create(&t[i], 0, i < N - 1 ? reader : writer, 0);
    for (int i = 0; i < N; i++) {
        pthread_join(t[i], &r);
        printf("%ld ", (long)r);
    }
    printf("%ld %ld\n", pairs[0], pairs[1]);

    sem_init(&empty, 0, 5);
    sem_init(&full, 0, 0);
    pthread_create(&t[0], 0, producer, 0);
    pthread_create(&t[1], 0, consumer, 0);
    pthread_join(t[0], 0);
    pthread_join(t[1], &r);
    sem_getvalue(&empty, &v);
    errno = 0;
    printf("%ld %d\n", (long)r, v);
    SHOW(sem_trywait(&full)); SHOW(errno == EAGAIN);
    after(&ts, CLOCK_REALTIME, 2000000);
    v = sem_timedwait(&full, &ts);
    printf("%d %d\n", v, errno == ETIMEDOUT);

    double t0 = now();                      /* the naps go on side by side */
    for (int i = 0; i < 2 * N; i++)
        pthread_create(&t[i], 0, naps, 0);
    for (int i = 0; i < 2 * N; i++)
        pthread_join(t[i], 0);
    t0 = now() - t0;
    printf("%d %d\n", t0 >= 0.06, t0 < 0.4);

    SHOW(pthread_mutex_lock(&rec)); SHOW(pthread_mutex_lock(&rec));
    SHOW(pthread_mutex_unlock(&rec)); SHOW(pthread_mutex_unlock(&rec));
    SHOW(pthread_mutex_unlock(&rec) == EPERM);
    pthread_mutexattr_init(&ma);
    pthread_mutexattr_settype(&ma, PTHREAD_MUTEX_ERRORCHECK);
    pthread_mutex_init(&chk, &ma);
    SHOW(pthread_mutex_unlock(&chk) == EPERM); SHOW(pthread_mutex_lock(&chk));
    SHOW(pthread_mutex_lock(&chk) == EDEADLK); SHOW(pthread_mutex_trylock(&chk) == EBUSY);
    SHOW(pthread_mutex_unlock(&chk));
    pthread_condattr_init(&ca);
    pthread_condattr_setclock(&ca, CLOCK_MONOTONIC);
    pthread_cond_init(&mono, &ca);
    pthread_mutex_lock(&m);
    after(&ts, CLOCK_MONOTONIC, 3000000);
    printf("%d ", pthread_cond_timedwait(&mono, &m, &ts) == ETIMEDOUT);
    after(&ts, CLOCK_REALTIME, 3000000);
    printf("%d\n", pthread_cond_timedwait(&c, &m, &ts) == ETIMEDOUT);
    pthread_mutex_unlock(&m);
    SHOW(pthread_rwlock_rdlock(&rw)); SHOW(pthread_rwlock_trywrlock(&rw) == EBUSY);
    SHOW(pthread_rwlock_unlock(&rw));
    pthread_key_delete(key);
    pthread_key_create(&key, drop);
    for (long i = 1; i < N; i++)
        pthread_create(&t[i], 0, adder, (void *)i);
    for (int i = 1; i < N; i++)
        pthread_join(t[i], 0);
    printf("dropped %ld\n", dropped);
    pthread_cond_destroy(&mono);
    pthread_mutex_destroy(&chk);
    pthread_barrier_destroy(&bar);
    sem_destroy(&full);

    pthread_attr_init(&at);
    pthread_attr_setdetachstate(&at, PTHREAD_CREATE_DETACHED);
    pthread_create(&t[0], &at, late, 0);
    fflush(stdout);
    pthread_exit(0);                        /* the others go on */
}
