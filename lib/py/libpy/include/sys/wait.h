#ifndef _PCC_PY_SYS_WAIT_H
#define _PCC_PY_SYS_WAIT_H
#define __LIBPY_NEED_POSIX_TYPES
#include "../_types.h"
#define WNOHANG 1
#define WUNTRACED 2
#define WTERMSIG(s) ((s) & 0x7f)
#define WEXITSTATUS(s) (((s) & 0xff00) >> 8)
#define WSTOPSIG(s) WEXITSTATUS(s)
#define WIFEXITED(s) (WTERMSIG(s) == 0)
#define WIFSTOPPED(s) (((s) & 0xff) == 0x7f)
#define WIFSIGNALED(s) (WTERMSIG(s) != 0 && WTERMSIG(s) != 0x7f)
pid_t wait(int *status);
pid_t waitpid(pid_t pid, int *status, int options);
#endif
