#include <stdio.h>

#define PROGRESS_LINES 5000
#define HALFWAY_LINE 2500

/* breakpoint target, called once in the middle of the run */
void halfway(int i)
{
    printf("halfway %d\n", i);
}

int main(void)
{
    int sum = 0;
    for (int i = 0; i < PROGRESS_LINES; i++) {
        sum += i;
        printf("progress %d\n", i);
        if (i == HALFWAY_LINE) {
            halfway(i);
        }
    }
    /* the real result printed before exiting */
    printf("result %d\n", sum);
    return 0;
}
