#include <stdio.h>
#include <stddef.h>

typedef int __attribute__((aligned(1))) int_u;
typedef int __attribute__((aligned(2))) int_a2;
typedef long long __attribute__((aligned(4))) ll_a4;

#pragma pack(push, 1)
struct P1 {
    char a;
    int b;
    long long c;
    int arr[3];
};
#pragma pack(pop)

#pragma pack(push, 2)
struct P2 {
    char a;
    int b;
    long long c;
};
#pragma pack(pop)

#pragma pack(push, 4)
struct P4 {
    int a;
    long long b;
};
#pragma pack(pop)

struct __attribute__((packed)) AttrP {
    char a;
    int __attribute__((aligned(4))) b;
};

struct Inner {
    int x;
    int y;
};

#pragma pack(push, 1)
struct Outer {
    char c;
    struct Inner in;
};
#pragma pack(pop)

static int sum_u(int_u *p, int n)
{
    int i, s = 0;
    for (i = 0; i < n; i++)
        s += p[i];
    return s;
}

int main(void)
{
    struct P1 p1 = { 'A', 100, 10000000000LL, { 10, 20, 30 } };
    struct P2 p2 = { 'B', -42, -9876543210LL };
    struct P4 p4 = { 7, 1234567890123LL };
    struct AttrP ap = { 'C', 777 };
    struct Outer o = { 'D', { 11, 22 } };
    int norm = 555;
    unsigned char raw[16];
    int i;

    for (i = 0; i < 16; i++)
        raw[i] = 0;

    printf("align: %d %d %d\n", (int)_Alignof(int_u), (int)_Alignof(int_a2), (int)_Alignof(ll_a4));

    /* pack(1) -> int_u *, array decay, void *, normal -> int_u * */
    {
        int_u *pb = &p1.b;
        int_u *pa = p1.arr;
        void *vp = &p1.b;
        int_u *fn = &norm;
        *pb = 0x1234567;
        pa[1] = 200;
        printf("p1: %c %d %lld sum=%d vp=%d fn=%d\n",
               p1.a, *pb, p1.c, sum_u(pa, 3), (vp == (void *)&p1.b), *fn);
    }

    /* pack(2) -> int_a2 * and int_u * */
    {
        int_a2 *p2b = &p2.b;
        int_u *p2u = &p2.b;
        *p2b = -424242;
        printf("p2: %c %d %d %lld\n", p2.a, *p2b, *p2u, p2.c);
    }

    /* pack(4) -> ll_a4 * */
    {
        ll_a4 *p4b = &p4.b;
        *p4b = 9876543210123LL;
        printf("p4: %d %lld\n", p4.a, *p4b);
    }

    /* packed struct with explicitly aligned(4) field -> normal int * */
    {
        int *ab = &ap.b;
        *ab += 23;
        printf("ap: %c %d\n", ap.a, *ab);
    }

    /* __unaligned keyword, raw buffer access, nested struct, ralign_merge */
#ifdef __TINYC__
    {
        int __unaligned *u = &p1.b;
        struct Inner __unaligned *pin = &o.in;
        __unaligned int_a2 *merged = &p1.b;
        *u += 1;
        pin->x = 111;
        pin->y = 222;
        *(int __unaligned *)(raw + 1) = 0x04030201;
        printf("kw: %d %d %d %d %x\n",
               *u, *merged, pin->x, pin->y,
               (unsigned)*(int __unaligned *)(raw + 1));
    }
#else
    {
        int_u *u = &p1.b;
        *u += 1;
        o.in.x = 111;
        o.in.y = 222;
        *(int_u *)(raw + 1) = 0x04030201;
        printf("kw: %d %d %d %d %x\n",
               *u, *u, o.in.x, o.in.y,
               (unsigned)*(int_u *)(raw + 1));
    }
#endif

    return 0;
}
