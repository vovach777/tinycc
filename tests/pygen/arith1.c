/* stage 1: straight-line integer arithmetic, locals, casts (no control flow) */
int f(int a, int b)
{
    int x = a * 3 + b;
    unsigned u = x;
    long long y = (long long)x << 33;
    return x / 7 + (u >> 3) % 5 + (int)(y >> 40) + (a < b) - (signed char)x;
}

long long g(long long a, unsigned b)
{
    unsigned long long m = (unsigned long long)a * b;
    short s = (short)(a ^ b);
    return (long long)(m >> 7) - a % 13 + s + (b > (unsigned)a) + (unsigned char)a;
}

int main(void)
{
    return 0;
}
