/* tasks that wait for each other through the system: nine pipes set free by a tenth call, two
   readers of one descriptor, a pipe filled up */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static char flag[] = "/tmp/pygen-pipes-XXXXXX", cmd[100];
static _Atomic long got;
static _Atomic int ticks, stop;

static void *gate(void *arg)
{
    FILE *f = popen(cmd, "r");
    int c = getc(f);
    pclose(f);
    return (void *)(long)c;
}

static void *half(void *arg)
{
    char b[100];
    long n, all = 0;
    while ((n = read(0, b, 1 + (long)arg)) > 0) {
        got += n;
        all += n;
    }
    return (void *)(long)(all > 0);
}

static void *clock_(void *arg) { while (!stop) { usleep(10000); ticks++; } return 0; }

int main(int argc, char **argv)
{
    pthread_t t[9], c;
    void *r;
    long all;
    pthread_create(&c, 0, clock_, 0);
    close(mkstemp(flag));
    snprintf(cmd, sizeof cmd, "while [ -e %s ]; do sleep .05; done; echo x", flag);
    for (int i = 0; i < 9; i++)
        pthread_create(&t[i], 0, gate, 0);
    usleep(200000);
    char rm[100];
    snprintf(rm, sizeof rm, "rm %s", flag);
    all = system(rm);
    for (int i = 0; i < 9; i++) {
        pthread_join(t[i], &r);
        all += (long)r;
    }
    printf("nine: %ld\n", all);
    for (long i = 0; i < 2; i++)
        pthread_create(&t[i], 0, half, (void *)i);
    pthread_join(t[0], 0);
    pthread_join(t[1], 0);
    printf("two readers: %ld\n", got);
    fflush(stdout);
    static char big[300000];
    memset(big, 'z', sizeof big);
    ticks = 0;
    all = write(1, big, sizeof big);        /* the other end is slow */
    stop = 1;
    pthread_join(c, 0);
    printf("\nwritten %ld, the clock went on: %d\n", all, ticks > 5);
    return 0;
}
