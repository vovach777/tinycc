/* files that cannot be written: EOF and errno, not an exception; names that are not ASCII */
#include <stdio.h>
#include <errno.h>
#include <unistd.h>
#include <fcntl.h>

int main(void)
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
    return 0;
}
