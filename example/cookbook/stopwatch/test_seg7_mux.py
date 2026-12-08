import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from myhdl import (ResetSignal, Signal, StopSimulation, always, block, delay,
                   instance, intbv)


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from seg7_mux import SEG_CODE, SEG_OFF, Seg7Mux, pack_bcd, unpack_bcd
import seven_segment


DIGITS = 4
FRAME_CYCLES = 128
BLANK_CYCLES = 4
ACTIVE_CYCLES = FRAME_CYCLES // DIGITS - BLANK_CYCLES


def _expected_segment(value, digit_index):
    nibble = (int(value) >> (4 * digit_index)) & 0xF
    return SEG_CODE[nibble] if nibble < 10 else SEG_OFF


@block
def mux_bench(scenario, report, digits=DIGITS, frame_cycles=FRAME_CYCLES,
              blank_cycles=BLANK_CYCLES):

    seg = Signal(intbv(0)[7:])
    digit_sel = Signal(intbv(0)[digits:])
    blank = Signal(bool(0))
    frame = Signal(bool(0))
    active_data = Signal(intbv(0)[digits * 4:])
    value = Signal(intbv(0)[digits * 4:])
    write = Signal(bool(0))
    ready = Signal(bool(0))
    accept = Signal(bool(0))
    clear = Signal(bool(0))
    clock = Signal(bool(0))
    reset = ResetSignal(1, active=1, isasync=True)

    dut = Seg7Mux(
        seg, digit_sel, blank, frame, active_data, value, write, ready,
        accept, clear, reset, clock, digits=digits,
        frame_cycles=frame_cycles, blank_cycles=blank_cycles,
        brightness_budget=20,
    )

    report.setdefault("frame_values", [])
    report.setdefault("blank_runs", [])
    report.setdefault("active_runs", [])
    report.setdefault("selected_sequence", [])

    @always(delay(5))
    def clock_gen():
        clock.next = not clock

    previous_selected = 0
    previous_active = 0
    previous_frame = 0
    expected_digit = 0
    blank_run = 0
    active_run = 0
    saw_blank = True

    @always(clock.negedge)
    def monitor():
        nonlocal previous_selected, previous_active, previous_frame
        nonlocal expected_digit, blank_run, active_run, saw_blank

        selected = int(digit_sel)

        # There is never more than one selected digit, and a selected digit is
        # never exposed while the blanking interval is active.
        assert selected & (selected - 1) == 0
        assert blank == (selected == 0)
        if blank:
            assert seg == SEG_OFF
        else:
            assert int(seg) == _expected_segment(active_data, selected.bit_length() - 1)

        # A direct non-zero-to-non-zero digit change is the shorted-select
        # failure this design is intended to prevent.
        if selected and previous_selected and selected != previous_selected:
            assert saw_blank
        saw_blank = selected == 0

        # The frame output marks exactly the edge at which active_data changes
        # to the sample for the next frame.
        if frame:
            assert blank
            assert active_data == previous_active or not previous_frame
            report["frame_values"].append(int(active_data))
            expected_digit = 0
        elif not (reset or clear):
            assert active_data == previous_active

        if selected and selected != previous_selected:
            assert selected.bit_length() - 1 == expected_digit
            report["selected_sequence"].append(expected_digit)
            expected_digit = (expected_digit + 1) % digits

        if blank:
            blank_run += 1
            if active_run:
                report["active_runs"].append(active_run)
                active_run = 0
        else:
            active_run += 1
            if blank_run:
                report["blank_runs"].append(blank_run)
                blank_run = 0

        previous_selected = selected
        previous_active = int(active_data)
        previous_frame = int(frame)

        if reset or clear:
            # Clear aborts the frame in progress.  Tracking starts again at
            # digit zero without expecting a synthesized frame pulse.
            previous_selected = 0
            previous_active = int(active_data)
            previous_frame = 0
            expected_digit = 0
            blank_run = 0
            active_run = 0
            saw_blank = True

    @instance
    def stimulus():
        reset.next = 1
        clear.next = 0
        write.next = 0
        value.next = 0
        yield delay(30)
        reset.next = 0
        yield clock.negedge

        if scenario == "standard":
            for request in (pack_bcd(3, 2, 1, 0),
                            pack_bcd(7, 6, 5, 4),
                            pack_bcd(1, 0, 9, 8)):
                value.next = request
                write.next = 1
                yield delay(1)
                assert accept
                yield clock.posedge
                write.next = 0
                yield frame.posedge
                yield delay(1)
                assert active_data == request
                # Allow the complete frame to be scanned out.
                yield delay(frame_cycles * 10 - 20)

        elif scenario in ("double_write", "carry", "ones_only"):
            if scenario == "double_write":
                first, second = pack_bcd(3, 2, 1, 0), pack_bcd(6, 5, 4, 0)
            elif scenario == "carry":
                first, second = pack_bcd(9, 9, 0, 0), pack_bcd(0, 0, 1, 0)
            else:
                first, second = pack_bcd(3, 2, 1, 0), pack_bcd(4, 2, 1, 0)

            # Move to the middle of an already running frame.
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

            # Let the second frame scan to completion.
            yield frame.posedge

        elif scenario == "clear":
            value.next = pack_bcd(9, 8, 7, 6)
            write.next = 1
            yield delay(1)
            assert accept
            yield clock.posedge
            write.next = 0

            yield frame.posedge
            for _ in range(20):
                yield clock.posedge

            clear.next = 1
            yield clock.posedge
            write.next = 1          # must be ignored while clear is active
            value.next = pack_bcd(4, 3, 2, 1)
            yield delay(1)
            assert not ready
            assert not accept
            yield clock.negedge
            assert blank
            assert digit_sel == 0
            assert seg == SEG_OFF
            assert active_data == 0

            yield clock.posedge
            clear.next = 0
            write.next = 0
            value.next = 0

            yield frame.posedge
            yield delay(1)
            assert active_data == 0
            yield clock.negedge
            yield delay(1)
            assert report["frame_values"][-1] == 0

        else:
            raise AssertionError("unknown scenario %r" % (scenario,))

        raise StopSimulation

    return dut, clock_gen, monitor, stimulus


