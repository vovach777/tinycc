#include <fcntl.h>
_Static_assert(sizeof(mode_t) == 4, "mode_t");
_Static_assert(O_RDONLY == 0 && O_WRONLY == 1 && O_RDWR == 2, "O_ACCMODE");
_Static_assert(O_CREAT > 0 && O_EXCL > 0 && O_TRUNC > 0 && O_APPEND > 0 && O_NONBLOCK > 0, "O_flags");
_Static_assert(sizeof(struct flock) == 32, "struct flock: the kernel layout");
_Static_assert(F_GETLK == 5 && F_SETLK == 6 && F_SETLKW == 7 && F_RDLCK == 0 && F_WRLCK == 1 && F_UNLCK == 2, "locks");
_Static_assert(O_CREAT == 0100 && O_EXCL == 0200 && O_TRUNC == 01000 && O_CLOEXEC == 02000000, "O_* of the kernel");
void api_fcntl(void) {
    int (*p_open)(const char *, int, ...) = open;
    int (*p_creat)(const char *, mode_t) = creat;
    int (*p_fcntl)(int, int, ...) = fcntl; (void)p_fcntl;
    (void)p_open; (void)p_creat;
}
