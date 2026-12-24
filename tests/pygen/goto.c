/* goto (pygoto): the shapes that need a machine, a guard, a copy, a loop; compared with gcc */
#include <stdio.h>
#include <setjmp.h>

/* into the middle of a loop, from both sides */
static int into(int x, int y)
{
    int r = 0, n = 0;
    if (x & 1)
        goto mid;
    for (; n < 6; n++) {
        r += n * 3;
mid:
        r ^= x + n;
        if (r > 40 && y & 1)
            goto done;
    }
    if (y-- > 0) {
        n = 2;
        goto mid;
    }
done:
    return r * 2 + n;
}

/* two loops that go into each other: irreducible */
static int cross(int x, int y)
{
    int r = 1, n = 30;
    if (x < 3)
        goto b;
a:
    r = r * 3 + x;
    if (--n < 0)
        goto end;
    if (r & 4)
        goto a;
b:
    r ^= y + n;
    if (--n < 0)
        goto end;
    if (r & 1)
        goto b;
    if (r % 7)
        goto a;
end:
    return r;
}

/* the usual cleanup: tails that share tails */
static int cleanup(int x, int y)
{
    int r = 0;
    if (x == 1) goto e1;
    r += 10;
    if (x == 2) goto e2;
    r += 20;
    if (x == 3 || (y == 2 && x > 5)) goto e3;
    r += 30;
    if (x < 0) goto ok;
    for (int i = 0; i < 4; i++) {
        for (int k = 0; k < 4; k++) {
            if (i * k == x) goto e2;
            if (i + k == x) goto e3;
            r++;
        }
        if (i == y) goto e1;
    }
ok:
    return r;
e3: r += 100;
e2: r += 200;
e1: r += 400;
    return -r;
}

/* the interpreter: a switch in a loop, cases that jump to cases and to common ends */
static int vm(const char *p, int acc)
{
    int pc = 0, n = 0, rc = 0;
    for (;;) {
        if (n++ > 200) goto limit;
        switch (p[pc]) {
        case '+': acc++; break;
        case '-': acc--; break;
        case '*': acc *= 2; if (acc > 5000) goto big; break;
        case 'j': if (acc < 40) goto jump; break;
        case 'J':
jump:       pc = p[pc + 1] - '0'; goto check;
        case '!': acc = -acc; /* fall through */
        case '=': rc = 1; goto next;
        case 'e': goto error;
        case 0: goto halt;
        default: rc++; goto next;
        }
        acc ^= rc;
next:
        pc++;
        continue;
check:
        if (pc >= 3) goto error;
    }
big:
    rc = 2;
    goto error;
limit:
    rc = 3;
error:
    acc += 1000 * rc;
halt:
    return acc;
}

/* Duff's device */
static int duff(int count, int y)
{
    int r = y;
    if (count <= 0) return r;
    int n = (count + 7) / 8;
    switch (count % 8) {
    case 0: do { r = r * 3 + 1;
    case 7:      r ^= 7;
    case 6:      r += 6;
    case 5:      r ^= 5;
    case 4:      r += 4;
    case 3:      r ^= 3;
    case 2:      r += 2;
    case 1:      r ^= 1;
            } while (--n > 0);
    }
    return r;
}

/* the jump back is the only loop; nothing behind it; a loop of one block */
static int back(int x, int y)
{
again:
    if (x > 50) return x + y;
    x += 3;
    y ^= x;
    goto again;
}

static int self(int x, int y)
{
    int r = 0;
l:  r += x--;
    if (x > 0) goto l;
    goto m;
m:  if (r & y) return r;
    return -r;
}

