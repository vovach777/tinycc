#ifndef _PCC_PY_MATH_H
#define _PCC_PY_MATH_H
/* libm цели python: обёртки над math Питона с семантикой C
 * (NaN/inf вместо исключений), см. emit_runtime в cc2/cc2.python.c */
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
#ifndef M_LN2
#define M_LOG2E 1.4426950408890234074
#define M_LOG10E 0.43429448190325182765
#define M_LN2 0.69314718055994530942
#define M_LN10 2.30258509299404568402
#define M_PI_2 1.57079632679489661923
#define M_PI_4 0.78539816339744830962
#define M_1_PI 0.31830988618379067154
#define M_2_PI 0.63661977236758134308
#define M_2_SQRTPI 1.12837916709551257390
#define M_SQRT2 1.41421356237309504880
#define M_SQRT1_2 0.70710678118654752440
#endif
#ifndef M_E
#define M_E 2.7182818284590452354
#endif
#ifndef HUGE_VAL
#define HUGE_VAL (1e300*1e300)
#endif
#ifndef INFINITY
#define INFINITY (1e300*1e300)
#endif
#ifndef NAN
#define NAN (INFINITY-INFINITY)
#endif
double sin(double x);
double cos(double x);
double tan(double x);
double asin(double x);
double acos(double x);
double atan(double x);
double atan2(double y, double x);
double sinh(double x);
double cosh(double x);
double tanh(double x);
double exp(double x);
double log(double x);
double log10(double x);
double log2(double x);
double pow(double x, double y);
double sqrt(double x);
double fabs(double x);
double floor(double x);
double ceil(double x);
double fmod(double x, double y);
double hypot(double x, double y);
double ldexp(double x, int e);
long double ldexpl(long double x, int e);
double scalbn(double x, int e);
double scalbln(double x, long e);
double exp2(double x);
double expm1(double x);
double log1p(double x);
double cbrt(double x);
double copysign(double x, double y);
double trunc(double x);
double round(double x);
double remainder(double x, double y);
double fmin(double x, double y);
double fmax(double x, double y);
double frexp(double x, int *e);
double modf(double x, double *ip);
float sinf(float x);
float cosf(float x);
float tanf(float x);
float atanf(float x);
float atan2f(float y, float x);
float expf(float x);
float logf(float x);
float powf(float x, float y);
float sqrtf(float x);
float fabsf(float x);
float floorf(float x);
float ceilf(float x);
float roundf(float x);
float truncf(float x);
float fmodf(float x, float y);
#endif
