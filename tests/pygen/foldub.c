/* constants out of range of the integer type: UB in C (6.3.1.4), and in a compiler that
   folds them with a plain cast.  selfhost.sh: tcc in Python writes what the native one does */
int a=(int)(1e300*1e300);
int b=(int)1e10;
unsigned c=(unsigned)-1.0;
unsigned long long d=(unsigned long long)-1.0;
unsigned long long e=(unsigned long long)1e20;
long long f=(long long)1e20;
long long g=(long long)-1e20;
unsigned char h=(unsigned char)300.7;
unsigned long long i=(unsigned long long)(1e300*1e300), j=(unsigned long long)-(1e300*1e300), k=(unsigned long long)-1e20, l=(unsigned long long)18446744073709551615.0;
int m=(int)(0.0/0.0);
unsigned long long n=(unsigned long long)(0.0/0.0);
unsigned o=(unsigned)1e20;
int p=(int)-2147483648.9, q=(int)2147483647.9;
unsigned long long r=(unsigned long long)9.3e18;
signed char s=(signed char)-129.5;
