/* getopt, getopt_long, getopt_long_only on random command lines, against glibc: what is returned,
   the variables, the order argv is left in, the messages */
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <getopt.h>

static unsigned seed = 1;
static int rnd(int n) { seed = seed * 1103515245u + 12345; return (seed >> 16) % n; }

static const char *const word[] = {
    "-a", "-v", "-n", "5", "-n3", "-b", "-bq", "-av", "-an", "x", "y", "-", "--", "-q", "-vb", "-aq", "-:", "",
    "--verbose", "--verb", "--ver", "--v", "--version", "--count", "--count=7", "--coun=", "--color", "--color=red",
    "--colo", "--quiet", "--quiet=1", "--no", "--nothing", "-count", "-color=x", "-ver", "-quiet", "--a", "-x", "-\303\251",
};
static const char *const spec[] = { "ab:n:v", "ab::n:v", ":ab:n:v", "+ab:n:v", "-ab:n:v", "+:av", "", "-:n::" };
static int quiet, *where = &optind;             /* an address in the data of the program */

int main(void)
{
    static const struct option lo[] = {
        { "verbose", no_argument, 0, 'v' }, { "version", no_argument, 0, 'V' }, { "count", required_argument, 0, 'n' },
        { "color", optional_argument, 0, 1000 }, { "colour", optional_argument, 0, 1000 },
        { "quiet", no_argument, &quiet, 7 }, { 0, 0, 0, 0 } };
    char text[12][16], *v[13];
    printf("%d %d %d %d\n", optarg == 0, optind, opterr, optopt);
    for (int t = 0; t < 6000; t++) {
        int c = 1 + rnd(8), how = t % 3, r, n = 0, ix;
        const char *s = spec[rnd(sizeof spec / sizeof *spec)];
        strcpy(text[0], "prog");
        for (int i = 0; i < c; i++) {
            if (i) strcpy(text[i], word[rnd(sizeof word / sizeof *word)]);
            v[i] = text[i];
        }
        v[c] = 0;
        *where = 0;
        quiet = 0;
        opterr = rnd(4) != 0;
        printf("%d %d \"%s\":", t, how, s);
        do {
            ix = -1;
            r = how == 0 ? getopt(c, v, s) : how == 1 ? getopt_long(c, v, s, lo, &ix)
                : getopt_long_only(c, v, s, lo, rnd(2) ? &ix : 0);
            printf(" %d,%s,%d,%d,%d,%d", r, optarg ? optarg : "(0)", optind, optopt, ix, quiet);
        } while (r != -1 && ++n < 40);
        for (int i = 0; i < c; i++) printf(" [%s]", v[i]);
        printf("\n");
        fflush(stdout);
    }
    return 0;
}
