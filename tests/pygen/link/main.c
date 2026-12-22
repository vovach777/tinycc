/* several object files and a library: docs/PYGEN.md, section 3 */
#include <stdio.h>
extern int counter;
extern const char *name;
extern int (*op)(int);
int add(int), mul(int);
static int help(int x) { return x + 1; }        /* a static of the same name in every file */
int main(void)
{
    int a = add(5), b = mul(5), c = op(7);
    printf("%s %d %d %d %d\n", name, a, b, c, help(1));
    printf("%d\n", counter);
    return 0;
}
