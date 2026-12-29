/* A million getenv/strerror/strsignal calls must not grow the host's scratch arena:
   all three return static or cached memory that the program never frees.
   Run with HOME=/home/test PATH=/usr/bin. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
char *strsignal(int);
int main(int argc, char **argv)
{
    long n = argc > 1 ? atol(argv[1]) : 1000000;
    unsigned long h = 0;
    long i;
    char *home = getenv("HOME");
    if (!home || strcmp(home, "/home/test") != 0) {
        printf("HOME bad: %s\n", home ? home : "(null)");
        return 2;
    }
    if (strcmp(strsignal(2), "Interrupt") != 0) {
        printf("strsignal bad: %s\n", strsignal(2));
        return 3;
    }
    if (!strerror(2) || !strerror(2)[0]) {
        puts("strerror bad");
        return 4;
    }
    for (i = 0; i < n; i++) {
        char *e = getenv(i & 1 ? "PATH" : "HOME");
        char *s = strerror((int)(i % 133) + 1);
        char *g = strsignal((int)(i % 16));
        if (e) h = h * 131 + (unsigned char)e[0];
        if (s) h = h * 131 + (unsigned char)s[0];
        if (g) h = h * 131 + (unsigned char)g[0];
    }
    printf("ok %lu\n", h);
    return 0;
}
