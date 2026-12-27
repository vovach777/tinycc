/* <regex.h> against glibc: every expression on every text, the errors, the flags */
#include <regex.h>
#include <stdio.h>
#include <string.h>

static const char *const ere[] = {
    "a|ab", "(a|ab)(c|bcd)(d*)", "^[a-z]+([0-9]+)$", "[[:digit:]]{2,3}", "(foo|bar)+", "a*b", "(a*)*", "(a*)+b",
    "((a)|b)*", "(ab|a)(bc)?", "x{0,2}y", "a{2}", "a{,2}b", "()", "a||b", "[]a]+", "[^]a]+", "[a-c-]+", "[[.a.]b]+",
    "[[=a=]]", "\\<foo", "bar\\>", "\\bb", "\\Bo", "\\w+", "\\W", "\\s\\S", "^", "$", "^$", "a.c", "(a)(b)(c)(d)(e)?",
    "(.)\\1", "([a-z]+) \\1", "\\$", "\\.", "a\\{", "}", "a)", "(a|b)*abb", "(^|[^a-z])foo($|[^a-z])", "[A-F]+", ".*", "",
    "(", "a{1", "a{1a}", "a{2,1}", "a{40000}", "[a", "[", "[[:foo:]]", "[z-a]", "[[.xx.]]", "*a", "a|*", "+", "\\", "(a)\\2", "^*", "(a)b|\\1", "((a)|b)\\2",
};
static const char *const bre[] = {
    "a\\{2,3\\}", "\\(a*\\)b\\1", "a\\|ab", "a\\+", "ab\\?", "*a", "\\(*a\\)", "^*", "a^b", "a$b", "\\(^a\\)", "\\(a$\\)", "(a)",
    "a+", "a{2}", "\\(ab\\)*\\1", "[0-9]*$", "\\(foo\\).*\\(bar\\)", "\\(a", "a\\)", "a\\{1", "a**", "\\(\\)", "\\n",
};
static const char *const text[] = {
    "", "a", "ab", "abcd", "abb", "foo123", "xx12345yy", "xfoobar foo", "aaab", "hello hello", "a\nb\nfoo", "a.c a$b a+ (a)", "]a-^*{}",
    "BAR FACE", "aabb", "foo bar",
};

static void all(const char *p, int flags)
{
    regex_t r;
    regmatch_t m[6];
    char e[80];
    int c = regcomp(&r, p, flags);
    printf("/%s/ %d", p, flags);
    if (c) {
        size_t n = regerror(c, &r, e, sizeof e);
        printf(": %d %s (%zu)\n", c, e, n);
        return;
    }
    printf(" groups %zu\n", r.re_nsub);
    for (int t = 0; t < (int)(sizeof text / sizeof *text); t++)
        for (int f = 0; f < 4; f += 3) {
            memset(m, 7, sizeof m);
            c = regexec(&r, text[t], 6, m, f);
            printf(" %d", c);
            for (int k = 0; !c && k < 6; k++) printf(",%d-%d", m[k].rm_so, m[k].rm_eo);
        }
    printf("\n");
    regfree(&r);
}

int main(void)
{
    static const int flags[] = { 0, REG_ICASE, REG_NEWLINE };
    regex_t a, b;
    regmatch_t m[2] = { { 4, 9 }, { 0, 0 } };
    char e[8];
    for (int f = 0; f < 3; f++) {
        for (int i = 0; i < (int)(sizeof ere / sizeof *ere); i++) all(ere[i], flags[f] | REG_EXTENDED);
        for (int i = 0; i < (int)(sizeof bre / sizeof *bre); i++) all(bre[i], flags[f]);
    }
    /* two at once; no groups; a part of a text; a message cut short */
    regcomp(&a, "b+", REG_EXTENDED);
    regcomp(&b, "(b)(c)", REG_EXTENDED | REG_NOSUB);
    printf("%d %d\n", regexec(&a, "abbc", 0, 0, 0), regexec(&b, "abbc", 0, 0, 0));
    printf("%d", regexec(&a, "bb..xxb bbbbbb", 2, m, REG_STARTEND));
    printf(" %d-%d %d\n", m[0].rm_so, m[0].rm_eo, m[1].rm_so);
    regfree(&a);
    printf("%d %d\n", regexec(&b, "ab", 0, 0, 0), regexec(&b, "bc", 0, 0, 0));
    regfree(&b);
    printf("%zu", regerror(REG_ECTYPE, 0, e, sizeof e));
    printf(" %s\n", e);
    return 0;
}