/* deeper than Python's 100 indents and 20 loops */
static int deep(int x, int y)
{
    int r = 0;
    if (x != 0) { if (x != 1) { if (x != 2) { if (x != 3) { if (x != 4) { if (x != 5) { if (x != 6)
    { if (x != 7) { if (x != 8) { if (x != 9) { if (x != 10) { if (x != 11) { if (x != 12) { if (x
    != 13) { if (x != 14) { if (x != 15) { if (x != 16) { if (x != 17) { if (x != 18) { if (x != 19)
    { if (x != 20) { if (x != 21) { if (x != 22) { if (x != 23) { if (x != 24) { if (x != 25) { if
    (x != 26) { if (x != 27) { if (x != 28) { if (x != 29) { if (x != 30) { if (x != 31) { if (x !=
    32) { if (x != 33) { if (x != 34) { if (x != 35) { if (x != 36) { if (x != 37) { if (x != 38) {
    if (x != 39) { if (x != 40) { if (x != 41) { if (x != 42) { if (x != 43) { if (x != 44) { if (x
    != 45) { if (x != 46) { if (x != 47) { if (x != 48) { if (x != 49) { if (x != 50) { if (x != 51)
    { if (x != 52) { if (x != 53) { if (x != 54) { if (x != 55) { if (x != 56) { if (x != 57) { if
    (x != 58) { if (x != 59) { if (x != 60) { if (x != 61) { if (x != 62) { if (x != 63) { if (x !=
    64) { if (x != 65) { if (x != 66) { if (x != 67) { if (x != 68) { if (x != 69) { if (x != 70) {
    if (x != 71) { if (x != 72) { if (x != 73) { if (x != 74) { if (x != 75) { if (x != 76) { if (x
    != 77) { if (x != 78) { if (x != 79) { if (x != 80) { if (x != 81) { if (x != 82) { if (x != 83)
    { if (x != 84) { if (x != 85) { if (x != 86) { if (x != 87) { if (x != 88) { if (x != 89) { if
    (x != 90) { if (x != 91) { if (x != 92) { if (x != 93) { if (x != 94) { if (x != 95) { if (x !=
    96) { if (x != 97) { if (x != 98) { if (x != 99) { if (x != 100) { if (x != 101) { if (x != 102)
    { if (x != 103) { if (x != 104) { if (x != 105) { if (x != 106) { if (x != 107) { if (x != 108)
    { if (x != 109) { r += 5; if (y & 1) goto out; r ^= y;}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}
    }}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}}
out:
    return r * 2 + x;
}

static int loops(int x, int y)
{
    int r = 0;
    for (int i0 = 0; i0 < 1 + (x == 0); i0++) { for (int i1 = 0; i1 < 1 + (x == 1); i1++) { for (int
    i2 = 0; i2 < 1 + (x == 2); i2++) { for (int i3 = 0; i3 < 1 + (x == 3); i3++) { for (int i4 = 0;
    i4 < 1 + (x == 4); i4++) { for (int i5 = 0; i5 < 1 + (x == 5); i5++) { for (int i6 = 0; i6 < 1 +
    (x == 6); i6++) { for (int i7 = 0; i7 < 1 + (x == 7); i7++) { for (int i8 = 0; i8 < 1 + (x ==
    8); i8++) { for (int i9 = 0; i9 < 1 + (x == 9); i9++) { for (int i10 = 0; i10 < 1 + (x == 10);
    i10++) { for (int i11 = 0; i11 < 1 + (x == 11); i11++) { for (int i12 = 0; i12 < 1 + (x == 0);
    i12++) { for (int i13 = 0; i13 < 1 + (x == 1); i13++) { for (int i14 = 0; i14 < 1 + (x == 2);
    i14++) { for (int i15 = 0; i15 < 1 + (x == 3); i15++) { for (int i16 = 0; i16 < 1 + (x == 4);
    i16++) { for (int i17 = 0; i17 < 1 + (x == 5); i17++) { for (int i18 = 0; i18 < 1 + (x == 6);
    i18++) { for (int i19 = 0; i19 < 1 + (x == 7); i19++) { for (int i20 = 0; i20 < 1 + (x == 8);
    i20++) { for (int i21 = 0; i21 < 1 + (x == 9); i21++) { for (int i22 = 0; i22 < 1 + (x == 10);
    i22++) { for (int i23 = 0; i23 < 1 + (x == 11); i23++) { r++; if (r > 30 + y) goto
    out;}}}}}}}}}}}}}}}}}}}}}}}}
out:
    return r;
}

static int longs(int x, int y)
{
    jmp_buf b, c;
    volatile int r = 0, n = 0;
    if (x & 1) goto second;
    if (setjmp(b)) {
        r += 10;
        if (++n < 3) longjmp(b, 1);
        goto second;
    }
    r += 1;
    if (y & 1) longjmp(b, 2);
second:
    switch (setjmp(c)) {
    case 0: r += 100; longjmp(c, 5);
    case 5: r += 1000; if (++n < 6) longjmp(c, 5); goto end;
    default: r = -1;
    }
end:
    return r + n;
}

int main(void)
{
    static int (*const f[])(int, int) = { into, cross, cleanup, duff, back, self, deep, loops, longs };
    static const char *const prog[] = { "+*jx", "-!+", "=*J0", "j3+", "*J0", "+e", "abc", "+J1" };
    for (int k = 0; k < 9; k++) {
        printf("%d:", k);
        for (int x = -2; x < 12; x++)
            for (int y = 0; y < 4; y++)
                printf(" %d", f[k](x, y));
        printf("\n");
    }
    for (int k = 0; k < 8; k++)
        for (int a = -3; a < 50; a += 9)
            printf("vm %d %d %d\n", k, a, vm(prog[k], a));
    return 0;
}
