#include <dirent.h>
#include <stddef.h>
_Static_assert(sizeof(struct dirent) == 280 && offsetof(struct dirent, d_ino) == 0 && offsetof(struct dirent, d_off) == 8 && offsetof(struct dirent, d_reclen) == 16 && offsetof(struct dirent, d_type) == 18 && offsetof(struct dirent, d_name) == 19, "struct dirent: posix.py readdir");
void api_dirent(void) {
    DIR *(*p_opendir)(const char *) = opendir;
    struct dirent *(*p_readdir)(DIR *) = readdir;
    int (*p_closedir)(DIR *) = closedir;
    (void)p_opendir;
    (void)p_readdir;
    (void)p_closedir;
}
