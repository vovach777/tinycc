/* fork out of a program with threads: the child has the one that called it, its waits work and do
   not disturb the parent's; waitpid lets the other threads run */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/wait.h>

static _Atomic int ticks, stop;
static int tick[2];

static void *ticker(void *a) { while (!stop) { usleep(2000); ticks++; } return 0; }

static void *reader(void *a)    /* waits for a pipe across all the forks */
{
    char c; long n = 0;
    while (read(tick[0], &c, 1) == 1) n += c;
    return (void *)n;
}

static void *half(void *a)
{
    char c = 0;
    read(*(int *)a, &c, 1);
    return (void *)(long)c;
}

static void *forker(void *a)
{
    long k = (long)a;
    int up[2], st, was;
    pipe(up);
    pid_t pid = fork();
    if (!pid) {
        was = ticks;
        usleep(30000);
        if (ticks != was) _exit(99);            /* the ticker is not here */
        void *r;                                /* threads of its own, waiting for a pipe */
        pthread_t t;
        int p[2];
        pipe(p);
        pthread_create(&t, 0, half, &p[0]);
        usleep(20000);
        write(p[1], "!", 1);
        pthread_join(t, &r);
        write(up[1], "0123456789" + k, 1);
        if (k == 1) pthread_exit(0);            /* the last thread: exit(0) */
        exit(r == (void *)'!' ? 20 + k : 98);
    }
    close(up[1]);
    char c = 0;
    was = ticks;
    read(up[0], &c, 1);
    waitpid(pid, &st, 0);
    if (ticks - was < 3) st = 97 << 8;          /* the parent's threads went on */
    close(up[0]);
    return (void *)(long)(c * 1000 + WEXITSTATUS(st));
}

int main(void)
{
    pthread_t t, r, f[4];
    void *v;
    int st;
    pipe(tick);
    pthread_create(&t, 0, ticker, 0);
    pthread_create(&r, 0, reader, 0);
    usleep(20000);
    for (long i = 0; i < 4; i++) pthread_create(&f[i], 0, forker, (void *)i);
    for (int i = 0; i < 4; i++) { pthread_join(f[i], &v); printf("%ld\n", (long)v); }
    fflush(stdout);
    pid_t pid = fork();                         /* main, and a program after it */
    if (!pid) { close(tick[0]); close(tick[1]); execv("/bin/sh", (char *[]){"sh", "-c", "i=0; while [ $i -lt 100000 ]; do i=$((i+1)); done; echo sh; exit 6", 0}); _exit(1); }
    wait(&st);
    printf("%d %d\n", WIFEXITED(st), WEXITSTATUS(st));
    write(tick[1], "ab", 2);
    close(tick[1]);
    pthread_join(r, &v);
    stop = 1;
    pthread_join(t, 0);
    printf("%ld\n", (long)v);
    fflush(stdout);
    stop = 0;                                   /* exec while the quantum's clock is running */
    pthread_create(&t, 0, ticker, 0);
    for (volatile int i = 0; i < 300000; i++);
    execv("/bin/sh", (char *[]){"sh", "-c", "i=0; while [ $i -lt 100000 ]; do i=$((i+1)); done; echo the end", 0});
    return 1;
}
