/* A wait whose time is up is over at once: a signal, a post or an unlock that comes before the
   thread has run again belongs to somebody else. */
#include <stdio.h>
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <semaphore.h>

static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER, busy = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t c = PTHREAD_COND_INITIALIZER, never = PTHREAD_COND_INITIALIZER;
static sem_t s, nobody;
static struct timespec at;
static int early, lost, stuck;

static struct timespec in(int ms)
{
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    t.tv_nsec += ms * 1000000L;
    if (t.tv_nsec >= 1000000000) t.tv_sec++, t.tv_nsec -= 1000000000;
    return t;
}

static void *giver(void *p)     /* wakes at the same moment as the takers, and before them */
{
    pthread_mutex_lock(&busy);
    sem_timedwait(&nobody, &at);
    pthread_mutex_lock(&m);
    pthread_cond_signal(&c);
    pthread_mutex_unlock(&m);
    sem_post(&s);
    pthread_mutex_unlock(&busy);
    return 0;
}

static void *on_cond(void *p)
{
    pthread_mutex_lock(&m);
    pthread_cond_timedwait(&c, &m, &at);
    struct timespec t = in(20);
    if (pthread_cond_timedwait(&never, &m, &t) != ETIMEDOUT) early++;
    pthread_mutex_unlock(&m);
    return 0;
}

static void *on_sem(void *p)
{
    if (sem_timedwait(&s, &at) == 0) sem_post(&s);
    struct timespec t = in(20);
    pthread_mutex_lock(&m);
    if (pthread_cond_timedwait(&never, &m, &t) != ETIMEDOUT) early++;
    pthread_mutex_unlock(&m);
    return 0;
}

static void *on_mutex(void *p)
{
    if (pthread_mutex_timedlock(&busy, &at) == 0) pthread_mutex_unlock(&busy);
    struct timespec t = in(20);
    pthread_mutex_lock(&m);
    if (pthread_cond_timedwait(&never, &m, &t) != ETIMEDOUT) early++;
    pthread_mutex_unlock(&m);
    return 0;
}

int main(void)
{
    void *(*f[])(void *) = {giver, on_cond, on_sem, on_mutex};
    sem_init(&s, 0, 0);
    sem_init(&nobody, 0, 0);
    for (int k = 0; k < 10; k++) {
        pthread_t t[4];
        at = in(15);
        for (int i = 0; i < 4; i++) pthread_create(&t[i], 0, f[i], 0);
        for (int i = 0; i < 4; i++) pthread_join(t[i], 0);
        if (sem_trywait(&s)) lost++;
        if (pthread_mutex_trylock(&busy)) stuck++;
        else pthread_mutex_unlock(&busy);
    }
    printf("woken by nobody %d, posts lost %d, locks stuck %d\n", early, lost, stuck);
    printf("%d %d %d\n", pthread_cond_destroy(&c), pthread_cond_destroy(&never), pthread_mutex_destroy(&m));
    return 0;
}
