"""Capture the two required display-update waveforms.

Run from this directory:

    python capture_waveforms.py

The resulting VCDs show ``digit_sel``, ``seg``, ``blank``, ``frame``,
``active_data`` and the control-port handshake.  Trace all internal state too;
this is intentionally a debug/verification script, not synthesis input.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from myhdl import (ResetSignal, Signal, StopSimulation, always, block, delay,
                   instance, intbv)

from seg7_mux import Seg7Mux, pack_bcd


FRAME_CYCLES = 128
BLANK_CYCLES = 4
DIGITS = 4


@block
def capture_bench(first, second, frame_cycles=FRAME_CYCLES,
                  blank_cycles=BLANK_CYCLES):
    seg = Signal(intbv(0)[7:])
    digit_sel = Signal(intbv(0)[DIGITS:])
    blank = Signal(bool(0))
    frame = Signal(bool(0))
    active_data = Signal(intbv(0)[DIGITS * 4:])
    value = Signal(intbv(0)[DIGITS * 4:])
    write = Signal(bool(0))
    ready = Signal(bool(0))
    accept = Signal(bool(0))
    clear = Signal(bool(0))
    clock = Signal(bool(0))
    reset = ResetSignal(1, active=1, isasync=True)

    dut = Seg7Mux(
        seg, digit_sel, blank, frame, active_data, value, write, ready,
        accept, clear, reset, clock, digits=DIGITS,
        frame_cycles=frame_cycles, blank_cycles=blank_cycles,
        brightness_budget=20,
    )

    @always(delay(5))
    def clock_gen():
        clock.next = not clock

    @instance
    def stimulus():
        reset.next = 1
        clear.next = 0
        write.next = 0
        value.next = 0
        yield delay(30)
        reset.next = 0
        yield clock.negedge

        # Let one frame establish a known baseline, then place the two
        # requests in the middle of the following frame.
        yield frame.posedge
        for _ in range(20):
            yield clock.posedge

        value.next = first
        write.next = 1
        yield delay(1)
        assert accept
        yield clock.posedge
        write.next = 0

        yield clock.negedge
        value.next = second
        write.next = 1
        yield delay(1)
        assert accept
        yield clock.posedge
        write.next = 0

        yield frame.posedge
        yield delay(1)
        assert active_data == first

        yield frame.posedge
        yield delay(1)
        assert active_data == second

        # Finish the second complete frame.
        yield frame.posedge
        raise StopSimulation

    return dut, clock_gen, stimulus


def capture(filename, first, second):
    bench = capture_bench(pack_bcd(*first), pack_bcd(*second))
    bench.config_sim(trace=True, directory=str(HERE / "waves"),
                     filename=filename, tracebackup=False)
    bench.run_sim()


def main():
    waves = HERE / "waves"
    waves.mkdir(exist_ok=True)
    # tens and ones both carry: 0099 -> 0100
    capture("tens_ones_carry", (9, 9, 0, 0), (0, 0, 1, 0))
    # control case: only the ones digit changes: 0123 -> 0124
    capture("ones_only", (3, 2, 1, 0), (4, 2, 1, 0))
    print("Wrote %s and %s" % (
        waves / "tens_ones_carry.vcd",
        waves / "ones_only.vcd",
    ))


if __name__ == "__main__":
    main()
