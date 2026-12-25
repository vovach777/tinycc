#include <sys/wait.h>
_Static_assert(WNOHANG == 1 && WUNTRACED == 2, "W* options");
_Static_assert(WIFEXITED(0x700) && WEXITSTATUS(0x700) == 7 && !WIFSIGNALED(0x700) && !WIFSTOPPED(0x700), "exit 7");
_Static_assert(WIFSIGNALED(9) && WTERMSIG(9) == 9 && !WIFEXITED(9) && !WIFSTOPPED(9), "signal 9");
_Static_assert(WIFSIGNALED(0x8b) && WTERMSIG(0x8b) == 11, "signal 11, a core");
_Static_assert(WIFSTOPPED(0x137f) && WSTOPSIG(0x137f) == 19 && !WIFSIGNALED(0x137f), "stopped");
void api_sys_wait(void) {
    pid_t (*p_wait)(int *) = wait;
    pid_t (*p_waitpid)(pid_t, int *, int) = waitpid;
    (void)p_wait; (void)p_waitpid;
}
