/* scanf from a pipe that another task fills piece by piece: the reader waits, the writer runs */
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>

static int p[2];

static void *writer(void *arg)
{
    static const char *part[] = { "1", "2 3", "\n  -", "4 wo", "rd 5" };
    for (int i = 0; i < 5; i++) {
        usleep(3000);
        write(p[1], part[i], strlen(part[i]));
    }
    close(p[1]);
    return arg;
}

int main(void)
{
    pthread_t t;
    int a = 0, b = 0, c = 0, e = 0, r;
    char w[16] = "";
    FILE *f;
    pipe(p);
    f = fdopen(p[0], "r");
    pthread_create(&t, 0, writer, 0);
    r = fscanf(f, "%d %d %d", &a, &b, &c);
    printf("%d: %d %d %d\n", r, a, b, c);
    r = fscanf(f, "%15s%d", w, &e);
    printf("%d: %s %d\n", r, w, e);
    r = fscanf(f, "%d", &e);
    printf("%d\n", r);
    pthread_join(t, 0);
    return 0;
}
