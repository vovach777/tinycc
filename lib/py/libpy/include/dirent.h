#ifndef _LIBPY_DIRENT_H
#define _LIBPY_DIRENT_H
#define __LIBPY_NEED_POSIX_TYPES
#include "_types.h"
#define DT_UNKNOWN 0
#define DT_DIR 4
#define DT_REG 8
#define DT_LNK 10
struct dirent {
    ino_t d_ino; off_t d_off; unsigned short d_reclen; unsigned char d_type; char d_name[256];
};
typedef struct __libpy_DIR DIR;
DIR *opendir(const char *path);
struct dirent *readdir(DIR *d);
int closedir(DIR *d);
#endif