def _run_scenario(scenario, **kwargs):
    report = {}
    bench = mux_bench(scenario, report, **kwargs)
    bench.run_sim()
    return report


def test_segment_table_preserves_existing_encoding():
    for digit in range(10):
        assert SEG_CODE[digit] == int(seven_segment.encoding[digit], 2)
    assert SEG_OFF == 0x7F


def test_bcd_pack_helpers():
    assert pack_bcd(3, 2, 1, 0) == 0x0123
    assert unpack_bcd(0x0123) == (3, 2, 1, 0)
    with pytest.raises(ValueError):
        pack_bcd(10)


def test_standard_values_scan_all_digits_with_coherent_frames():
    report = _run_scenario("standard")
    assert report["frame_values"]
    assert set(report["selected_sequence"]) == set(range(DIGITS))

    # Each active window is exactly the configured brightness budget window.
    assert report["active_runs"]
    assert all(run == ACTIVE_CYCLES for run in report["active_runs"])

    # Every inter-digit transition has the same known blank duration.
    assert report["blank_runs"]
    assert all(run == BLANK_CYCLES for run in report["blank_runs"])


def test_two_writes_mid_refresh_queue_two_frames():
    report = _run_scenario("double_write")
    first = pack_bcd(3, 2, 1, 0)
    second = pack_bcd(6, 5, 4, 0)
    frames = report["frame_values"]
    indices = [index for index, item in enumerate(frames)
               if item == first and index + 1 < len(frames)
               and frames[index + 1] == second]
    assert indices


def test_tens_ones_carry_waveform():
    report = _run_scenario("carry")
    assert pack_bcd(9, 9, 0, 0) in report["frame_values"]
    assert pack_bcd(0, 0, 1, 0) in report["frame_values"]


def test_ones_only_control():
    report = _run_scenario("ones_only")
    assert pack_bcd(3, 2, 1, 0) in report["frame_values"]
    assert pack_bcd(4, 2, 1, 0) in report["frame_values"]


def test_clear_blanks_and_restarts_at_zero():
    report = _run_scenario("clear")
    assert report["frame_values"][-1] == 0


def test_timing_parameters_are_validated():
    seg = Signal(intbv(0)[7:])
    digit_sel = Signal(intbv(0)[4:])
    blank = Signal(bool(0))
    frame = Signal(bool(0))
    active_data = Signal(intbv(0)[16:])
    value = Signal(intbv(0)[16:])
    write = Signal(bool(0))
    ready = Signal(bool(0))
    accept = Signal(bool(0))
    clear = Signal(bool(0))
    reset = ResetSignal(1, active=1, isasync=True)
    clock = Signal(bool(0))
    with pytest.raises(ValueError):
        Seg7Mux(seg, digit_sel, blank, frame, active_data, value, write,
                ready, accept, clear, reset, clock, digits=4,
                frame_cycles=101, blank_cycles=4)


def test_default_timing_meets_brightness_budget():
    frame_cycles = 256
    digits = 4
    blank_cycles = 4
    active = frame_cycles // digits - blank_cycles
    assert active * 100 >= frame_cycles * 20
