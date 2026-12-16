#include <stdio.h>
#include <stddef.h>
#include <stdlib.h>

#pragma pack(push, 1)
struct PackBasic {
    char a;
    int b;
    char c;
    long long d;
    double e;
    void *p;
};

struct PackFieldAlign {
    char a;
    int b __attribute__((aligned(4)));
    char c;
    long long d __attribute__((aligned(8)));
    char e;
    double f __attribute__((aligned(16)));
    _Alignas(8) short g;
};
#pragma pack(pop)

#pragma pack(push, 2)
struct Pack2Mixed {
    char a;
    int b;
    char c;
    long long d __attribute__((aligned(8)));
    short e;
};
#pragma pack(pop)

struct AttrPackedWithFieldAlign {
    char a;
    int b __attribute__((aligned(4)));
    char c;
    long long d __attribute__((aligned(8)));
    char e;
} __attribute__((packed));

struct NormalWithFieldPacked {
    char a;
    int b __attribute__((packed));
    char c;
    long long d __attribute__((packed));
    char e;
    int f __attribute__((aligned(16)));
};

struct InnerPacked {
    char tag;
    int val;
} __attribute__((packed));

struct OuterNormal {
    char head;
    struct InnerPacked in;
    long long tail __attribute__((aligned(16)));
};

#pragma pack(push, 1)
struct OuterPacked {
    char head;
    struct InnerPacked in;
    struct PackFieldAlign pfa;
};
#pragma pack(pop)

static struct PackFieldAlign g_pfa = { 'G', 123456, 'H', -9876543210LL, 'I', 3.5, 777 };

int main(void) {
    printf("PackBasic: sz=%zu a=%zu b=%zu c=%zu d=%zu e=%zu p=%zu\n",
        sizeof(struct PackBasic),
        offsetof(struct PackBasic, a), offsetof(struct PackBasic, b),
        offsetof(struct PackBasic, c), offsetof(struct PackBasic, d),
        offsetof(struct PackBasic, e), offsetof(struct PackBasic, p));

    printf("PackFieldAlign: sz=%zu a=%zu b=%zu c=%zu d=%zu e=%zu f=%zu g=%zu\n",
        sizeof(struct PackFieldAlign),
        offsetof(struct PackFieldAlign, a), offsetof(struct PackFieldAlign, b),
        offsetof(struct PackFieldAlign, c), offsetof(struct PackFieldAlign, d),
        offsetof(struct PackFieldAlign, e), offsetof(struct PackFieldAlign, f),
        offsetof(struct PackFieldAlign, g));

    printf("Pack2Mixed: sz=%zu a=%zu b=%zu c=%zu d=%zu e=%zu\n",
        sizeof(struct Pack2Mixed),
        offsetof(struct Pack2Mixed, a), offsetof(struct Pack2Mixed, b),
        offsetof(struct Pack2Mixed, c), offsetof(struct Pack2Mixed, d),
        offsetof(struct Pack2Mixed, e));

    printf("AttrPackedWithFieldAlign: sz=%zu a=%zu b=%zu c=%zu d=%zu e=%zu\n",
        sizeof(struct AttrPackedWithFieldAlign),
        offsetof(struct AttrPackedWithFieldAlign, a),
        offsetof(struct AttrPackedWithFieldAlign, b),
        offsetof(struct AttrPackedWithFieldAlign, c),
        offsetof(struct AttrPackedWithFieldAlign, d),
        offsetof(struct AttrPackedWithFieldAlign, e));

    printf("NormalWithFieldPacked: sz=%zu a=%zu b=%zu c=%zu d=%zu e=%zu f=%zu\n",
        sizeof(struct NormalWithFieldPacked),
        offsetof(struct NormalWithFieldPacked, a),
        offsetof(struct NormalWithFieldPacked, b),
        offsetof(struct NormalWithFieldPacked, c),
        offsetof(struct NormalWithFieldPacked, d),
        offsetof(struct NormalWithFieldPacked, e),
        offsetof(struct NormalWithFieldPacked, f));

    printf("OuterNormal: sz=%zu head=%zu in=%zu tail=%zu\n",
        sizeof(struct OuterNormal),
        offsetof(struct OuterNormal, head), offsetof(struct OuterNormal, in),
        offsetof(struct OuterNormal, tail));

    printf("OuterPacked: sz=%zu head=%zu in=%zu pfa=%zu\n",
        sizeof(struct OuterPacked),
        offsetof(struct OuterPacked, head), offsetof(struct OuterPacked, in),
        offsetof(struct OuterPacked, pfa));

    struct PackBasic pb;
    pb.a = 'A'; pb.b = -42; pb.c = 'Z'; pb.d = 0x1122334455667788LL;
    pb.e = -12.25; pb.p = (void *)&g_pfa;
    printf("pb: %c %d %c %llx %.2f %d\n",
        pb.a, pb.b, pb.c, (unsigned long long)pb.d, pb.e, pb.p == (void *)&g_pfa);

    struct PackFieldAlign *hp = (struct PackFieldAlign *)malloc(sizeof(*hp));
    hp->a = 'X'; hp->b = 999999; hp->c = 'Y'; hp->d = -1234567890123LL;
    hp->e = 'Z'; hp->f = 6.75; hp->g = -321;
    printf("hp: %c %d %c %lld %c %.2f %d\n",
        hp->a, hp->b, hp->c, hp->d, hp->e, hp->f, hp->g);
    printf("g_pfa: %c %d %c %lld %c %.2f %d\n",
        g_pfa.a, g_pfa.b, g_pfa.c, g_pfa.d, g_pfa.e, g_pfa.f, g_pfa.g);
    free(hp);

    struct AttrPackedWithFieldAlign s1 = { 'a', 111, 'b', 22222222222LL, 'c' };
    struct NormalWithFieldPacked s2 = { 'x', -333, 'y', -44444444444LL, 'z', 555 };
    printf("s1: %c %d %c %lld %c\n", s1.a, s1.b, s1.c, s1.d, s1.e);
    printf("s2: %c %d %c %lld %c %d\n", s2.a, s2.b, s2.c, s2.d, s2.e, s2.f);

    struct OuterPacked op;
    op.head = 1; op.in.tag = 2; op.in.val = 0x12345678;
    op.pfa.a = 'Q'; op.pfa.b = 555; op.pfa.d = 8888888888LL; op.pfa.f = 1.25;
    printf("op: %d %d %x %c %d %lld %.2f\n",
        op.head, op.in.tag, op.in.val, op.pfa.a, op.pfa.b, op.pfa.d, op.pfa.f);
    return 0;
}
