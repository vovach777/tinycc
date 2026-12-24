/* thread-local objects have addresses of their own (tccelf.c: .tbss takes room in the image) */
#include <stdio.h>
static _Thread_local int zeros[5000];
static _Thread_local int first = 5;
static int data[4] = { 1, 2, 3, 4 };
static int plain[5000];
int main(void)
{
    int s = 0;
    for (int i = 0; i < 5000; i++)
        zeros[i] = 7;
    for (int i = 0; i < 5000; i++)
        s += plain[i];
    printf("%d %d %d %d\n", data[0], data[3], s, first);
    return 0;
}
