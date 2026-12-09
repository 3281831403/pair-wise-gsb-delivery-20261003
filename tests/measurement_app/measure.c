/*
 * Benign measurement target.
 *
 * Three independent globals are sampled by the debugger as separate reads:
 *   g_sample_id  - monotonically increasing acquisition number
 *   g_clock_ticks - monotonically increasing clock
 *   g_sensor_value - synthetic sensor reading
 *
 * The program only mutates its own memory and never reads any debugger state.
 */

#include <stdint.h>
#include <stdio.h>

volatile uint32_t g_sample_id = 0;
volatile uint32_t g_clock_ticks = 0;
volatile uint32_t g_sensor_value = 1000;

/*
 * A stable symbol at which breakpoints can be set repeatedly.  Every pass is a
 * distinct real stop even though address and symbol are identical.
 */
void __attribute__((noinline)) measurement_landmark(void)
{
    /* Intentionally empty: the halt location, not side effects, matters. */
}

int main(void)
{
    for (uint32_t iteration = 0; iteration < 8; iteration++) {
        g_sample_id = iteration + 1;
        g_clock_ticks = 1000u + iteration * 7u;
        g_sensor_value = 5000u + iteration * 13u;
        measurement_landmark();
        printf(
            "sample=%u clock=%u sensor=%u\n",
            g_sample_id,
            g_clock_ticks,
            g_sensor_value
        );
    }
    return 0;
}
