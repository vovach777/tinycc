#include <stdio.h>
#include <stddef.h>
#include <stdalign.h>

#ifdef __TINYC__
typedef int int_u __attribute__((packed));
typedef long long ll_u __attribute__((packed));
typedef double dbl_u __attribute__((packed));
typedef float flt_u __attribute__((packed));
#else
typedef int __attribute__((aligned(1))) int_u;
typedef long long __attribute__((aligned(1))) ll_u;
typedef double __attribute__((aligned(1))) dbl_u;
typedef float __attribute__((aligned(1))) flt_u;
#endif

#pragma pack(push, 1)
struct P1 {
    char a;
    int b;
    long long c;
    double d;
    float f;
    void *ptr;
    int arr[3];
};
#pragma pack(pop)

#pragma pack(push, 2)
struct P2 {
    char a;
    unsigned short u16;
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

struct NormFP {
    char a;
    int __attribute__((packed)) b;
    int c;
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
    int sentinel = 99;
    struct P1 p1 = { 'A', 100, 10000000000LL, 3.25, -1.5f, &sentinel, { 10, 20, 30 } };
    struct P2 p2 = { 'B', 65000, -42, -9876543210LL };
    struct P4 p4 = { 7, 1234567890123LL };
    struct AttrP ap = { 'C', 777 };
    struct NormFP nfp = { 'N', -12345, 67890 };
    struct Outer o = { 'D', { 11, 22 } };
    int norm = 555;
    unsigned char raw[16];
    int i;

    for (i = 0; i < 16; i++)
        raw[i] = 0;

    printf("align: %d %d %d %d %d %d %d %d\n",
           (int)alignof(int), (int)_Alignof(int_u), (int)_Alignof(ll_u),
           (int)_Alignof(struct P1), (int)_Alignof(struct P2),
           (int)_Alignof(struct P4), (int)__alignof__(p2.u16), (int)__alignof__(p2.b));

    /* pack(1) -> int_u *, dbl_u *, flt_u *, array decay, void *, compound ops */
    {
        int_u *pb = &p1.b;
        int_u *pa = p1.arr;
        dbl_u *pd = &p1.d;
        flt_u *pf = &p1.f;
        void *vp = &p1.b;
        int_u *fn = &norm;
        *pb = 0x1234567;
        (*pb)++;
        ++(*pb);
        p1.c += 5;
        pa[1] = 200;
        pa[2] += 10;
        *pd += 0.5;
        *pf -= 0.25f;
        printf("p1: %c %d %lld %.2f %.2f ptr=%d sum=%d vp=%d fn=%d\n",
               p1.a, *pb, p1.c, *pd, (double)*pf, *(int *)p1.ptr,
               sum_u(pa, 3), (vp == (void *)&p1.b), *fn);
    }

    /* pack(2) -> unsigned short * NOT tainted, int -> int_u * / __unaligned */
    {
        unsigned short *pu16 = &p2.u16;
        int_u *p2b = &p2.b;
        int_u *p2u = &p2.b;
        *pu16 += 100;
        *p2b = -424242;
        printf("p2: %c %u %d %d %lld\n", p2.a, (unsigned)*pu16, *p2b, *p2u, p2.c);
    }

    /* pack(4) -> int * NOT tainted, long long -> ll_u * */
    {
        int *p4a = &p4.a;
        ll_u *p4b = &p4.b;
        *p4a += 10;
        *p4b = 9876543210123LL;
        printf("p4: %d %lld\n", *p4a, *p4b);
    }

    /* packed struct with explicitly aligned(4) field -> normal int * */
    {
        int *ab = &ap.b;
        *ab += 23;
        printf("ap: %c %d\n", ap.a, *ab);
    }

    /* normal struct with single packed field + normal field */
    {
        int_u *nb = &nfp.b;
        int *nc = &nfp.c;
        *nb -= 5;
        *nc += 10;
        printf("nfp: %c %d %d\n", nfp.a, *nb, *nc);
    }

    /* __unaligned keyword, raw buffer, nested struct whole-copy, ternary, ralign_merge */
#ifdef __TINYC__
    {
        int __unaligned *u = &p1.b;
        int __unaligned *t1 = (p1.a == 'A') ? &p1.b : &norm;
        int __unaligned *t2 = (p1.a == 'Z') ? &norm : &p1.b;
        struct Inner __unaligned *pin = &o.in;
        struct Inner copy = *pin;
        __unaligned int_u *merged = &p1.b;
        *u += 1;
        copy.x = 111;
        copy.y = 222;
        *pin = copy;
        *(int __unaligned *)(raw + 1) = 0x04030201;
        ((struct Inner __unaligned *)(raw + 5))->x = 333;
        ((struct Inner __unaligned *)(raw + 5))->y = 444;
        {
            const int __unaligned *cu = u;
            int __unaligned *nc = (int __unaligned *)cu;
            void *vp2 = nc;
            int __unaligned *from_vp = vp2;
            printf("kw: %d %d %d %d %d %d %x %d %d %d\n",
                   *u, *t1, *t2, *merged, pin->x, pin->y,
                   (unsigned)*(int __unaligned *)(raw + 1),
                   ((struct Inner __unaligned *)(raw + 5))->x,
                   ((struct Inner __unaligned *)(raw + 5))->y,
                   *from_vp);
        }
    }
#else
    {
        int_u *u = &p1.b;
        int_u *t1 = (p1.a == 'A') ? (int_u *)&p1.b : &norm;
        int_u *t2 = (p1.a == 'Z') ? &norm : (int_u *)&p1.b;
        struct Inner copy = o.in;
        *u += 1;
        copy.x = 111;
        copy.y = 222;
        o.in = copy;
        *(int_u *)(raw + 1) = 0x04030201;
        *(int_u *)(raw + 5) = 333;
        *(int_u *)(raw + 9) = 444;
        printf("kw: %d %d %d %d %d %d %x %d %d %d\n",
               *u, *t1, *t2, *u, o.in.x, o.in.y,
               (unsigned)*(int_u *)(raw + 1),
               *(int_u *)(raw + 5), *(int_u *)(raw + 9), *u);
    }
#endif

    return 0;
}
