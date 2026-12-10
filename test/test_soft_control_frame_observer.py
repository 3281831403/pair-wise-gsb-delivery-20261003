#
# This file is part of LitePCIe.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import shutil
import subprocess

import pytest

from migen import *

from litex.gen.fhdl import verilog

from litepcie.phy.soft.common import STP, SDP, END, EDB, SKP
from litepcie.phy.soft.dll.dllp import DLLP_ACK
from litepcie.phy.soft.dll.framing import (
    ControlFrameObserver,
    RXFramer,
    FRAME_OBS_IDLE,
    FRAME_OBS_IN_FRAME,
    FRAME_OBS_ABORT,
    FRAME_OBS_DONE,
    FRAME_PARSER_IDLE,
    FRAME_PARSER_DLLP,
)

from test.model.soft.common import symbols_to_words
from test.model.soft.dll import dllp_frame, dllp_value


def run_observer(schedule, extra_cycles=8):
    """Drive ``(word, gap_cycles_after_word)`` schedule and sample the observer."""
    dut = ControlFrameObserver()
    records = []
    gap_samples = []
    final = {}

    def generator():
        cycle = 0
        yield dut.sink.valid.eq(0)
        yield

        for word, gap in schedule:
            data, ctrl = word
            yield dut.sink.data.eq(data)
            yield dut.sink.ctrl.eq(ctrl)
            yield dut.sink.valid.eq(1)
            yield  # Edge that accepts the word.
            # Drop valid before the next edge so the registered result is committed and read once.
            yield dut.sink.valid.eq(0)
            yield  # Result edge; the observer sees no second accepted beat.
            cycle += 1
            records.append({
                "cycle": cycle,
                "ready": (yield dut.sink.ready),
                "state": (yield dut.state),
                "parser": (yield dut.parser_state),
                "start": (yield dut.start),
                "done": (yield dut.done),
                "abort": (yield dut.abort),
                "start_count": (yield dut.start_count),
                "frame_count": (yield dut.frame_count),
                "abort_count": (yield dut.abort_count),
                "kind": (yield dut.kind),
                "code": (yield dut.last_code),
                "code_k": (yield dut.last_code_k),
                "control_frame": (yield dut.control_frame),
                "control_frame_valid": (yield dut.control_frame_valid),
                "last_control_frame": (yield dut.last_control_frame),
                "waiting": (yield dut.waiting),
            })

            if gap:
                gap_samples.append({
                    "cycle": cycle + 1,
                    "state": (yield dut.state),
                    "parser": (yield dut.parser_state),
                    "waiting": (yield dut.waiting),
                    "start_count": (yield dut.start_count),
                    "frame_count": (yield dut.frame_count),
                    "abort_count": (yield dut.abort_count),
                })
                for _ in range(gap - 1):
                    yield

        yield dut.sink.valid.eq(0)
        for _ in range(extra_cycles):
            yield
        final.update({
            "state": (yield dut.state),
            "parser": (yield dut.parser_state),
            "start_count": (yield dut.start_count),
            "frame_count": (yield dut.frame_count),
            "control_frame_count": (yield dut.control_frame_count),
            "abort_count": (yield dut.abort_count),
            "last_control_frame": (yield dut.last_control_frame),
            "start_pulse": (yield dut.start),
            "done_pulse": (yield dut.done),
            "abort_pulse": (yield dut.abort),
        })

    run_simulation(dut, generator())
    return dut, records, gap_samples, final


def run_continuous_observer(words):
    """Drive words back-to-back and collect one-cycle-delayed pulse results."""
    dut = ControlFrameObserver()
    completed = []
    pulse_samples = []
    finished = False
    final = {}

    def driver():
        nonlocal finished
        yield dut.sink.valid.eq(0)
        yield
        for data, ctrl in words:
            yield dut.sink.data.eq(data)
            yield dut.sink.ctrl.eq(ctrl)
            yield dut.sink.valid.eq(1)
            yield
        yield dut.sink.valid.eq(0)
        for _ in range(8):
            yield
        final.update({
            "start_count": (yield dut.start_count),
            "frame_count": (yield dut.frame_count),
            "control_frame_count": (yield dut.control_frame_count),
            "abort_count": (yield dut.abort_count),
            "state": (yield dut.state),
        })
        finished = True

    def monitor():
        cycle = 0
        while not finished:
            yield
            cycle += 1
            pulse_samples.append({
                "cycle": cycle,
                "start": (yield dut.start),
                "done": (yield dut.done),
                "abort": (yield dut.abort),
                "ready": (yield dut.sink.ready),
            })
            if (yield dut.done):
                completed.append((yield dut.last_control_frame))

    run_simulation(dut, [driver(), monitor()])
    return dut, completed, pulse_samples, final


def dllp_schedule(seq, gap_after_first=False, gap=40):
    symbols = dllp_frame(DLLP_ACK, seq=seq)
    words = symbols_to_words(symbols)
    schedule = [(word, 0) for word in words]
    if gap_after_first:
        schedule[0] = (words[0], gap)
    return schedule, dllp_value(DLLP_ACK, seq=seq)


