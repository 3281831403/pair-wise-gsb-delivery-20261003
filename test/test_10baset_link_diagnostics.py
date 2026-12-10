#
# This file is part of LiteEth.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from migen import Signal, run_simulation

from liteeth.phy.serial.baset import LiteEthPHY10BASET, LiteEthPHY10BASETLinkMonitor
from test.rtl_helpers import rtl_available, run_iverilog
from test.test_10baset import PREAMBLE, collect_frames, line_waveform, sample_waveform


def iverilog_works():
    if not rtl_available:
        return False
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "empty.v"
        output = Path(directory) / "empty.vvp"
        source.write_text("module empty; endmodule\n", encoding="utf-8")
        result = subprocess.run(
            ["iverilog", "-g2012", "-o", str(output), str(source)],
            capture_output=True, text=True, timeout=30)
        return result.returncode == 0 and output.exists()


rtl_test_available = iverilog_works()


class TestBASETLinkMonitor(unittest.TestCase):
    def test_separate_counts_sticky_readback_and_clear(self):
        dut = LiteEthPHY10BASETLinkMonitor(100e6)
        observed = {}

        def bench():
            yield dut.burst_active.eq(1)
            yield
            yield dut.link_pulse.eq(1)
            yield dut.activity.eq(1)
            yield dut.pulse_duration.eq(10)
            yield
            yield dut.link_pulse.eq(0)
            yield dut.activity.eq(0)
            yield dut.pulse_duration.eq(0)
            yield dut.burst_active.eq(0)
            for _ in range(5):
                yield
            observed["pulse"] = (
                (yield dut.link_pulse_count),
                (yield dut.last_pulse_duration),
                (yield dut.link_pulse_seen),
                (yield dut.activity_seen),
                (yield dut.quiet),
            )
            # A stuck-low line after the event must retain the prior activity history.
            for _ in range(20):
                yield
            observed["stuck_low"] = (
                (yield dut.link_pulse_count),
                (yield dut.link_pulse_seen),
                (yield dut.activity_seen),
                (yield dut.quiet),
            )
            yield dut.frame.eq(1)
            yield dut.activity.eq(1)
            yield
            yield dut.frame.eq(0)
            yield dut.activity.eq(0)
            for _ in range(5):
                yield
            observed["frame"] = (
                (yield dut.link_pulse_count),
                (yield dut.frame_count),
                (yield dut.frame_seen),
                (yield dut.activity_count),
            )
            yield dut.clear.eq(1)
            yield
            yield dut.clear.eq(0)
            for _ in range(3):
                yield
            observed["cleared"] = (
                (yield dut.link_pulse_count),
                (yield dut.frame_count),
                (yield dut.activity_count),
                (yield dut.activity_seen),
                (yield dut.link_pulse_seen),
                (yield dut.frame_seen),
                (yield dut.last_pulse_duration),
            )

        run_simulation(dut, bench())
        self.assertEqual(observed["pulse"], (1, 10, 1, 1, 1))
        self.assertEqual(observed["stuck_low"], (1, 1, 1, 1))
        self.assertEqual(observed["frame"], (1, 1, 1, 2))
        self.assertEqual(observed["cleared"], (0, 0, 0, 0, 0, 0, 0))

    def test_qualified_event_is_visible_within_two_cycles(self):
        dut = LiteEthPHY10BASETLinkMonitor(100e6)
        latency = None

        def bench():
            nonlocal latency
            cycle = 0
            for _ in range(10):
                yield
                cycle += 1
            yield dut.link_pulse.eq(1)
            yield dut.activity.eq(1)
            yield dut.pulse_duration.eq(7)
            while (yield dut.link_pulse_count) == 0 and cycle < 20:
                yield
                cycle += 1
            latency = cycle - 10
            yield dut.link_pulse.eq(0)
            yield dut.activity.eq(0)

        run_simulation(dut, bench())
        self.assertIsNotNone(latency)
        self.assertLessEqual(latency, 2)


