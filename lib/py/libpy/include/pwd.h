#ifndef _LIBPY_PWD_H
#define _LIBPY_PWD_H
#define __LIBPY_NEED_POSIX_TYPES
#include "_types.h"
struct passwd {
    char *pw_name, *pw_passwd; uid_t pw_uid; gid_t pw_gid; char *pw_gecos, *pw_dir, *pw_shell;
};
struct passwd *getpwuid(uid_t uid);
#endif
