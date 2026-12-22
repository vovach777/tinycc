/* a call in a branch that is not compiled, while values of the live code are in registers
   (found by Lua: luaM_newvectorchecked) */
#include <stdio.h>
#include <stdlib.h>
struct S { int *code; int n; double d; };
_Noreturn void toobig(void) { exit(9); }
int side(int x) { return x * 3; }
double fside(double x) { return x * 0.5; }
#define CHECK(n, e) \
    ((sizeof(n) >= sizeof(size_t) && (size_t)(n) + 1 > (size_t)-1 / (e) ? toobig() : (void)0))
static void f(struct S *s, int n)
{
    s->code = (CHECK(n, 4), (int *)malloc(n * 4));
    s->n = n;
}
static int g(int a, int b)
{
    return (a + b) * (0 ? side(a) : side(b)) + (1 ? side(a - b) : side(a) + side(b));
}
static double h(struct S *s, double x)
{
    s->d = x + (0 && side(1) ? fside(x) : fside(x + 1));
    return s->d * (sizeof(int) == 8 ? fside(s->d) : 2.0);
}
static int k(int a, int *p)
{
    p[a] = (1 || side(a)) + side(p[a - 1]);
    return p[a] + (0 ? (side(1), side(2)) : a);
}
int main(void)
{
    struct S s;
    int p[3] = {1, 2, 3};
    f(&s, 5);
    s.code[4] = 7;
    printf("%d %d\n", s.n, s.code[4]);
    printf("%d %d\n", g(5, 2), g(-1, 9));
    printf("%g\n", h(&s, 3.0));
    printf("%d\n", k(1, p));
    printf("%d\n", p[1]);
    return 0;
}