class TestBASETLinkDiagnosticsCSR(unittest.TestCase):
    fields = (
        "burst_active", "quiet", "activity_seen", "link_pulse_seen", "frame_seen",
        "link_pulse_duration", "link_pulse_count",
    )

    def read_fields(self, dut):
        values = []
        for name in self.fields:
            values.append((yield getattr(dut._link_diagnostics.fields, name)))
        return tuple(values)

    def test_waveform_counts_reach_csr_and_clear(self):
        events = [
            ("idle", 1000), ("noise", 20), ("idle", 1000),
            ("nlp",), ("idle", 2000),
            ("frame", PREAMBLE + [0x5a], 300), ("idle", 2000),
        ]
        samples = sample_waveform(line_waveform(events), 1e9/100e6, phase=0.0, seed=0)
        pads = SimpleNamespace(tx=Signal(), tx_en=Signal(), rx=Signal())
        dut = LiteEthPHY10BASET(pads, 100e6, refclk_cd="sys", with_hw_init_reset=False)
        observed = {}
        received_frames = []
        for csr in dut.get_csrs():
            csr.finalize(32, "big")
            dut.submodules += csr

        def bench():
            for sample in samples:
                yield pads.rx.eq(sample)
                yield
            for _ in range(100):
                yield
            observed["diagnostics"] = yield from self.read_fields(dut)
            observed["link_up"] = (yield dut._status.fields.link_up)
            yield dut._link_control.storage.eq(1)
            for _ in range(5):
                yield
            yield dut._link_control.storage.eq(0)
            for _ in range(40):
                yield
            observed["cleared"] = yield from self.read_fields(dut)

        def collector():
            yield from collect_frames(dut.source, received_frames, 1, len(samples) + 400)

        run_simulation(dut, {"sys": [bench(), collector()]},
            clocks={"sys": 10, "eth_rx": 10, "eth_tx": 10})
        self.assertEqual(received_frames, [[0xd5, 0x5a]])
        diagnostics = dict(zip(self.fields, observed["diagnostics"]))
        self.assertEqual(diagnostics["link_pulse_count"], 1)
        self.assertEqual(diagnostics["link_pulse_duration"], 10)
        self.assertEqual(diagnostics["activity_seen"], 1)
        self.assertEqual(diagnostics["link_pulse_seen"], 1)
        self.assertEqual(diagnostics["frame_seen"], 1)
        self.assertEqual(diagnostics["quiet"], 1)
        self.assertEqual(observed["link_up"], 1)
        self.assertEqual(observed["cleared"], (0, 1, 0, 0, 0, 0, 0))


@unittest.skipUnless(rtl_test_available, "Working Icarus Verilog required")
class TestBASETLinkMonitorRTL(unittest.TestCase):
    def test_synthesizable_counter_and_clear(self):
        dut = LiteEthPHY10BASETLinkMonitor(100e6)
        run_iverilog(dut, {
            "activity": dut.activity,
            "link_pulse": dut.link_pulse,
            "frame": dut.frame,
            "pulse_duration": dut.pulse_duration,
            "burst_active": dut.burst_active,
            "clear": dut.clear,
        }, {
            "link_up": dut.link_up,
            "quiet": dut.quiet,
            "pending": dut.pending,
            "activity_count": dut.activity_count,
            "link_pulse_count": dut.link_pulse_count,
            "frame_count": dut.frame_count,
            "last_pulse_duration": dut.last_pulse_duration,
            "activity_seen": dut.activity_seen,
            "link_pulse_seen": dut.link_pulse_seen,
            "frame_seen": dut.frame_seen,
        }, '''
initial begin
    activity = 0; link_pulse = 0; frame = 0; pulse_duration = 0;
    burst_active = 0; clear = 0;
    repeat (4) @(negedge sys_clk);
    sys_rst = 0;
    @(negedge sys_clk);
    burst_active = 1;
    @(negedge sys_clk);
    link_pulse = 1; activity = 1; pulse_duration = 10;
    @(negedge sys_clk);
    link_pulse = 0; activity = 0; pulse_duration = 0; burst_active = 0;
    repeat (10) @(negedge sys_clk);
    if (link_pulse_count != 1 || last_pulse_duration != 10 ||
        link_pulse_seen != 1 || activity_seen != 1 || quiet != 1)
        $fatal(1, "NLP diagnostic did not reach outputs");
    frame = 1; activity = 1;
    @(negedge sys_clk);
    frame = 0; activity = 0;
    repeat (5) @(negedge sys_clk);
    if (frame_count != 1 || frame_seen != 1 || link_pulse_count != 1)
        $fatal(1, "Frame was counted as a link pulse");
    clear = 1;
    @(negedge sys_clk);
    clear = 0;
    repeat (5) @(negedge sys_clk);
    if (link_pulse_count != 0 || frame_count != 0 || activity_count != 0 ||
        activity_seen != 0 || link_pulse_seen != 0 || frame_seen != 0 ||
        last_pulse_duration != 0)
        $fatal(1, "Clear did not reset diagnostics");
    $finish;
end
''', cycles=1000)


if __name__ == "__main__":
    unittest.main()
