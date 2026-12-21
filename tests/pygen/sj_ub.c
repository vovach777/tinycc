/* stage 6: UB of ISO C 7.13 that pygen stops (tests/pygen/run.sh builds each CASE):
   1-3 setjmp in a context 7.13.1.1 does not allow — a compile error;
   4 longjmp into a function that has returned, 5 a jmp_buf no setjmp filled,
   6 setjmp called through a pointer — traps at run time. */
#include <stdio.h>
#include <setjmp.h>
jmp_buf b;
int g;
static int h(int x) { return x; }
static int set(void) { if (setjmp(b)) return 1; return 0; }
int main(void)
{
#if CASE == 1
    int rc = setjmp(b);         /* stored */
    return rc;
#elif CASE == 2
    return g + setjmp(b);       /* inside an expression */
#elif CASE == 3
    return h(setjmp(b) == 0);   /* passed on */
#elif CASE == 4
    set();
    printf("set returned\n");
    longjmp(b, 3);
#elif CASE == 5
    longjmp(b, 3);
#else
    int (*sj)(jmp_buf) = setjmp;
    return sj(b);
#endif
}
