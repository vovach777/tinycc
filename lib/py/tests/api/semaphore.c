#include <semaphore.h>
void api_semaphore(void) {
    int (*p_sem_init)(sem_t *, int, unsigned) = sem_init;
    int (*p_sem_destroy)(sem_t *) = sem_destroy;
    int (*p_sem_wait)(sem_t *) = sem_wait;
    int (*p_sem_trywait)(sem_t *) = sem_trywait;
    int (*p_sem_timedwait)(sem_t *, const struct timespec *) = sem_timedwait;
    int (*p_sem_post)(sem_t *) = sem_post;
    int (*p_sem_getvalue)(sem_t *, int *) = sem_getvalue;
    (void)p_sem_init; (void)p_sem_destroy; (void)p_sem_wait; (void)p_sem_trywait; (void)p_sem_timedwait; (void)p_sem_post; (void)p_sem_getvalue;
}
