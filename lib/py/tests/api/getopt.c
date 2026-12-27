#include <getopt.h>
#include <stddef.h>
_Static_assert(sizeof(struct option) == 32 && offsetof(struct option, name) == 0 && offsetof(struct option, has_arg) == 8 && offsetof(struct option, flag) == 16 && offsetof(struct option, val) == 24, "struct option: posix.py _Options.long");
_Static_assert(no_argument == 0 && required_argument == 1 && optional_argument == 2, "has_arg");
void api_getopt(void) {
    int (*p_getopt)(int, char *const *, const char *) = getopt;
    int (*p_getopt_long)(int, char *const *, const char *, const struct option *, int *) = getopt_long;
    int (*p_getopt_long_only)(int, char *const *, const char *, const struct option *, int *) = getopt_long_only;
    char **a = &optarg;
    int *i = &optind, *e = &opterr, *o = &optopt;
    (void)p_getopt; (void)p_getopt_long; (void)p_getopt_long_only; (void)a; (void)i; (void)e; (void)o;
}
