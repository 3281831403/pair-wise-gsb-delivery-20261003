"""Shared simulation helpers for the narrow-normalizer test suite."""

from myhdl import (
    ResetSignal,
    Signal,
    StopSimulation,
    always,
    block,
    delay,
    instance,
    modbv,
)

from .narrow_normalizer import narrow_normalizer
from .reference import normalize_narrow


def make_signals(width, out_width):
    shift_bits = max(1, width.bit_length())
    return dict(
        clock=Signal(bool(0)),
        reset=ResetSignal(0, active=1, isasync=False),
        in_data=Signal(modbv(0)[width:]),
        in_valid=Signal(bool(0)),
        in_ready=Signal(bool(0)),
        out_data=Signal(modbv(0)[out_width:]),
        out_shift=Signal(modbv(0)[shift_bits:]),
        out_sticky=Signal(bool(0)),
        out_zero=Signal(bool(0)),
        out_valid=Signal(bool(0)),
        out_ready=Signal(bool(1)),
    )


@block
def stream_tb(width, out_width, values, ready_schedule, collected, period=10):
    """Drive ``values`` through the DUT and record output transactions.

    ``ready_schedule`` maps the zero-based index of an output word to the
    number of read-side stall cycles inserted before that word is accepted.
    The output stays valid and frozen throughout the stall, so data, shift
    and sticky remain bound to the same transaction.
    """
    sig = make_signals(width, out_width)
    half = delay(period // 2)
    schedule = dict(ready_schedule)

    dut = narrow_normalizer(out_width=out_width, **sig)

    @always(half)
    def clock_gen():
        sig["clock"].next = not sig["clock"]

    @instance
    def driver():
        yield sig["clock"].negedge
        sig["reset"].next = 1
        yield sig["clock"].negedge
        sig["reset"].next = 0
        yield sig["clock"].negedge

        for value in values:
            sig["in_data"].next = value
            sig["in_valid"].next = 1
            yield sig["clock"].negedge
            while not sig["in_ready"]:
                yield sig["clock"].negedge
            sig["in_valid"].next = 0
        yield sig["clock"].negedge

    @instance
    def reader():
        stalls_left = 0
        while len(collected) < len(values):
            index = len(collected)
            if sig["out_valid"] and stalls_left == 0:
                if index in schedule and schedule[index] > 0:
                    stalls_left = schedule[index]
                    sig["out_ready"].next = 0
                else:
                    sig["out_ready"].next = 1
            if stalls_left > 0:
                stalls_left -= 1
                if stalls_left == 0:
                    sig["out_ready"].next = 1
            yield sig["clock"].posedge
            yield delay(1)
            if sig["out_valid"] and sig["out_ready"]:
                collected.append(
                    (
                        int(sig["out_data"]),
                        int(sig["out_shift"]),
                        int(sig["out_sticky"]),
                        int(sig["out_zero"]),
                    )
                )
        raise StopSimulation

    return dut, clock_gen, driver, reader


def expected_sequence(values, width, out_width):
    expected = []
    for value in values:
        zero, shift, data, sticky = normalize_narrow(value, width, out_width)
        expected.append((data, shift, int(sticky), int(zero)))
    return expected
