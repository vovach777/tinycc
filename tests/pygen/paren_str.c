/* `char s[4] = ("abc")`: a string in parentheses is still the string */
#include <stdio.h>
#include <stddef.h>

struct S { long len; unsigned char d[9]; };
#define I(L) { .len = sizeof(L) - 1, .d = (L) }
struct G { int x; struct { struct S n1, n2; } ids; } g = { 1, { I("__name__"), I("__spec__") } };
struct G h = { .x = 2, .ids = { .n1 = I("one"), .n2 = I("two") } };
char a[] = ("abc");
char b[8] = (("de" "f"));
struct { char c[4]; int z; } p = { ("abc"), 7 };
char rows[][4] = { ("ab"), "cd", { ("ef") } };
wchar_t w[] = (L"wide");
const char *ptr = ("pointer"), *tail = ("pointer") + 5;
char one[2] = { ("xyz")[1], 'q' };
struct { char c[3]; int z; } flat = { ("xyz")[2], "k"[0], 'm', 5 };
int num = (3) + 4;

int main(void)
{
    char l[] = ("local"), m[6] = ("ab");
    const char *q = ("x") + 0;
    printf("%d %s %s %ld\n", g.x, g.ids.n1.d, g.ids.n2.d, g.ids.n2.len);
    printf("%d %s %s\n", h.x, h.ids.n1.d, h.ids.n2.d);
    printf("%s %d %s %d %s %d\n", a, (int)sizeof a, b, (int)sizeof b, p.c, p.z);
    printf("%s %s %s %d\n", rows[0], rows[1], rows[2], (int)sizeof rows);
    printf("%d %d %d\n", (int)(sizeof w / sizeof *w), (int)w[0], (int)w[4]);
    printf("%s %s %c%c %c%c%c %d %d\n", ptr, tail, one[0], one[1], flat.c[0], flat.c[1], flat.c[2], flat.z, num);
    printf("%s %d %s %d %s\n", l, (int)sizeof l, m, m[5], q);
    return 0;
}
