import sys
import shutil
import subprocess
from pathlib import Path

from myhdl import (ResetSignal, Signal, StopSimulation, always, block, delay,
                   instance, intbv)


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from multiplexed_stopwatch import BcdDisplayMux, StopWatchMux
from seg7_mux import SEG_OFF, unpack_bcd
import seven_segment


@block
def bcd_display_bench(report):
    seg = Signal(intbv(0)[7:])
    digit_sel = Signal(intbv(0)[3:])
    blank = Signal(bool(0))
    frame = Signal(bool(0))
    active_data = Signal(intbv(0)[12:])
    tens = Signal(intbv(0)[4:])
    ones = Signal(intbv(0)[4:])
    tenths = Signal(intbv(0)[4:])
    sample = Signal(bool(0))
    ready = Signal(bool(0))
    accept = Signal(bool(0))
    clear = Signal(bool(0))
    clock = Signal(bool(0))
    reset = ResetSignal(1, active=1, isasync=True)

    dut = BcdDisplayMux(
        seg, digit_sel, blank, frame, active_data, tens, ones, tenths,
        sample, ready, accept, clear, reset, clock,
        frame_cycles=192, blank_cycles=4,
    )

    @always(delay(5))
    def clock_gen():
        clock.next = not clock

    @always(clock.negedge)
    def monitor():
        selected = int(digit_sel)
        assert selected & (selected - 1) == 0
        assert blank == (selected == 0)
        if blank:
            assert seg == SEG_OFF
        else:
            nibble = unpack_bcd(active_data, 3)[selected.bit_length() - 1]
            expected = int(seven_segment.encoding[nibble], 2)
            assert seg == expected
        if frame and not reset:
            report.append(int(active_data))

    @instance
    def stimulus():
        reset.next = 1
        clear.next = 0
        sample.next = 0
        yield delay(30)
        reset.next = 0
        yield clock.negedge

        tens.next, ones.next, tenths.next = 0, 9, 9
        sample.next = 1
        yield clock.posedge
        sample.next = 0
        yield frame.posedge
        yield delay(1)
        assert active_data == 0x099

        tens.next, ones.next, tenths.next = 1, 0, 0
        yield clock.negedge
        sample.next = 1
        yield clock.posedge
        sample.next = 0
        yield frame.posedge
        yield delay(1)
        assert active_data == 0x100

        tens.next, ones.next, tenths.next = 1, 0, 1
        yield clock.negedge
        sample.next = 1
        yield clock.posedge
        sample.next = 0
        yield frame.posedge
        yield delay(1)
        assert active_data == 0x101

        yield clock.negedge
        yield delay(1)
        raise StopSimulation

    return dut, clock_gen, monitor, stimulus


def test_bcd_display_wrapper_packs_stopwatch_digits():
    frames = []
    bench = bcd_display_bench(frames)
    bench.run_sim()
    assert 0x099 in frames
    assert 0x100 in frames
    assert 0x101 in frames


def test_stopwatch_mux_converts_to_verilog():
    build = HERE / ".build-stopwatch"
    shutil.rmtree(build, ignore_errors=True)
    build.mkdir()
    try:
        seg = Signal(intbv(0)[7:])
        digit_sel = Signal(intbv(0)[3:])
        blank = Signal(bool(0))
        frame = Signal(bool(0))
        active_data = Signal(intbv(0)[12:])
        ready = Signal(bool(0))
        accept = Signal(bool(0))
        startstop = Signal(bool(0))
        clear = Signal(bool(0))
        tick = Signal(bool(0))
        clock = Signal(bool(0))
        reset = ResetSignal(0, active=1, isasync=True)
        StopWatchMux(
            seg, digit_sel, blank, frame, active_data, ready, accept,
            startstop, clear, tick, clock, reset,
        ).convert(hdl="Verilog", path=str(build), name="stopwatch_mux",
                  testbench=False)
        assert (build / "stopwatch_mux.v").is_file()
        if shutil.which("yosys"):
            synth = subprocess.run(
                ["yosys", "-Q", "-p",
                 "read_verilog stopwatch_mux.v; synth -top stopwatch_mux; "
                 "select -assert-none t:$dlatch; stat"],
                cwd=build, capture_output=True, text=True, timeout=60,
                check=False,
            )
            assert synth.returncode == 0, synth.stdout + synth.stderr
            assert "Found and reported 0 problems" in synth.stdout
    finally:
        shutil.rmtree(build, ignore_errors=True)


@block
def stopwatch_bench(frames):
    seg = Signal(intbv(0)[7:])
    digit_sel = Signal(intbv(0)[3:])
    blank = Signal(bool(0))
    frame = Signal(bool(0))
    active_data = Signal(intbv(0)[12:])
    ready = Signal(bool(0))
    accept = Signal(bool(0))
    startstop = Signal(bool(1))
    clear = Signal(bool(0))
    tick = Signal(bool(0))
    clock = Signal(bool(0))
    reset = ResetSignal(1, active=1, isasync=True)

    dut = StopWatchMux(
        seg, digit_sel, blank, frame, active_data, ready, accept, startstop,
        clear, tick, clock, reset, frame_cycles=96, blank_cycles=4,
    )

    @always(delay(5))
    def clock_gen():
        clock.next = not clock

    @always(delay(50))
    def tick_gen():
        tick.next = not tick

    @always(clock.negedge)
    def monitor():
        selected = int(digit_sel)
        assert selected & (selected - 1) == 0
        assert blank == (selected == 0)
        if blank:
            assert seg == SEG_OFF
        if frame and not reset:
            frames.append(int(active_data))

    @instance
    def stimulus():
        yield delay(30)
        reset.next = 0
        for _ in range(6):
            yield frame.posedge
        yield clock.negedge
        yield delay(1)
        raise StopSimulation

    return dut, clock_gen, tick_gen, monitor, stimulus


def test_stopwatch_mux_counts_on_one_shared_segment_bus():
    frames = []
    bench = stopwatch_bench(frames)
    bench.run_sim()
    assert frames
    assert any(value != 0 for value in frames)
    for value in frames:
        assert all(digit < 10 for digit in unpack_bcd(value, 3))
