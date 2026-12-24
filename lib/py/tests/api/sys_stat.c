#include <sys/stat.h>
#include <stddef.h>
_Static_assert(sizeof(struct stat) == 96, "struct stat: posix.py _put_stat");
_Static_assert(offsetof(struct stat, st_dev) == 0 && offsetof(struct stat, st_ino) == 8 && offsetof(struct stat, st_mode) == 16 && offsetof(struct stat, st_nlink) == 24 && offsetof(struct stat, st_uid) == 32 && offsetof(struct stat, st_gid) == 36 && offsetof(struct stat, st_rdev) == 40 && offsetof(struct stat, st_size) == 48 && offsetof(struct stat, st_blksize) == 56 && offsetof(struct stat, st_blocks) == 64 && offsetof(struct stat, st_atime) == 72 && offsetof(struct stat, st_mtime) == 80 && offsetof(struct stat, st_ctime) == 88, "offsets of struct stat");
_Static_assert(S_IFMT == 0170000 && S_IFREG == 0100000 && S_IFDIR == 0040000 && S_IFLNK == 0120000, "S_IF*");
_Static_assert(S_IRWXU == 0700 && S_IRWXG == 070 && S_IRWXO == 07 && S_IRUSR == 0400, "S_I*");
_Static_assert(S_ISREG(0100644) && !S_ISREG(0040755) && S_ISDIR(0040755) && S_ISLNK(0120777), "S_IS*");
void api_sys_stat(void) {
    int (*p_stat)(const char *restrict, struct stat *restrict) = stat;
    int (*p_lstat)(const char *restrict, struct stat *restrict) = lstat;
    int (*p_fstat)(int, struct stat *) = fstat;
    int (*p_chmod)(const char *, mode_t) = chmod;
    int (*p_fchmod)(int, mode_t) = fchmod;
    int (*p_mkdir)(const char *, mode_t) = mkdir;
    (void)p_stat;
    (void)p_lstat;
    (void)p_fstat;
    (void)p_chmod;
    (void)p_fchmod;
    (void)p_mkdir;
}
