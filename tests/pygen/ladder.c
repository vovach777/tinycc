/* A ladder of early returns: one exit for all of them must not become one `else` inside
   another; Python takes 100 levels of indentation. */
#include <stdio.h>

static int calls, bad;
static int step(int k) { calls++; return k != bad; }

#define S1(k) if (!step(k)) return -(k);
#define S5(k) S1(k) S1(k + 1) S1(k + 2) S1(k + 3) S1(k + 4)
#define S25(k) S5(k) S5(k + 5) S5(k + 10) S5(k + 15) S5(k + 20)
#define S125(k) S25(k) S25(k + 25) S25(k + 50) S25(k + 75) S25(k + 100)

static int ladder(void) { S125(1) S125(126) return 1000; }

static int mirror(int *p)       /* the way on is in the `then` branch, a frame to give back */
{
    int a[4] = {1, 2, 3, 4}, r = -1;
#define T1 if (step(a[*p & 3] ? ++*p : 0)) {
#define T5 T1 T1 T1 T1 T1
#define T25 T5 T5 T5 T5 T5
    T25 T25 T25 T25 T25
    r = a[*p & 3];
#define E5 } } } } }
#define E25 E5 E5 E5 E5 E5
    E25 E25 E25 E25 E25
    return r;
}

int main(void)
{
    static const int at[] = {0, 1, 2, 125, 126, 250};
    for (int i = 0; i < 6; i++) {
        int n = 0, r;
        bad = at[i]; calls = 0;
        r = ladder();
        printf("%d: %d after %d", bad, r, calls);
        calls = 0;
        r = mirror(&n);
        printf(", %d after %d\n", r, calls);
    }
    return 0;
}
