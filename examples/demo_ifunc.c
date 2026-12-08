/*
 * demo_ifunc.c - self-contained GNU IFUNC test program.
 *
 * One public IFUNC entry name "diag_sum" resolves to two distinct
 * implementations chosen by a CPU-feature probe. An ordinary imported
 * symbol (puts) is called alongside it as the non-IFUNC control.
 *
 * Build on a Linux/ELF toolchain:
 *   cc -O2 -o demo_ifunc demo_ifunc.c
 * Then drive two QEMU runs with different -cpu features and collect traces
 * with ifunc_diag (see ifunc_diag/README.md).
 *
 * Public domain.
 */
#include <stdio.h>
#include <stdint.h>

typedef long (*sum_fn)(const long *, size_t);

static long sum_scalar(const long *data, size_t count) {
    long total = 0;
    for (size_t i = 0; i < count; ++i) {
        total += data[i];
    }
    return total;
}

__attribute__((target("sse4.2")))
static long sum_sse(const long *data, size_t count) {
    long total = 0;
    for (size_t i = 0; i < count; ++i) {
        total += data[i];
    }
    return total;
}

__attribute__((target("avx2")))
static long sum_avx2(const long *data, size_t count) {
    long total = 0;
    for (size_t i = 0; i < count; ++i) {
        total += data[i];
    }
    return total;
}

static int cpu_has_avx2(void) {
#if defined(__x86_64__)
    uint32_t eax = 7, ebx = 0, ecx = 0, edx = 0;
    __asm__ volatile("cpuid"
                     : "=a"(eax), "=b"(ebx), "=c"(ecx), "=d"(edx)
                     : "a"(eax), "c"(0));
    return (ebx & (1u << 5)) != 0; /* AVX2 bit */
#else
    return 0;
#endif
}

static sum_fn resolve_diag_sum(void) {
    if (cpu_has_avx2()) {
        return sum_avx2;
    }
    if (__builtin_cpu_supports("sse4.2")) {
        return sum_sse;
    }
    return sum_scalar;
}

long diag_sum(const long *data, size_t count)
    __attribute__((ifunc("resolve_diag_sum")));

int main(void) {
    const long data[] = {1, 2, 3, 4, 5, 6, 7, 8};
    long result = diag_sum(data, sizeof(data) / sizeof(data[0]));
    /* Plain imported control symbol exercised on every run. */
    puts("diag program starting");
    printf("diag_sum=%ld\n", result);
    return 0;
}
