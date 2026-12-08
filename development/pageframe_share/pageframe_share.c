#define _GNU_SOURCE

#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define PAGE_SIZE 4096

static const unsigned char ORIGINAL_BYTE = 0x41;
static const unsigned char CHANGED_BYTE = 0x42;

static void *map_page(void)
{
    void *address = mmap(NULL, PAGE_SIZE, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (address == MAP_FAILED) {
        fprintf(stderr, "mmap failed: %s\n", strerror(errno));
        exit(1);
    }
    return address;
}

static void checkpoint(const char *name, pid_t pid)
{
    printf("CHECKPOINT %s pid=%d\n", name, (int)pid);
    fflush(stdout);
    raise(SIGSTOP);
}

int main(void)
{
    int ready[2];
    pid_t child;

    unsigned char *shared = map_page();
    unsigned char *control = map_page();
    unsigned char *kept = map_page();
    unsigned char *unresident = map_page();

    shared[0] = ORIGINAL_BYTE;
    control[0] = ORIGINAL_BYTE;
    kept[0] = ORIGINAL_BYTE;
    /* unresident deliberately remains untouched: no PTE is populated. */

    if (pipe(ready) != 0) {
        fprintf(stderr, "pipe failed: %s\n", strerror(errno));
        return 1;
    }

    child = fork();
    if (child < 0) {
        fprintf(stderr, "fork failed: %s\n", strerror(errno));
        return 1;
    }

    if (child == 0) {
        close(ready[0]);

        /* Same virtual address and same content, but a distinct physical page. */
        if (munmap(control, PAGE_SIZE) != 0 ||
            mmap(control, PAGE_SIZE, PROT_READ | PROT_WRITE,
                 MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0) != control) {
            fprintf(stderr, "child remap failed: %s\n", strerror(errno));
            _exit(1);
        }
        control[0] = ORIGINAL_BYTE;

        if (write(ready[1], "R", 1) != 1) {
            _exit(1);
        }
        close(ready[1]);

        checkpoint("shared-and-control", getpid());

        shared[0] = CHANGED_BYTE;
        shared[0] = ORIGINAL_BYTE;
        control[0] = CHANGED_BYTE;
        control[0] = ORIGINAL_BYTE;

        checkpoint("after-write-back", getpid());
        checkpoint("before-exit", getpid());

        printf("CHILD_EXIT pid=%d\n", (int)getpid());
        fflush(stdout);
        _exit(0);
    }

    close(ready[1]);
    char marker;
    if (read(ready[0], &marker, 1) != 1) {
        fprintf(stderr, "read failed: %s\n", strerror(errno));
        return 1;
    }
    close(ready[0]);

    printf("PIDS parent=%d child=%d\n", (int)getpid(), (int)child);
    printf("PAGES shared=%p control=%p kept=%p unresident=%p\n",
           shared, control, kept, unresident);
    fflush(stdout);

    if (waitpid(child, NULL, 0) < 0) {
        fprintf(stderr, "waitpid failed: %s\n", strerror(errno));
        return 1;
    }

    printf("CHILD_REAPED pid=%d\n", (int)child);
    fflush(stdout);
    checkpoint("after-exit", getpid());
    return 0;
}