def run_rxframer_observer(symbols):
    dut = RXFramer()
    words = symbols_to_words(symbols) + [(0, 0)] * 4
    result = {}

    def generator():
        yield dut.tlp.ready.eq(1)
        for data, ctrl in words:
            yield dut.sink.data.eq(data)
            yield dut.sink.ctrl.eq(ctrl)
            yield dut.sink.valid.eq(1)
            yield
            while not (yield dut.sink.ready):
                yield
        yield dut.sink.valid.eq(0)
        for _ in range(32):
            yield
        result.update({
            "state": (yield dut.frame_state),
            "start_count": (yield dut.start_count),
            "frame_count": (yield dut.frame_count),
            "control_frame_count": (yield dut.control_frame_count),
            "abort_count": (yield dut.abort_count),
            "observer_frame": (yield dut.control_frame),
            "rx_dllp": (yield dut.dllp),
        })

    run_simulation(dut, generator())
    return dut, result


class TestControlFrameObserver:
    def test_boundary_values_need_context_and_held_result(self):
        # The same numeric boundary codes with K bits clear are ordinary data, not boundaries.
        fake_codes = [(STP.value, 0), (SDP.value, 0), (END.value, 0), (EDB.value, 0)]
        idle = [(0x00, 0)] * 4
        dllp_symbols = dllp_frame(DLLP_ACK, seq=0x123)
        words = symbols_to_words(fake_codes + idle + dllp_symbols)
        schedule = [(word, 0) for word in words]
        # Stall inside the legal DLLP, between SDP/first bytes and the final bytes/END.
        schedule[2] = (words[2], 40)
        expected_dllp = dllp_value(DLLP_ACK, seq=0x123)

        _, records, gaps, final = run_observer(schedule)

        assert records[0]["state"] == FRAME_OBS_IDLE
        assert records[0]["start"] == 0
        assert records[0]["done"] == 0
        assert records[0]["abort"] == 0
        assert records[1]["state"] == FRAME_OBS_IDLE
        assert records[1]["frame_count"] == 0

        first_dllp_word = records[2]
        assert first_dllp_word["start"] == 1
        assert first_dllp_word["kind"] == 1
        assert first_dllp_word["parser"] == FRAME_PARSER_DLLP
        assert first_dllp_word["start_count"] == 1

        assert len(gaps) == 1
        gap = gaps[0]
        assert gap["waiting"] == 1
        assert gap["parser"] == FRAME_PARSER_DLLP
        assert gap["state"] == FRAME_OBS_IN_FRAME
        assert (gap["start_count"], gap["frame_count"], gap["abort_count"]) == (1, 0, 0)

        last_dllp_word = records[3]
        assert last_dllp_word["done"] == 1
        assert last_dllp_word["state"] == FRAME_OBS_DONE
        assert last_dllp_word["parser"] == FRAME_PARSER_IDLE
        assert last_dllp_word["frame_count"] == 1
        assert last_dllp_word["control_frame_valid"] == 1
        assert last_dllp_word["last_control_frame"] == expected_dllp

        assert final["state"] == FRAME_OBS_DONE
        assert final["frame_count"] == 1
        assert final["control_frame_count"] == 1
        assert final["last_control_frame"] == expected_dllp
        assert final["start_pulse"] == 0
        assert final["done_pulse"] == 0
        assert final["abort_pulse"] == 0

    def test_shortest_abort_is_visible_at_start_and_recovery_is_fast(self):
        # STP followed by an unexpected K Symbol in the Sequence Number phase: the frame has no
        # payload, but both the start and the abort are observable.
        abort_word = symbols_to_words([(STP.value, 1), (END.value, 1), (0, 0), (0, 0)])[0]
        good_schedule, expected_dllp = dllp_schedule(0x0ABC)
        schedule = [(abort_word, 0)] + good_schedule

        _, records, _, final = run_observer(schedule)
        abort_record = records[0]
        good_start = records[1]
        good_end = records[2]

        assert abort_record["start"] == 1
        assert abort_record["abort"] == 1
        assert abort_record["state"] == FRAME_OBS_ABORT
        assert abort_record["parser"] == FRAME_PARSER_IDLE
        assert abort_record["start_count"] == 1
        assert abort_record["abort_count"] == 1
        assert abort_record["code"] == END.value
        assert abort_record["code_k"] == 1

        # The next definite SDP replaces the old failure code/context; no stale control code fills it.
        assert good_start["start"] == 1
        assert good_start["kind"] == 1
        assert good_start["state"] == FRAME_OBS_IN_FRAME
        assert good_start["code"] == SDP.value
        assert good_start["code_k"] == 1
        assert good_start["abort"] == 0
        assert good_start["cycle"] - abort_record["cycle"] <= 2

        assert good_end["done"] == 1
        assert good_end["last_control_frame"] == expected_dllp
        assert final["start_count"] == 2
        assert final["frame_count"] == 1
        assert final["control_frame_count"] == 1
        assert final["abort_count"] == 1
        assert final["state"] == FRAME_OBS_DONE

    def test_continuous_recovery_boundary_wait_is_bounded(self):
        abort_word = symbols_to_words([(STP.value, 1), (SKP.value, 1), (0, 0), (0, 0)])[0]
        good_words, expected_dllp = dllp_schedule(0x0456)
        words = [abort_word] + [word for word, _ in good_words]

        _, completed, pulses, final = run_continuous_observer(words)
        abort_cycles = [sample["cycle"] for sample in pulses if sample["abort"]]
        start_cycles = [sample["cycle"] for sample in pulses if sample["start"]]
        recovery_cycles = [cycle for cycle in start_cycles if cycle > abort_cycles[0]]

        assert len(abort_cycles) == 1
        assert recovery_cycles
        assert min(recovery_cycles) - abort_cycles[0] <= 2
        assert completed == [expected_dllp]
        assert final["start_count"] == 2
        assert final["frame_count"] == 1
        assert final["control_frame_count"] == 1
        assert final["abort_count"] == 1

    def test_rxframer_integration_preserves_dllp_encoding_and_held_value(self):
        abort_symbols = [(STP.value, 1), (END.value, 1), (0, 0), (0, 0)]
        good_symbols = dllp_frame(DLLP_ACK, seq=0x0789)
        expected_dllp = dllp_value(DLLP_ACK, seq=0x0789)

        _, result = run_rxframer_observer(abort_symbols + good_symbols)

        assert result["start_count"] == 2
        assert result["frame_count"] == 1
        assert result["control_frame_count"] == 1
        assert result["abort_count"] == 1
        assert result["state"] == FRAME_OBS_DONE
        assert result["observer_frame"] == expected_dllp
        assert result["rx_dllp"] == expected_dllp

    def test_back_to_back_same_width_accepts_one_word_per_cycle(self):
        symbols = []
        expected = []
        for seq in range(16):
            value = dllp_value(DLLP_ACK, seq=seq)
            expected.append(value)
            symbols += dllp_frame(DLLP_ACK, seq=seq)
        words = symbols_to_words(symbols)
        _, completed, pulses, final = run_continuous_observer(words)

        assert len(words) == 32
        assert all(sample["ready"] == 1 for sample in pulses)
        assert sum(sample["start"] for sample in pulses) == 16
        assert sum(sample["done"] for sample in pulses) == 16
        assert sum(sample["abort"] for sample in pulses) == 0
        assert final["start_count"] == 16
        assert final["frame_count"] == 16
        assert final["control_frame_count"] == 16
        assert final["abort_count"] == 0

        assert completed == expected

    def test_generated_verilog_compiles_with_icarus(self, tmp_path):
        icarus = shutil.which("iverilog")
        if icarus is None:
            pytest.skip("Icarus Verilog is required")

        smoke = tmp_path / "smoke.v"
        smoke.write_text("module smoke; endmodule\n")
        smoke_result = subprocess.run(
            [icarus, "-g2012", "-o", str(tmp_path / "smoke_sim"), str(smoke)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        icarus_usable = smoke_result.returncode == 0
        icarus_skip_reason = smoke_result.stderr.strip()

        wrapper = Module()
        wrapper.clock_domains.cd_sys = ClockDomain("sys")
        wrapper.submodules.observer = observer = ControlFrameObserver()
        ports = {
            "clk": wrapper.cd_sys.clk,
            "rst": wrapper.cd_sys.rst,
            "sink_valid": observer.sink.valid,
            "sink_ready": observer.sink.ready,
            "sink_data": observer.sink.data,
            "sink_ctrl": observer.sink.ctrl,
            "state": observer.state,
            "parser_state": observer.parser_state,
            "waiting": observer.waiting,
            "start": observer.start,
            "done": observer.done,
            "abort": observer.abort,
            "start_count": observer.start_count,
            "frame_count": observer.frame_count,
            "control_frame_count": observer.control_frame_count,
            "abort_count": observer.abort_count,
            "last_control_frame": observer.last_control_frame,
        }
        for name, signal in ports.items():
            signal.name_override = name

        verilog_path = tmp_path / "control_frame_observer.v"
        verilog.convert(wrapper, ios=set(ports.values()),
                        name="control_frame_observer").write(str(verilog_path))

        yosys = shutil.which("yosys")
        if yosys is not None:
            checked = subprocess.run(
                [yosys, "-p", f"read_verilog {verilog_path}; proc; opt; check"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert checked.returncode == 0, checked.stdout + checked.stderr
            assert "Found and reported 0 problems" in checked.stdout + checked.stderr

            stats = subprocess.run(
                [yosys, "-p", f"read_verilog {verilog_path}; proc; stat"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert stats.returncode == 0, stats.stdout + stats.stderr
            assert "$dlatch" not in stats.stdout + stats.stderr
        elif not icarus_usable:
            pytest.skip(f"No usable Verilog checker: Icarus failed: {icarus_skip_reason}")
        else:
            compiled = subprocess.run(
                [icarus, "-g2012", "-Wall", "-o", str(tmp_path / "observer"), str(verilog_path)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert compiled.returncode == 0, compiled.stdout + compiled.stderr
