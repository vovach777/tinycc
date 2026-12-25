/* pipe, fork, dup2, exec, waitpid as a shell uses them; the same against glibc */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/wait.h>

#define T(e) (errno = 0, printf("%-30s %ld", #e, (long)(e)), printf(" errno %d\n", errno))

static char *none[] = {0};

static void say(int st)
{
    if (WIFEXITED(st)) printf("exit %d\n", WEXITSTATUS(st));
    else if (WIFSIGNALED(st)) printf("signal %d\n", WTERMSIG(st));
    fflush(stdout);
}

/* a | b | c ... as a shell runs it: the status of the last */
static int pipeline(char ***cmd, int n)
{
    int in = -1, p[2], st = -1, last = 0;
    for (int i = 0; i < n; i++) {
        if (i < n - 1) pipe(p);
        last = fork();
        if (!last) {
            if (in >= 0) dup2(in, 0), close(in);
            if (i < n - 1) dup2(p[1], 1), close(p[0]), close(p[1]);
            execvp(cmd[i][0], cmd[i]);
            _exit(127);
        }
        if (in >= 0) close(in);
        if (i < n - 1) in = p[0], close(p[1]);
    }
    waitpid(last, &st, 0);
    while (wait(0) > 0);
    return st;
}

static int slurp(int fd, char *b, int n)
{
    int k = 0, r;
    while (k < n - 1 && (r = read(fd, b + k, n - 1 - k)) > 0) k += r;
    b[k] = 0;
    return k;
}

int main(int argc, char **argv)
{
    char b[200];
    int p[2], st, pid, fd, n;

    /* a program that is not there; a pipe through three of them */
    char *a1[] = {"printf", "b\\na\\nc\\n", 0}, *a2[] = {"sort", 0}, *a3[] = {"head", "-n", "2", 0};
    char *no[] = {"/no/such/program", 0};
    char **l1[] = {a1, a2, a3}, **l2[] = {a1, no};
    say(pipeline(l1, 3));
    say(pipeline(l2, 2));
    /* the reader goes first: the writer dies of SIGPIPE and does not write for ever */
    char *y[] = {"sh", "-c", "exec yes", 0}, *h[] = {"head", "-n", "1", 0};
    char **l3[] = {y, h};
    say(pipeline(l3, 2));
    if (!(pid = fork())) { fd = open("/dev/null", O_WRONLY); dup2(fd, 1); pipe(p); close(p[0]); write(p[1], "x", 1); _exit(3); }
    waitpid(pid, &st, 0); say(st);

    /* a child is a copy: memory, descriptors, what stdio has not written */
    int v = 1;
    pipe(p);
    printf("in the buffer of both");
    if (!(pid = fork())) {
        v = 2;
        close(p[0]);
        dup2(p[1], 1);
        printf(", v %d, parent %d\n", v, getppid() != getpid());
        exit(5);
    }
    close(p[1]);
    waitpid(pid, &st, 0);
    n = slurp(p[0], b, sizeof b);
    printf(", v %d; the child: %d <%s>\n", v, n, b);
    say(st);
    close(p[0]);
    /* and exec loses it */
    printf("once\n");
    if (!(pid = fork())) { execv("/bin/true", (char *[]){"true", 0}); _exit(1); }
    waitpid(pid, &st, 0); say(st);

    /* the environment, argv[0], a descriptor that stays open and one that does not */
    fd = open("/dev/null", O_RDONLY);
    int fc = open("/dev/null", O_RDONLY | O_CLOEXEC);
    char s1[100], *env[] = {"ONE=1", "TWO=a=b", 0};
    snprintf(s1, sizeof s1, "echo $0 $1 $ONE $TWO ${HOME-unset}; [ -e /dev/fd/%d ] && echo open; [ -e /dev/fd/%d ] || echo closed", fd, fc);
    if (!(pid = fork())) execve("/bin/sh", (char *[]){"sh", "-c", s1, "name", "arg", 0}, env), _exit(9);
    waitpid(pid, &st, 0); say(st);
    close(fc);

    /* the lowest free descriptor: the old way to redirect */
    pipe(p);
    if (!(pid = fork())) { close(1); dup(p[1]); close(p[0]); close(p[1]); execv("/bin/sh", (char *[]){"sh", "-c", "echo old way", 0}); }
    close(p[1]); slurp(p[0], b, sizeof b); close(p[0]);
    printf("<%s>\n", b);
    fflush(stdout);
    waitpid(pid, &st, 0);
    pipe(p);
    if (!(pid = fork())) { dup2(p[0], 0); close(p[1]); n = 0; while ((v = getchar()) != EOF) n += v; _exit(n & 127); }
    close(p[0]); write(p[1], "abc", 3); close(p[1]);
    waitpid(pid, &st, 0); say(st);

    /* who is waited for, and errors */
    if (!(pid = fork())) for (;;) usleep(1000);
    T(waitpid(pid, &st, WNOHANG));
    kill(pid, SIGKILL);
    T(waitpid(pid, &st, 0) == pid); say(st);
    T(waitpid(pid, &st, 0)); T(waitpid(-1, &st, WNOHANG)); T(wait(&st));
    T(execve("/no/such", none, none)); T(execv("/etc/passwd", a1)); T(execvp("no_such_program", a1));
    T(dup2(fd, fd) == fd); T(dup2(99, 5)); T(dup2(-1, 5)); T(dup(-1)); T(dup(99)); T(fcntl(-1, F_GETFD));
    T(fcntl(fd, F_GETFD)); T(close(99)); T(close(fd)); T(close(fd));

    fflush(stdout);
    /* a tree, the statuses in the order of the ends */
    for (int i = 0; i < 3; i++)
        if (!fork()) { usleep(100000 * (3 - i)); return 10 + i; }
    for (int i = 0; i < 3; i++) wait(&st), say(st);
    return 0;
}
