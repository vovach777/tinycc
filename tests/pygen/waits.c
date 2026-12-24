/* a task that waits for the system does not hold the others (libpy/tasks.py, helpers):
   (sleep .3; echo one; sleep .3; printf 'two\nthree') | waits */
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static _Atomic int stop, ticks;
static _Atomic unsigned long turns;
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

static void *clock_(void *arg) { while (!stop) { usleep(20000); ticks++; } return 0; }
static void *hog(void *arg) { while (!stop) turns++; return 0; }

static void *lines(void *arg)
{
    char b[64];
    int n = 0;
    while (fgets(b, sizeof b, stdin))
        n = n * 10 + (int)strlen(b);
    printf("stdin: %d, end %d\n", n, feof(stdin) != 0);
    return 0;
}

static void *child(void *arg)
{
    char b[8] = "";
    FILE *f = popen("sleep .2; echo hello; sleep .2; printf 'xyz tail'; exit 3", "r");
    int c = getc(f);
    ungetc(c, f);
    char *l = fgets(b, sizeof b, f);
    int n = (int)fread(b + 7, 1, 1, f), d = fgetc(f);
    b[strcspn(b, "\n")] = 0;
    printf("child: %c %s %d %c %c", c, l ? b : "?", n, b[7], d);
    n = 0;
    while (fgetc(f) != EOF)
        n++;
    printf(" %d %d", n, feof(f) != 0);
    printf(" %d\n", pclose(f) >> 8);
    return 0;
}

static void *big(void *arg)
{
    static char b[100000];
    unsigned long s = 0, all = 0;
    size_t n;
    FILE *f = popen("i=0; while [ $i -lt 40 ]; do head -c 10000 /dev/zero | tr '\\0' 'a'; i=$((i+1)); done", "r");
    while ((n = fread(b, 1, sizeof b, f)) > 0) {
        for (size_t i = 0; i < n; i += 100)
            s += b[i];
        all += n;
    }
    pclose(f);
    int (*by_pointer)(const char *) = system;
    int r = by_pointer("sleep .2; exit 5");
    printf("big: %lu %lu %d\n", all, s, r >> 8);
    return 0;
}

static void *stuck(void *arg) { char c; FILE *f = popen("sleep 5", "r"); c = getc(f); printf("never %d\n", c); return 0; }

/* more tasks wait than there are spare helpers, and only one more call sets them free */
static char flag[] = "/tmp/pygen-waits-XXXXXX", cmd[100];
static void *gate(void *arg)
{
    FILE *f = popen(cmd, "r");
    int c = getc(f);
    pclose(f);
    return (void *)(long)c;
}

static void crowd(void)
{
    pthread_t t[9];
    void *r;
    long all = 0;
    close(mkstemp(flag));
    snprintf(cmd, sizeof cmd, "while [ -e %s ]; do sleep .05; done; echo x", flag);
    for (int i = 0; i < 9; i++)
        pthread_create(&t[i], 0, gate, 0);
    usleep(200000);
    snprintf(cmd, sizeof cmd, "rm %s", flag);
    all = system(cmd);
    for (int i = 0; i < 9; i++) {
        pthread_join(t[i], &r);
        all += (long)r;
    }
    printf("crowd: %ld\n", all);
}

int main(int argc, char **argv)
{
    pthread_t c, h, t[3], s;
    if (argc > 1) {                         /* exit while a helper still waits: at once */
        pthread_create(&s, 0, stuck, 0);
        usleep(50000);
        printf("leaving\n");
        return 7;
    }
    void *(*f[3])(void *) = { child, big, lines };
    pthread_create(&c, 0, clock_, 0);
    double t0 = now();
    for (int i = 0; i < 3; i++) {
        pthread_create(&t[i], 0, f[i], 0);
        pthread_join(t[i], 0);              /* one after another: the output in order */
    }
    printf("the clock went on: %d\n", ticks > 20);
    pthread_create(&h, 0, hog, 0);
    unsigned long before = turns;
    int r = system("sleep .3");
    printf("the loop went on: %d %d\n", r, turns > before + 100);
    t0 = now();                             /* side by side */
    for (int i = 0; i < 3; i++)
        pthread_create(&t[i], 0, (void *(*)(void *))system, "sleep .3");
    for (int i = 0; i < 3; i++)
        pthread_join(t[i], 0);
    printf("together: %d\n", now() - t0 < 0.8);
    crowd();
    stop = 1;
    pthread_join(c, 0);
    pthread_join(h, 0);
    char x[4];
    errno = 0;
    r = (int)read(99, x, 1);
    printf("%d %d\n", r, errno == EBADF);
    printf("%d\n", (int)write(1, "", 0));
    return 0;
}
