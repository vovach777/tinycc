/* what C leaves undefined between tasks stops the program (argv[1]: which); 0: a race that
   PYGEN_SEED repeats */
#include <stdio.h>
#include <stdlib.h>
#include <threads.h>

static mtx_t a, b;
static int counter;
static int none(void *p) { return 0; }
static int lock_a(void *p) { mtx_lock(&a); return 0; }
static int unlock_a(void *p) { mtx_unlock(&a); return 0; }
static int cross(void *p)
{
    mtx_lock(&b);
    thrd_yield();
    mtx_lock(&a);
    return 0;
}
static int cmp(const void *x, const void *y) { mtx_lock(&a); mtx_unlock(&a); return 0; }
static int sorts(void *p) { int v[4] = { 0 }; qsort(v, 4, 4, cmp); return 0; }
static int count(void *p)
{
    for (int i = 0; i < 300; i++) {
        int x = counter;
        for (int k = 0; k < 70; k++)
            x += k == 0;
        counter = x;
    }
    return 0;
}

int main(int argc, char **argv)
{
    thrd_t t, u;
    mtx_init(&a, mtx_plain);
    mtx_init(&b, mtx_plain);
    switch (atoi(argv[1])) {
    case 0:
        thrd_create(&t, count, 0);
        thrd_create(&u, count, 0);
        thrd_join(t, 0);
        thrd_join(u, 0);
        printf("%d\n", counter);
        return 0;
    case 1:                                 /* deadlock */
        mtx_lock(&a);
        thrd_create(&t, cross, 0);
        thrd_yield();
        mtx_lock(&b);
        break;
    case 2: thrd_create(&t, none, 0); thrd_join(t, 0); mtx_lock(&a); mtx_lock(&a); break;
    case 3: mtx_lock(&a); thrd_create(&t, unlock_a, 0); thrd_join(t, 0); break;
    case 4: thrd_create(&t, none, 0); mtx_lock(malloc(16)); break;
    case 5: thrd_create(&t, lock_a, 0); thrd_join(t, 0); mtx_destroy(&a); break;
    case 6: thrd_create(&t, none, 0); thrd_join(t, 0); thrd_join(t, 0); break;
    case 7: mtx_lock(&a); thrd_create(&t, sorts, 0); thrd_join(t, 0); break;
    }
    puts("not reached");
    return 0;
}
