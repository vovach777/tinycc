/* stage 3: control flow without memory or calls.  Every function takes
   (int a, int b); ctl_check.py calls them over a value grid against gcc. */

int c_if(int a, int b) { if (a > b) return a - b; else if (a == b) return 0; return b - a; }
int c_and(int a, int b) { return a > 0 && b > 0; }
int c_or(int a, int b) { return a > 0 || b < -3; }
int c_not(int a, int b) { return !(a && b) + !a * 2; }
int c_cond(int a, int b) { return a < b ? a * 2 : b - 1; }
int c_cond2(int a, int b) { return (a > 3 && b > 3) ? (a > b ? a : b) : (a || b ? 7 : -7); }
int c_andv(int a, int b) { int x = a && b, y = a || b, z = !a || (b && a > 2); return x + 2 * y + 4 * z; }

int c_while(int a, int b)
{
    int s = 0, i = 0;
    while (i < (a & 15)) { s += i * b; i++; }
    return s;
}

int c_for(int a, int b)
{
    int s = 0, i;
    for (i = 0; i < (a & 31); i++) {
        if (i == (b & 7)) continue;
        if (i > 20 && b) break;
        s += i;
    }
    return a && b ? s : -s;
}

int c_do(int a, int b)
{
    int n = 0;
    unsigned x = (unsigned)a;
    do {
        x = x * 1103515245u + (unsigned)b;
        if ((x >> 28) == 3) continue;
        n++;
    } while ((x & 7) != 0 && n < 50);
    return n;
}

int c_nest(int a, int b)
{
    int i, j, s = 0;
    for (i = 0; i < (a & 7); i++)
        for (j = 0; j < (b & 7); j++) {
            if (j == i) break;
            if ((i + j) & 1) continue;
            s += i * 8 + j;
        }
    return s;
}

int c_ret_loop(int a, int b)
{
    int i;
    for (i = 0; ; i++) {
        if (i * i > (a & 255)) return i;
        if (i > 20) return -b;
    }
}

int c_switch(int a, int b)
{
    int r = 0;
    switch (a & 15) {
    case 0: r = 10; break;
    case 1:
    case 2: r = 20;
    case 3: r += 5; break;
    case 7 ... 9: r = b; break;
    default: r = -1;
    }
    return r;
}

int c_switch_loop(int a, int b)
{
    int i, s = 0;
    for (i = 0; i < (a & 15); i++) {
        switch ((i + b) & 3) {
        case 0: continue;
        case 1: s += 1; break;
        case 2: s += 10;
        default: s += 100;
        }
        s *= 2;
    }
    return s;
}

int c_switch_big(int a, int b)
{
    switch (a) {
    case -5: return 1;
    case 3: return 2;
    case 17: return 3;
    case 100: return 4;
    case 1000: return 5;
    case 65536: return 6;
    case -100000: return 7;
    case 42: return 8;
    case 99: return 9;
    case 7: return 10;
    }
    return b;
}

long long c_ll(int a, int b)
{
    long long s = 1;
    int i;
    for (i = 0; i < (a & 63); i++)
        s = s * 3 + (b ^ i) - (s >> 7);
    return s;
}

int c_while_cond(int a, int b)
{
    int n = 0;
    a &= 1023;
    while (a > 0 && (b > 0 || n < 3)) { a -= 3; b -= 2; n++; }
    return n;
}

int g_loop(int a, int b)
{
    int s = 0, i = 0;
again:
    if (i >= (a & 31)) goto out;
    s += i * b;
    i++;
    goto again;
out:
    return s;
}

int g_fail(int a, int b)
{
    int r = 0;
    if (a < 0) goto fail;
    r += a & 255;
    if (b < 0) goto fail2;
    r += b & 255;
    return r;
fail2:
    r = -r;
fail:
    return r - 1;
}

int g_cross(int a, int b)
{
    /* irreducible: two entries into one cycle */
    int n = 0, x = a & 63;
    if (b & 1) goto mid;
top:
    x = x * 3 + 1;
    n++;
mid:
    x = x / 2;
    n++;
    if (x > 1 && n < 100) goto top;
    return n * 1000 + x;
}

/* loops left by `work; break;` from several places: the work is not in the natural
   loop (it never comes back to the header), the follow is where the ways out meet */
int c_brk_work(int a, int b)
{
    int i, r = 0;
    for (i = 0; i < (a & 15); i++) {
        if (i == (b & 7)) { r = 10; break; }
        if (i == 5) { r = 20; break; }
        r++;
    }
    return r + i;
}

int c_brk_nested(int a, int b)
{
    int i, j, r = 0;
    for (j = 0; j < 3; j++) {
        for (i = 0; i < (a & 15); i++) {
            if (i == (b & 3)) { r += 10; break; }
            if (i == j) { r += 20; if (r > 50) return -r; break; }
            r++;
        }
        r += i;
    }
    return r;
}

int c_brk_endless(int a, int b)
{
    int r = 0, n = a & 255;
    for (;;) {
        if (n > 300) { r = n * 2; break; }
        if ((n ^ b) == 77) { r = n * 3; break; }
        n += (n & 7) + 1;
    }
    return r + 1;
}

int c_sw_default_brk(int a, int b)
{
    /* the way out of the loop starts inside the switch (default: break;) */
    int q = 0, n = a & 0xffff;
    while (1) {
        switch (n & 7) {
        case 1: q |= 1; n >>= 1; continue;
        case 2: case 3: q |= 2; n >>= 2; continue;
        case 4: q += 8; n >>= 3; if (q > (b & 31)) return q; continue;
        default: break;
        }
        break;
    }
    return q * 100 + n;
}

int c_sw_brk_work(int a, int b)
{
    int q = 0, j, n = a & 0xffff;
    for (j = 0; j < 3; j++) {
        for (;;) {
            switch (n & 3) {
            case 1: q += 1; n >>= 1; continue;
            case 2: q += 2; n >>= 1; break;
            default: q += 5; n >>= 2; break;
            }
            if (n < 4) { q += j; break; }
            if (q > 30) { q = b & 7; break; }
        }
        n += 13 * j;
    }
    return q;
}

int main(void)
{
    return 0;
}
