/* signals: the same as glibc, and what Python cannot give is an error.
   With an argument: killed by the signal it names (the exit status is checked by run.sh) */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <signal.h>
#include <unistd.h>

static volatile sig_atomic_t trace[32], n, depth, total;
static void note(int s) { if (n < 32) trace[n++] = s; }
static void nested(int s)
{
    depth++; note(s * 100 + depth);
    if (++total < 3) { raise(SIGUSR2); raise(s); note(-s); }
    depth--;
}
static void show(const char *what)
{
    int i;
    printf("%s:", what);
    for (i = 0; i < n; i++) printf(" %d", (int)trace[i]);
    printf("\n"); n = 0; depth = 0; total = 0;
}

int main(int argc, char **argv)
{
    struct sigaction a, old;
    sigset_t s, o;
    if (argc > 1) {
        int sig = atoi(argv[1]);
        printf("lost, not flushed");
        if (sig == SIGPIPE) for (;;) if (write(1, "line\n", 5) < 0) return 9;
        kill(getpid(), sig);
        for (;;) ;
    }
    signal(SIGUSR1, note); signal(SIGUSR2, note);
    printf("%d", raise(SIGUSR1)); printf(" %d\n", (int)n); kill(getpid(), SIGUSR2); raise(SIGUSR1); show("signal");
    signal(SIGUSR1, SIG_IGN); raise(SIGUSR1); show("ignored");
    memset(&a, 0, sizeof a); a.sa_handler = nested; a.sa_flags = SA_RESTART;
    sigemptyset(&a.sa_mask); sigaction(SIGUSR1, &a, 0); raise(SIGUSR1); show("its own signal waits");
    sigfillset(&a.sa_mask); sigaction(SIGUSR1, &a, 0); raise(SIGUSR1); show("all wait");
    sigemptyset(&a.sa_mask); a.sa_flags = SA_RESTART | SA_NODEFER;
    sigaction(SIGUSR1, &a, 0); raise(SIGUSR1); show("nodefer");
    a.sa_handler = note; a.sa_flags = SA_RESTART | SA_RESETHAND; sigaddset(&a.sa_mask, SIGINT);
    sigaction(SIGUSR1, &a, &old); printf("%d %d\n", old.sa_handler == nested, sigismember(&old.sa_mask, SIGINT));
    sigaction(SIGUSR1, 0, &old); printf("%d %d %d\n", old.sa_handler == note, sigismember(&old.sa_mask, SIGINT), sigismember(&old.sa_mask, SIGTERM));
    raise(SIGUSR1); show("once"); sigaction(SIGUSR1, 0, &old); printf("%d\n", old.sa_handler == SIG_DFL);
    sigemptyset(&s); sigaddset(&s, SIGUSR2); sigprocmask(SIG_BLOCK, &s, &o);
    raise(SIGUSR2); raise(SIGUSR2); show("blocked");
    sigprocmask(SIG_BLOCK, 0, &s); printf("%d %d\n", sigismember(&s, SIGUSR2), sigismember(&o, SIGUSR2));
    sigprocmask(SIG_SETMASK, &o, 0); show("unblocked");
    sigfillset(&s); sigdelset(&s, SIGHUP); printf("%d %d\n", sigismember(&s, SIGHUP), sigismember(&s, SIGTERM));
    errno = 0; printf("%d", sigaction(SIGKILL, &a, 0)); printf(" %d\n", errno == EINVAL);
    errno = 0; printf("%d", kill(getpid(), 0)); printf(" %d\n", errno);
#ifdef __PYGEN__
    a.sa_flags = 0; errno = 0; if (sigaction(SIGUSR1, &a, 0) != -1 || errno != EINVAL) printf("EINTR promised\n");
#endif
    errno = ENOENT; fflush(stdout); perror("px"); errno = EACCES; perror(0);
    return 0;
}
