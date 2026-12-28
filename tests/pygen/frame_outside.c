/* An address outside of its array, in another object of the frame: UB, but tables numbered from 9 are written so.
   Either the program is refused or it does what it does elsewhere; silent rubbish is the one wrong answer. */
#include <stdio.h>

static void fill(int *p, int n, int v) { for (int i = 0; i < n; i++) p[i] = v + i; }

int main(int c, char **v)
{
    int b[40];
    long x = c, y = x * 3, z = y + x, w = z * y;    /* not in memory: room between the arrays */
    int a[4], s = 0;
    int *p = b - 9;
    fill(b, 40, 10);
    fill(a, 4, 1);
    for (int i = 9; i < 49; i++) s += p[i];
    printf("%d %d\n", s, (int)(w + z + y));
    return 0;
}
