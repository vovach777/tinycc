/* locks in a program that makes no threads: no generators (pytask.ordinary) */
#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <threads.h>
#include <time.h>
#define SHOW(x) printf("%s: %d\n", #x, x)
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static _Thread_local int tl[3000] = { 1, 2 };
static int data[4] = { 1, 2, 3, 4 };
static void hello(void) { puts("once"); }
int main(int argc, char **argv)
{
    struct timespec t = { 0, 1000000 };
    int (*lock)(pthread_mutex_t *) = pthread_mutex_lock;
    sem_t s;
    mtx_t q;
    for (int i = 2; i < 3000; i++)
        tl[i] = 7;
    pthread_once(&once, hello);
    pthread_once(&once, hello);
    SHOW(pthread_mutex_lock(&m)); SHOW(pthread_mutex_trylock(&m) == EBUSY);
    SHOW(pthread_mutex_unlock(&m)); SHOW(lock(&m));
    pthread_mutex_unlock(&m);
    mtx_init(&q, mtx_plain);
    SHOW(mtx_lock(&q)); SHOW(mtx_unlock(&q)); SHOW(thrd_sleep(&t, 0));
    sem_init(&s, 0, 1);
    sem_wait(&s);
    clock_gettime(CLOCK_REALTIME, &t);
    printf("%d %d %d %d\n", sem_timedwait(&s, &t), data[0], data[3], tl[2999]);
    thrd_yield();
    if (argc > 1) {
        mtx_lock(&q);
        mtx_lock(&q);
    }
    fflush(stdout);
    pthread_exit(0);
}
