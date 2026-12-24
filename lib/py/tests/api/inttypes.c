#include <inttypes.h>
_Static_assert(sizeof(int8_t) == 1 && sizeof(uint64_t) == 8, "inttypes stdint");
_Static_assert(sizeof(intptr_t) == sizeof(void *), "intptr_t");
/* the length of each conversion is that of its type: gcc -Werror=format checks it */
int printf(const char *, ...);
int scanf(const char *, ...);
#pragma GCC diagnostic error "-Wformat"
void api_inttypes(void)
{
    int8_t a = 1; int16_t b = 2; int32_t c = 3; int64_t d = 4; intmax_t m = 5; intptr_t p = 6;
    uint8_t ua = 1; uint16_t ub = 2; uint32_t uc = 3; uint64_t ud = 4; uintmax_t um = 5; uintptr_t up = 6;
    int_least16_t lb = 1; int_least64_t ld = 2; int_fast8_t fa = 3; int_fast32_t fc = 4; uint_fast64_t fd = 5;
    printf("%" PRId8 "%" PRIi16 "%" PRId32 "%" PRId64 "%" PRIdMAX "%" PRIdPTR, a, b, c, d, m, p);
    printf("%" PRIu8 "%" PRIo16 "%" PRIx32 "%" PRIX64 "%" PRIuMAX "%" PRIxPTR, ua, ub, uc, ud, um, up);
    printf("%" PRIdLEAST16 "%" PRIiLEAST64 "%" PRIdFAST8 "%" PRIdFAST32 "%" PRIuFAST64, lb, ld, fa, fc, fd);
    scanf("%" SCNd8 "%" SCNi16 "%" SCNd32 "%" SCNd64 "%" SCNdMAX "%" SCNdPTR, &a, &b, &c, &d, &m, &p);
    scanf("%" SCNu8 "%" SCNo16 "%" SCNx32 "%" SCNu64 "%" SCNuMAX "%" SCNxPTR, &ua, &ub, &uc, &ud, &um, &up);
}
