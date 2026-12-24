/* files that cannot be written: EOF and errno, not an exception; names that are not ASCII */
#include <stdio.h>
#include <errno.h>
#include <unistd.h>
#include <fcntl.h>

int main(int argc, char **argv)
{
    static const char name[] = "\320\261\320\260\320\267\320\260.tmp";
    FILE *f = fopen("/dev/full", "w");
    int r = fputs("hello", f) >= 0, fd;
    char b[4] = "";
    errno = 0;
    printf("%d %d", r, fflush(f)); printf(" %d\n", errno == 28);
    fputs("x", f); errno = 0;
    printf("%d", fclose(f)); printf(" %d\n", errno == 28);
    f = fopen(name, "w"); fputs("yes", f); printf("%d\n", fclose(f));
    fd = open(name, O_RDONLY); printf("%d", fd >= 0);
    printf(" %d %s", (int)read(fd, b, 3), b); close(fd);
    printf(" %d", unlink(name)); printf(" %d\n", open(name, O_RDONLY));
    /* stdout itself: run.sh gives it a full disk with an argument */
    if (argc > 1) {
        int a = printf("lost\n") >= 0, c = fflush(stdout), e = errno == 28, d = ferror(stdout) != 0;
        clearerr(stdout);
        int p = puts("more") >= 0, q = fclose(stdout);
        fprintf(stderr, "%d %d %d %d %d %d\n", a, c, e, d, p, q);
        return 3;
    }
    return 0;
}
