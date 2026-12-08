/*
 * Controlled driver for the TLS sampling scenario.
 *
 * The ordering of alpha vs beta work is selected at runtime through the first
 * argument, so the same binary produces both required runs:
 *   worker ab  -> alpha first, then beta
 *   worker ba  -> beta first, then alpha
 *
 * Checkpoint naming is independent of order; the collector stops at every
 * *_before_access (first access not yet done -> TLS instance absent) and every
 * *_after_access (block exists and carries a worker-specific value).
 */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern void alpha_before_access(void);
extern void alpha_touch(int);
extern void beta_before_access(void);
extern void beta_touch(int);

static pthread_barrier_t barrier;

static void *worker_alpha(void *arg) {
    (void)arg;
    pthread_barrier_wait(&barrier);
    alpha_before_access();
    alpha_touch(1);
    pthread_barrier_wait(&barrier);
    return NULL;
}

static void *worker_beta(void *arg) {
    (void)arg;
    pthread_barrier_wait(&barrier);
    beta_before_access();
    beta_touch(2);
    pthread_barrier_wait(&barrier);
    return NULL;
}

int main(int argc, char **argv) {
    const char *order = argc > 1 ? argv[1] : "ab";
    void *(*first)(void *) =
        strcmp(order, "ba") == 0 ? worker_beta : worker_alpha;
    void *(*second)(void *) =
        strcmp(order, "ba") == 0 ? worker_alpha : worker_beta;

    pthread_barrier_init(&barrier, NULL, 2);
    pthread_t t1;
    pthread_t t2;
    pthread_create(&t1, NULL, first, NULL);
    pthread_create(&t2, NULL, second, NULL);
    pthread_join(t1, NULL);
    pthread_join(t2, NULL);
    pthread_barrier_destroy(&barrier);
    return 0;
}
