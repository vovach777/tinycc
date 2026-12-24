#include <pwd.h>
#include <stddef.h>
_Static_assert(sizeof(struct passwd) == 48 && offsetof(struct passwd, pw_name) == 0 && offsetof(struct passwd, pw_passwd) == 8 && offsetof(struct passwd, pw_uid) == 16 && offsetof(struct passwd, pw_gid) == 20 && offsetof(struct passwd, pw_gecos) == 24 && offsetof(struct passwd, pw_dir) == 32 && offsetof(struct passwd, pw_shell) == 40, "struct passwd: posix.py getpwuid");
void api_pwd(void) {
    struct passwd *(*p_getpwuid)(uid_t) = getpwuid;
    (void)p_getpwuid;
}
