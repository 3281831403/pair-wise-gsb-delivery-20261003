from pycachegen import (
    CacheConfig,
    CacheWrapper,
    ReplacementPolicies,
    WritePolicies,
)

from .tb_utils import CacheWrapperBenchHelper, run_bench


# Regression testbench: a write-back cache with a block size greater than 1 and a write
# buffer must still complete a flush. The write buffer has to drain its buffered writes
# before forwarding the flush to the backend instead of stalling on flush_done forever.
def test():
    dut = CacheWrapper(
        num_ports=1,
        byte_size=8,
        address_width=8,
        cache_configs=[
            CacheConfig(
                data_width=16,
                num_ways=2,
                num_sets=4,
                replacement_policy=ReplacementPolicies.FIFO,
                write_policy=WritePolicies.WRITE_BACK,
                write_allocate=True,
                block_size=4,
                write_buffer_size=4,
            )
        ],
        main_memory_data_width=32,
    )

    helper = CacheWrapperBenchHelper(dut)

    async def bench(ctx):
        # create dirty lines that get buffered in the write buffer
        for offset, value in enumerate((0x1000, 0x1001, 0x1002, 0x1003, 0x1004)):
            await helper.write(ctx, offset * 4, value, False)

        # this used to hang because the write buffer never handled flush/flush_done
        await helper.flush(ctx)

        # all written values must still be readable after the flush
        for offset, value in enumerate((0x1000, 0x1001, 0x1002, 0x1003, 0x1004)):
            await helper.read(ctx, offset * 4, value, True)

    run_bench(dut=dut, bench=bench, vcd_filename="cache_wrapper_tb_35.vcd")
