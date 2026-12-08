from myhdl import (
    ResetSignal, Signal, StopSimulation, always, always_seq, block, delay,
    instance, modbv,
)
from narrow_normalizer import narrow_normalizer
from narrow_normalizer.testing import expected_sequence


@block
def throughput_tb(width, out_width, count, record):
    sb = max(1, width.bit_length())
    clock = Signal(bool(0))
    reset = ResetSignal(0, active=1, isasync=False)
    in_data = Signal(modbv(0)[width:]); in_valid = Signal(bool(0)); in_ready = Signal(bool(0))
    out_data = Signal(modbv(0)[out_width:]); out_shift = Signal(modbv(0)[sb:])
    out_sticky = Signal(bool(0)); out_zero = Signal(bool(0))
    out_valid = Signal(bool(0)); out_ready = Signal(bool(1))
    cycle = Signal(modbv(0)[16:])
    accept_cycles = []
    emit_cycles = []

    dut = narrow_normalizer(clock, reset, in_data, in_valid, in_ready,
        out_data, out_shift, out_sticky, out_zero, out_valid, out_ready, out_width)

    values = [(0x9E3779B9 * (i + 1)) & ((1 << width) - 1) for i in range(count)]

    @always(delay(5))
    def clock_gen():
        clock.next = not clock

    @always_seq(clock.posedge, reset=reset)
    def measure():
        cycle.next = cycle + 1
        if in_valid and in_ready:
            accept_cycles.append(int(cycle))
        if out_valid and out_ready:
            emit_cycles.append(int(cycle))

    @instance
    def driver():
        yield clock.negedge
        reset.next = 1
        yield clock.negedge
        reset.next = 0
        yield clock.negedge
        out_ready.next = 1
        for value in values:
            in_data.next = value
            in_valid.next = 1
            yield clock.posedge
            while not in_ready:
                yield clock.posedge
        in_valid.next = 0
        yield clock.negedge

    @instance
    def monitor():
        while len(record) < count:
            yield clock.posedge
            yield delay(1)
            if out_valid and out_ready:
                record.append((int(out_data), int(out_shift),
                               int(out_sticky), int(out_zero)))
        for first, second in zip(accept_cycles, accept_cycles[1:]):
            assert second - first == 1, accept_cycles
        for first, second in zip(emit_cycles, emit_cycles[1:]):
            assert second - first == 1, emit_cycles
        assert emit_cycles[0] - accept_cycles[0] == 2
        record.append(tuple(values))
        raise StopSimulation

    return dut, clock_gen, measure, driver, monitor


def test_fixed_latency_and_full_throughput_wide():
    record = []
    throughput_tb(32, 8, 40, record).run_sim()
    values = list(record.pop())
    assert len(record) == 40
    assert record == expected_sequence(values, 32, 8)
