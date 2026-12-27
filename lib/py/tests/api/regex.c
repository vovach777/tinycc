#include <regex.h>
#include <stddef.h>
_Static_assert(sizeof(regex_t) == 64 && offsetof(regex_t, re_nsub) == 48, "regex_t: posix.py regcomp");
_Static_assert(sizeof(regmatch_t) == 8 && offsetof(regmatch_t, rm_so) == 0 && offsetof(regmatch_t, rm_eo) == 4, "regmatch_t: posix.py regexec");
_Static_assert(REG_EXTENDED == 1 && REG_ICASE == 2 && REG_NEWLINE == 4 && REG_NOSUB == 8 && REG_NOTBOL == 1 && REG_NOTEOL == 2 && REG_NOMATCH == 1, "flags: regex.py");
void api_regex(void) {
    int (*p_regcomp)(regex_t *restrict, const char *restrict, int) = regcomp;
    int (*p_regexec)(const regex_t *restrict, const char *restrict, size_t, regmatch_t *restrict, int) = regexec;
    size_t (*p_regerror)(int, const regex_t *restrict, char *restrict, size_t) = regerror;
    void (*p_regfree)(regex_t *) = regfree;
    (void)p_regcomp; (void)p_regexec; (void)p_regerror; (void)p_regfree;
}
