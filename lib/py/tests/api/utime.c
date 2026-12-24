#include <utime.h>
_Static_assert(sizeof(struct utimbuf) == 16, "struct utimbuf");
void api_utime(void) {
    int (*p_utime)(const char *, const struct utimbuf *) = utime;
    (void)p_utime;
}
