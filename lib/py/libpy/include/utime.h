#ifndef _LIBPY_UTIME_H
#define _LIBPY_UTIME_H
#define __LIBPY_NEED_POSIX_TYPES
#include "_types.h"
struct utimbuf { time_t actime; time_t modtime; };
int utime(const char *path, const struct utimbuf *times);
#endif
