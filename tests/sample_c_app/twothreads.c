#include <pthread.h>
#include <stdio.h>

/* Two worker threads walk the same recursive function. Every recursion
 * level declares locals with identical names, so a variable name plus a
 * frame level is not enough to identify a live object across stops.
 */

static volatile int sink;

static int recurse(int depth, int tag)
{
    int local_val = tag * 10 + depth;
    int marker = local_val + 1;
    if (depth > 0) {
        int inner = recurse(depth - 1, tag);
        sink = inner; /* bp_inner */
        return marker + inner;
    }
    sink = marker; /* bp_leaf */
    return marker;
}

static void *worker(void *arg)
{
    int tag = (int)(size_t)arg;
    int iter;
    for (iter = 0; iter < 30; iter++) {
        int round = recurse(2, tag * 1000 + iter);
        sink = round; /* bp_loop */
    }
    return NULL;
}

int main(void)
{
    pthread_t t1, t2;
    pthread_create(&t1, NULL, worker, (void *)1);
    pthread_create(&t2, NULL, worker, (void *)2);
    pthread_join(t1, NULL);
    pthread_join(t2, NULL);
    printf("done %d\n", sink);
    return 0;
}