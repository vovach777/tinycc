/* a noreturn call ends its block: the code after it is not generated, so without the
   `.noreturn` marker the block would seem to fall into the dispatch of the switch */
#include <stdio.h>
#include <stdlib.h>

static int quiet;

__attribute__((noreturn)) void die(int code);

int pick(int n)
{
    int pr;
    for (;;) {
        switch (n) {
        case 0: pr = 1; break;
        case 1: pr = 2; break;
        default:
            if (n > 5)
                die(7);
            pr = n;
        }
        if (pr > 1)
            break;
        n++;
    }
    return pr;
}

void die(int code)
{
    if (!quiet)
        exit(code);
}   /* returns when quiet: UB, C11 6.7.4p8 */

int main(int argc, char **argv)
{
    int n;
    quiet = argc > 1;
    for (n = 0; n < 6; n++)
        printf("%d ", pick(n));
    return pick(9);
}
