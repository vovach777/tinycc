/* files of the archive under /__pyz__/: libpy/vfs.py, tools/pack_pyz.py */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
int main(void)
{
    char b[64];
    FILE *f = fopen("/__pyz__/data/text.txt", "r");
    int fd, n;
    if (!f)
        return 1;
    while (fgets(b, sizeof b, f))
        printf("[%.*s]", (int)strcspn(b, "\n"), b);
    fseek(f, 4, SEEK_SET);
    printf(" %c %ld\n", fgetc(f), ftell(f));
    fclose(f);
    fd = open("/__pyz__/data/../data/text.txt", O_RDONLY);
    n = (int)lseek(fd, 0, SEEK_END);
    lseek(fd, 4, SEEK_SET);
    memset(b, 0, sizeof b);
    printf("%d %d %.3s\n", n, (int)read(fd, b, 3), b);
    printf("%d %d\n", close(fd), close(fd));
    printf("%d\n", write(fd, b, 1) < 0);
    f = fopen("/__pyz__/data/text.txt", "w");
    printf("write %d %d\n", f != NULL, errno == EROFS);
    fd = open("/__pyz__/data/new", O_WRONLY | O_CREAT, 0644);
    printf("create %d %d\n", fd, errno == EROFS);
    f = fopen("/__pyz__/none", "r");
    printf("none %d %d\n", f != NULL, errno == ENOENT);
    f = fopen("/__pyz__x", "r");
    printf("outside %d\n", f != NULL);
    return 0;
}
