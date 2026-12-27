#ifndef _PCC_PY_UNISTD_H
#define _PCC_PY_UNISTD_H
#define __LIBPY_NEED_POSIX_TYPES
#include "_types.h"
#ifndef STDIN_FILENO
#define STDIN_FILENO 0
#define STDOUT_FILENO 1
#define STDERR_FILENO 2
#endif
#ifndef SEEK_SET
#define SEEK_SET 0
#define SEEK_CUR 1
#define SEEK_END 2
#endif
#ifndef F_OK
#define F_OK 0
#define X_OK 1
#define W_OK 2
#define R_OK 4
#endif
ssize_t write(int fd, const void *buf, size_t n);
ssize_t read(int fd, void *buf, size_t n);
int usleep(useconds_t us);
unsigned int sleep(unsigned int s);
pid_t getpid(void);
pid_t getppid(void);
uid_t getuid(void);
uid_t geteuid(void);
gid_t getgid(void);
int isatty(int fd);
int close(int fd);
off_t lseek(int fd, off_t off, int whence);
int unlink(const char *path);
int access(const char *path, int mode);
char *getcwd(char *buf, size_t size);
void _exit(int code);
ssize_t readlink(const char *path, char *buf, size_t bufsiz);
ssize_t pread(int fd, void *buf, size_t n, off_t off);
ssize_t pwrite(int fd, const void *buf, size_t n, off_t off);
int ftruncate(int fd, off_t n);
int fsync(int fd);
int fdatasync(int fd);
int fchown(int fd, uid_t uid, gid_t gid);
int rmdir(const char *path);
int chdir(const char *path);
int symlink(const char *target, const char *path);
#define _SC_PAGESIZE 30
#define _SC_PAGE_SIZE 30
long sysconf(int name);
int pipe(int fds[2]);
int dup(int fd);
int dup2(int fd, int fd2);
pid_t fork(void);               /* ENOSYS on Windows */
int execv(const char *path, char *const argv[]);
int execvp(const char *file, char *const argv[]);
int execve(const char *path, char *const argv[], char *const envp[]);
extern char *optarg;
extern int optind, opterr, optopt;
int getopt(int argc, char *const argv[], const char *optstring);
#endif
