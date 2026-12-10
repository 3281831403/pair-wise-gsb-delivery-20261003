from amaranth.sim import Simulator

from pycachegen import (
    ArbitrationScheme,
    CacheConfig,
    CacheWrapper,
    ReplacementPolicies,
    WritePolicies,
)


def _run_wide_two_line_case(
    memory_value,
    *,
    num_ports=2,
    write_buffer_size=0,
    data_width=8,
    block_size=4,
    main_memory_data_width=64,
    address_width=6,
    num_sets=2,
    addresses=(2, 6),
):
    dut = CacheWrapper(
        num_ports=num_ports,
        arbitration_scheme=ArbitrationScheme.PRIORITY,
        byte_size=8,
        address_width=address_width,
        cache_configs=[
            CacheConfig(
                data_width=data_width,
                num_ways=1,
                num_sets=num_sets,
                replacement_policy=ReplacementPolicies.FIFO,
                write_policy=WritePolicies.WRITE_THROUGH,
                write_allocate=False,
                block_size=block_size,
                write_buffer_size=write_buffer_size,
            ),
        ],
        main_memory_data_width=main_memory_data_width,
    )

    result = {
        "events": {port: [] for port in range(num_ports)},
        "samples": {port: [] for port in range(num_ports)},
        "physical_reads": [],
        "valid_when_other_first": {},
    }
    previous_valid = {port: 0 for port in range(num_ports)}

    async def bench(ctx):
        ctx.set(dut.main_memory.data_memory.data[0], memory_value)

        for port, address in enumerate(addresses):
            if port >= num_ports:
                continue
            interface = getattr(dut, f"fe_{port}")
            ctx.set(interface.address, address)
            ctx.set(interface.write_strobe, 0)
            ctx.set(interface.request_valid, 1)

        for cycle in range(60):
            for port in range(num_ports):
                interface = getattr(dut, f"fe_{port}")
                valid = ctx.get(interface.read_data_valid)
                data = ctx.get(interface.read_data)
                result["samples"][port].append((cycle, valid, data))
                if valid and not previous_valid[port]:
                    result["events"][port].append((cycle, data))
                    other = 1 - port if num_ports == 2 else None
                    if other is not None:
                        result["valid_when_other_first"][port] = ctx.get(
                            getattr(dut, f"fe_{other}").read_data_valid
                        )
                previous_valid[port] = valid

            memory_interface = dut.main_memory.fe
            if (
                ctx.get(memory_interface.request_valid)
                and ctx.get(memory_interface.port_ready)
                and ctx.get(memory_interface.write_strobe) == 0
            ):
                result["physical_reads"].append(
                    (cycle, ctx.get(memory_interface.address))
                )

            await ctx.tick()
            if cycle == 0:
                for port in range(num_ports):
                    ctx.set(getattr(dut, f"fe_{port}").request_valid, 0)

    simulator = Simulator(dut)
    simulator.add_clock(1e-6)
    simulator.add_testbench(bench)
    simulator.run()
    return result


def _assert_independent_pair(result, expected_first, expected_second):
    first_events = result["events"][0]
    second_events = result["events"][1]

    assert len(first_events) == 1
    assert len(second_events) == 1

    first_cycle, first_data = first_events[0]
    second_cycle, second_data = second_events[0]
    assert first_data == expected_first
    assert second_data == expected_second
    assert first_cycle != second_cycle
    assert result["valid_when_other_first"][0] == 0

    for cycle, valid, data in result["samples"][0]:
        if cycle >= first_cycle:
            assert valid == 1
            assert data == expected_first

    for cycle, valid, data in result["samples"][1]:
        if cycle >= second_cycle:
            assert valid == 1
            assert data == expected_second

    assert len(result["physical_reads"]) == 1
    assert result["physical_reads"][0][1] == 0


def test_wide_return_two_narrow_lines_have_independent_completions():
    distinct = _run_wide_two_line_case(0x0706050403020100)
    _assert_independent_pair(distinct, 0x02, 0x06)

    equal_bytes = _run_wide_two_line_case(0xAAAAAAAAAAAAAAAA)
    _assert_independent_pair(equal_bytes, 0xAA, 0xAA)

    with_write_buffer = _run_wide_two_line_case(
        0x0706050403020100, write_buffer_size=4
    )
    _assert_independent_pair(with_write_buffer, 0x02, 0x06)

    narrow_lines = _run_wide_two_line_case(
        0xAAAABBBB,
        data_width=16,
        block_size=1,
        main_memory_data_width=32,
        address_width=8,
        num_sets=2,
        addresses=(0, 1),
    )
    _assert_independent_pair(narrow_lines, 0xBBBB, 0xAAAA)

    equal_narrow_lines = _run_wide_two_line_case(
        0xAAAAAAAA,
        data_width=16,
        block_size=1,
        main_memory_data_width=32,
        address_width=8,
        num_sets=2,
        addresses=(0, 1),
    )
    _assert_independent_pair(equal_narrow_lines, 0xAAAA, 0xAAAA)

    single = _run_wide_two_line_case(0x0706050403020100, num_ports=1)
    assert len(single["events"][0]) == 1
    assert single["events"][0][0][1] == 0x02
    assert len(single["physical_reads"]) == 1
    assert single["physical_reads"][0][1] == 0
