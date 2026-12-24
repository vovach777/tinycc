#include <signal.h>
_Static_assert(SIGHUP == 1 && SIGINT == 2 && SIGABRT == 6 && SIGFPE == 8 && SIGSEGV == 11 && SIGPIPE == 13 && SIGTERM == 15, "SIG*");
_Static_assert(sizeof(struct sigaction) == 24 && sizeof(sigset_t) == 8, "struct sigaction: posix.py");
_Static_assert(SA_RESTART == 0x10000000 && SIG_BLOCK == 0 && SIG_UNBLOCK == 1 && SIG_SETMASK == 2, "SA_*, SIG_*");
void api_signal(void) {
    sig_atomic_t a = 0; void (*h[3])(int) = { SIG_DFL, SIG_IGN, SIG_ERR };
    (void)a; (void)h;
    void (*(*p_signal)(int, void (*)(int)))(int) = signal;
    int (*p_raise)(int) = raise; (void)p_raise;
    int (*p_sigaction)(int, const struct sigaction *restrict, struct sigaction *restrict) = sigaction; (void)p_sigaction;
    int (*p_sigemptyset)(sigset_t *) = sigemptyset; (void)p_sigemptyset;
    int (*p_sigfillset)(sigset_t *) = sigfillset; (void)p_sigfillset;
    int (*p_sigaddset)(sigset_t *, int) = sigaddset; (void)p_sigaddset;
    int (*p_sigdelset)(sigset_t *, int) = sigdelset; (void)p_sigdelset;
    int (*p_sigismember)(const sigset_t *, int) = sigismember; (void)p_sigismember;
    int (*p_sigprocmask)(int, const sigset_t *restrict, sigset_t *restrict) = sigprocmask; (void)p_sigprocmask;
    int (*p_kill)(pid_t, int) = kill; (void)p_kill;
    (void)p_signal;
}
