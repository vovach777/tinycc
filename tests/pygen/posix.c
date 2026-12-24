/* LibPy's POSIX (lib/py/libpy/posix.py) against glibc: results, errno, layouts of structures */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <dirent.h>
#include <pwd.h>
#include <signal.h>
#include <math.h>
#include <time.h>
#include <utime.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
#include <sys/resource.h>

#define T(e) (errno = 0, printf("%-34s %ld", #e, (long)(e)), printf(" errno %d\n", errno))

static int got;
static void on_sig(int s) { got = s; }
static int by_name(const void *a, const void *b) { return strcmp(*(char **)a, *(char **)b); }

static int by_int(const void *a, const void *b) { return *(int *)a - *(int *)b; }

int main(void)
{
    static const char d[] = "px_dir", f[] = "px_dir/a", u[] = "px_dir/\320\266";
    char b[64] = "", cwd[4096], *names[8], *p;
    struct stat st, s2;
    struct flock fl;
    struct timeval tv[2] = { { 1000000000, 5 }, { 1234567890, 654321 } };
    struct timespec ts = { 0, 1000 };
    struct rusage ru;
    struct utimbuf ut;
    struct tm tm;
    struct dirent *e;
    struct passwd *pw;
    time_t t = 86400 * 365;
    DIR *dir;
    FILE *pf;
    int fd, i, n;

    printf("%d %d %d %d %d\n", (int)sizeof(struct flock), (int)sizeof tm, (int)sizeof *e,
           (int)sizeof *pw, (int)sizeof ru);
    T(mkdir(d, 0755));
    T(mkdir(d, 0755));
    T(fd = open(f, O_RDWR | O_CREAT | O_EXCL, 0640) < 0);
    fd = open(f, O_RDWR);
    T(write(fd, "0123456789", 10));
    p = mmap(0, 10, PROT_READ | PROT_WRITE, MAP_PRIVATE, fd, 0);
    p[1] = 'x'; printf("%.10s %d %d\n", p, p[10], (int)((unsigned long)p & 4095)); T(munmap(p, 10));
    T(pread(fd, b, 3, 0)); printf("%.3s\n", b);
    p = mmap(0, 5000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    p[4999] = 7; printf("%d %d\n", p[0], p[4999]); T(munmap(p, 5000));
    T(mmap(0, 0, PROT_READ, MAP_PRIVATE, fd, 0) == MAP_FAILED); T(mmap(0, 9, PROT_READ, MAP_PRIVATE, 999, 0) == MAP_FAILED);
    T(pwrite(fd, "AB", 2, 4));
    T(pread(fd, b, 5, 3)); puts(b);
    T(pread(fd, b, 5, 100));
    T(lseek(fd, -3, SEEK_END));
    T(read(fd, b, 9)); printf("%.3s\n", b);
    T(ftruncate(fd, 6));
    T(fsync(fd)); T(fdatasync(fd));
    T(fstat(fd, &st)); T(stat(f, &s2));
    printf("%d %o %d %d %d\n", (int)st.st_size, st.st_mode & S_IFMT, S_ISREG(st.st_mode),
           st.st_ino == s2.st_ino && st.st_dev == s2.st_dev, (int)st.st_nlink);
    T(fchmod(fd, 0600)); T(chmod(f, 0640)); stat(f, &st); printf("%o\n", st.st_mode & 07777);
    T(utimes(f, tv)); stat(f, &st); printf("%ld %ld\n", (long)st.st_atime, (long)st.st_mtime);
    ut.actime = 7; ut.modtime = 9; T(utime(f, &ut)); stat(f, &st); printf("%ld %ld\n", (long)st.st_atime, (long)st.st_mtime);
    memset(&fl, 0, sizeof fl); fl.l_type = F_WRLCK; fl.l_whence = SEEK_SET; fl.l_start = 1; fl.l_len = 2;
    T(fcntl(fd, F_SETLK, &fl));
    fl.l_type = F_RDLCK; T(fcntl(fd, F_GETLK, &fl)); printf("%d\n", fl.l_type == F_UNLCK);
    T(fcntl(fd, F_SETFD, FD_CLOEXEC)); T(fcntl(fd, F_GETFD));
    T(isatty(fd)); T(ioctl(fd, TIOCGWINSZ, b));
    T(close(fd)); T(close(fd));
    T(stat("px_dir/none", &st)); T(open("px_dir/none", O_RDONLY)); T(access(f, R_OK));
    T(access("px_dir/none", F_OK)); T(unlink("px_dir/none")); T(rmdir(d));
    T(symlink("a", "px_dir/l")); memset(b, 0, sizeof b);
    T(readlink("px_dir/l", b, sizeof b)); puts(b); T(readlink(f, b, sizeof b));
    T(lstat("px_dir/l", &st)); printf("%d %d\n", S_ISLNK(st.st_mode), (int)st.st_size);
    fd = creat(u, 0644); T(write(fd, "x", 1)); close(fd);
    T((dir = opendir(d)) == 0);
    for (n = 0; (e = readdir(dir)); ) names[n++] = strdup(e->d_name);
    T(closedir(dir));
    qsort(names, n, sizeof *names, by_name);
    for (i = 0; i < n; i++) printf("[%s]", names[i]);
    printf("\n");
    T(opendir("px_dir/none") == 0); T(opendir(f) == 0);
    getcwd(cwd, sizeof cwd); T(chdir(d));
    p = getcwd(0, 0); printf("%s\n", strrchr(p, '/')); T(getcwd(b, 3) == 0);
    p = realpath("l", 0); printf("%s\n", strrchr(p, '/')); T(realpath("none/x", 0) == 0);
    T(chdir(cwd));
    T(unlink(f)); T(unlink("px_dir/l")); T(unlink(u)); T(rmdir(d)); T(rmdir(d));

    pf = popen("echo one; echo two; exit 3", "r");
    while (fgets(b, sizeof b, pf)) printf("popen: %s", b);
    T(pclose(pf));
    pf = popen("tr a-z A-Z", "w"); fputs("to a pipe\n", pf); fflush(stdout); T(pclose(pf));
    fflush(stdout); T(system("exit 5")); T(system(0) != 0);
    T(signal(SIGTERM, on_sig) == SIG_DFL);
    sprintf(b, "kill -TERM %d", (int)getpid()); fflush(stdout); system(b); T(got);
    T(signal(SIGTERM, SIG_DFL) == on_sig); T(signal(9, on_sig) == SIG_ERR);

    T(gettimeofday(tv, 0)); T(clock_gettime(CLOCK_REALTIME, &ts));
    printf("%d\n", labs(tv[0].tv_sec - ts.tv_sec) < 2 && labs(time(0) - ts.tv_sec) < 2);
    T(clock_gettime(77, &ts));
    ts.tv_sec = 0; ts.tv_nsec = 1000; T(nanosleep(&ts, 0)); ts.tv_nsec = -1; T(nanosleep(&ts, 0));
    T(usleep(10)); T(sleep(0));
    gmtime_r(&t, &tm); strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &tm); puts(b);
    printf("%s%d\n", asctime(&tm), difftime(5, 3) == 2);
    T(getrusage(RUSAGE_SELF, &ru)); printf("%d\n", ru.ru_maxrss > 100 && ru.ru_utime.tv_sec >= 0);
    pw = getpwuid(0); printf("%s %d %s\n", pw->pw_name, (int)pw->pw_uid, pw->pw_dir);
    printf("%d %d\n", getuid() == geteuid(), getppid() > 0 && getpid() > 0);
    printf("%d %d %d\n", strcasecmp("HeLLo", "hEllO"), strncasecmp("abcX", "ABCy", 3),
           strcasecmp("a", "B") < 0);
    strcpy(b, "a,b;;c"); for (p = strtok_r(b, ",;", &names[0]); p; p = strtok_r(0, ",;", &names[0])) printf("(%s)", p);
    printf("\n%d %.2f\n", sscanf("12 ab 3.5", "%d %3s", &i, b), atof(" 2.25x"));
    {
        static const int sorted[] = { 1, 3, 5, 7, 9, 11 };
        char tmp[] = "px_XXXXXX"; int key = 7, none = 4;
        printf("%d %d\n", (int)((int *)bsearch(&key, sorted, 6, sizeof(int), by_int) - sorted),
               bsearch(&none, sorted, 6, sizeof(int), by_int) == 0);
        fd = mkstemp(tmp); printf("%d %d %d\n", fd >= 0, strcmp(tmp, "px_XXXXXX") != 0, (int)strlen(tmp));
        T(write(fd, "t", 1)); close(fd); stat(tmp, &st); printf("%o\n", st.st_mode & 0777);
        close(creat("px_new", 0644)); T(rename(tmp, "px_new")); T(access(tmp, F_OK));
        stat("px_new", &st); printf("%d\n", (int)st.st_size); T(rename("px_none", "px_x")); T(unlink("px_new"));
        strcpy(tmp, "px_XXXXX"); T(mkstemp(tmp));
    }
    printf("%g %g\n", scalbn(3, 4), scalbln(1, -2));
    printf("not flushed by _exit"); fflush(stdout); printf("lost"); _exit(7);
}
