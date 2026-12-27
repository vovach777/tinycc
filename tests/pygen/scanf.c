/* scanf and its family from stdin, a file, a string and a va_list, against glibc */
#include <stdio.h>
#include <stdarg.h>
#include <string.h>

static int from_list(int what, FILE *f, const char *s, const char *fmt, ...)
{
    va_list ap;
    int r;
    va_start(ap, fmt);
    r = what == 0 ? vscanf(fmt, ap) : what == 1 ? vfscanf(f, fmt, ap) : vsscanf(s, fmt, ap);
    va_end(ap);
    return r;
}

int main(int argc, char **argv)
{
    int a = -1, b = -1, n = -1, r;
    unsigned x = 0;
    long l = 0;
    long long ll = 0;
    short h = 0;
    signed char hh = 0;
    double d = 0;
    float f = 0;
    char w[32] = "", c = 0, set[32] = "";
    FILE *fp;

    r = scanf("P%d %d %d", &a, &b, &n);
    printf("%d: %d %d %d, next %d\n", r, a, b, n, getchar());
    r = scanf("%lf %f %31s %c", &d, &f, w, &c);
    printf("%d: %g %g %s %c\n", r, d, f, w, c);
    r = scanf(" %x %ld %lld %hd %hhd %n", &x, &l, &ll, &h, &hh, &n);
    printf("%d: %x %ld %lld %d %d %d\n", r, x, l, ll, h, hh, n);
    r = scanf("%3d%d,%*d,%31[a-z]", &a, &b, set);
    printf("%d: %d %d %s\n", r, a, b, set);
    r = scanf("%d", &a);                        /* a word stands there: it stays */
    printf("%d: %d\n", r, a);
    r = from_list(0, 0, 0, "%31s %d", w, &a);
    printf("%d: %s %d\n", r, w, a);

    fp = fopen(argv[1], "w");
    fputs("1 2 3\n4 five\n", fp);
    fclose(fp);
    fp = fopen(argv[1], "r");
    for (n = 0; (r = fscanf(fp, "%d", &a)) == 1; n += a)
        ;
    printf("%d: sum %d\n", r, n);
    r = from_list(1, fp, 0, "%31s", w);
    printf("%d: %s\n", r, w);
    r = fscanf(fp, "%d", &a);
    printf("%d: eof %d\n", r, !!feof(fp));
    fclose(fp);
    remove(argv[1]);

    r = from_list(2, 0, "7:8.5:end", "%d:%lf:%31s", &a, &d, w);
    printf("%d: %d %g %s\n", r, a, d, w);

    r = scanf("%*s%d", &a);
    printf("%d: %d\n", r, a);
    for (n = 0; (r = scanf("%d", &a)) == 1; n += a)
        ;
    printf("%d: sum %d eof %d\n", r, n, !!feof(stdin));
    return 0;
}
