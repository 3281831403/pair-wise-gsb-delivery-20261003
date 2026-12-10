#
# This file is part of LiteSATA.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import inspect
import unittest

from migen import Module, Signal
from migen.sim import run_simulation

from litesata.common import primitives
from litesata.phy.ctrl import LiteSATAPHYCtrl, LiteSATAPHYLinkMonitor
from litesata.phy.ecp5sataphy import ECP5LiteSATAPHYCtrl


class PHYInterface:
    def __init__(self):
        self.ready          = Signal()
        self.tx_idle        = Signal()
        self.rx_idle        = Signal()
        self.rx_cdrhold     = Signal()
        self.rx_polarity    = Signal()
        self.tx_polarity    = Signal()
        self.tx_cominit_stb = Signal()
        self.tx_cominit_ack = Signal()
        self.rx_cominit_stb = Signal()
        self.tx_comwake_stb = Signal()
        self.tx_comwake_ack = Signal()
        self.rx_comwake_stb = Signal()


class CRGInterface:
    def __init__(self):
        self.tx_reset = Signal()
        self.rx_reset = Signal()


class DUT(Module):
    def __init__(self, with_early_align=False):
        self.trx = PHYInterface()
        self.crg = CRGInterface()
        ctrl_cls = ECP5LiteSATAPHYCtrl if with_early_align else LiteSATAPHYCtrl
        self.submodules.ctrl = ctrl_cls(self.trx, self.crg, clk_freq=1e6)


class TestPHYCtrl(unittest.TestCase):
    def test_constructor_keeps_legacy_positional_order(self):
        parameters = list(inspect.signature(LiteSATAPHYCtrl.__init__).parameters)
        self.assertEqual(parameters, [
            "self",
            "trx",
            "crg",
            "clk_freq",
        ])

    def run_early_align(self, with_early_align):
        dut    = DUT(with_early_align=with_early_align)
        result = {}

        def wait_high(signal):
            for _ in range(32):
                if (yield signal):
                    return
                yield
            self.fail("PHY controller handshake timed out")

        def generator():
            yield dut.trx.ready.eq(1)
            yield dut.trx.tx_cominit_ack.eq(1)
            yield dut.trx.tx_comwake_ack.eq(1)
            yield dut.trx.rx_idle.eq(0)

            yield from wait_high(dut.trx.tx_cominit_stb)
            yield
            while (yield dut.trx.tx_cominit_stb):
                yield

            yield dut.trx.rx_cominit_stb.eq(1)
            yield
            yield
            yield dut.trx.rx_cominit_stb.eq(0)

            yield from wait_high(dut.trx.tx_comwake_stb)
            yield
            while (yield dut.trx.tx_comwake_stb):
                yield

            # Present ALIGN while COMWAKE is still asserted, then remove it before AWAIT-ALIGN.
            yield dut.trx.rx_comwake_stb.eq(1)
            yield dut.ctrl.sink.valid.eq(1)
            yield dut.ctrl.sink.charisk.eq(0b0001)
            yield dut.ctrl.sink.data.eq(primitives["ALIGN"])
            yield
            yield
            yield dut.ctrl.sink.valid.eq(0)
            yield dut.trx.rx_comwake_stb.eq(0)
            for _ in range(4):
                yield

            result["charisk"] = (yield dut.ctrl.source.charisk)
            result["data"]    = (yield dut.ctrl.source.data)

        run_simulation(dut, generator())
        return result

    def test_legacy_mode_does_not_latch_early_align(self):
        result = self.run_early_align(with_early_align=False)
        self.assertEqual(result["charisk"], 0)
        self.assertEqual(result["data"], 0x4a4a4a4a)

    def test_early_align_latch_is_opt_in(self):
        result = self.run_early_align(with_early_align=True)
        self.assertEqual(result["charisk"], 0b0001)
        self.assertEqual(result["data"], primitives["ALIGN"])


    def test_tx_polarity_alternates_on_retries(self):
        # No device: each attempt ends with a retry timer reset, TX polarity must alternate.
        dut        = DUT()
        polarities = []

        def generator():
            yield dut.trx.ready.eq(1)
            yield dut.trx.tx_cominit_ack.eq(1)
            cominit = 0
            while len(polarities) < 4:
                if (yield dut.trx.tx_cominit_stb) and not cominit:
                    polarities.append((yield dut.trx.tx_polarity))
                cominit = (yield dut.trx.tx_cominit_stb)
                yield

        run_simulation(dut, generator())
        self.assertEqual(polarities, [0, 1, 0, 1])

    def test_disable_keeps_line_quiet_and_cancels_training(self):
        dut = DUT()

        def wait_state(name, timeout=200):
            target = dut.ctrl.fsm.encoding[name]
            for _ in range(timeout):
                if (yield dut.ctrl.fsm.state) == target:
                    return
                yield
            self.fail(f"state {name} not reached")

        def generator():
            yield dut.trx.ready.eq(1)
            yield dut.trx.tx_cominit_ack.eq(1)
            yield dut.trx.tx_comwake_ack.eq(1)
            yield dut.trx.rx_idle.eq(1)

            # A training round is in progress on the line.
            yield from wait_state("COMINIT")
            self.assertEqual((yield dut.trx.tx_cominit_stb), 1)

            # Explicit software disable in the middle of the recovery sequence.
            yield dut.ctrl.enable.eq(0)
            quiet_at = None
            for cycle in range(8):
                yield
                cominit = yield dut.trx.tx_cominit_stb
                comwake = yield dut.trx.tx_comwake_stb
                tx_idle = yield dut.trx.tx_idle
                state   = dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)]
                if (cominit, comwake, tx_idle) == (0, 0, 1) and quiet_at is None:
                    quiet_at = cycle + 1
                if cycle >= 1:
                    # No new valid training request can be observed once disabled.
                    self.assertEqual((cominit, comwake), (0, 0))
                    self.assertEqual(state, "DISABLED")

            # Quiet within two system cycles of the disable request.
            self.assertIsNotNone(quiet_at)
            self.assertLessEqual(quiet_at, 2)

        run_simulation(dut, generator())

    def test_reenable_starts_a_fresh_independent_round(self):
        dut = DUT()

        def wait_state(name, timeout=200):
            target = dut.ctrl.fsm.encoding[name]
            for _ in range(timeout):
                if (yield dut.ctrl.fsm.state) == target:
                    return
                yield
            self.fail(f"state {name} not reached")

        def generator():
            yield dut.trx.ready.eq(1)
            yield dut.trx.tx_cominit_ack.eq(1)
            yield dut.trx.tx_comwake_ack.eq(1)
            yield dut.trx.rx_idle.eq(1)

            yield from wait_state("COMINIT")

            # Disable, then re-enable: the new round must restart from the RESET path rather
            # than resume the previous COMINIT attempt.
            yield dut.ctrl.enable.eq(0)
            for _ in range(4):
                yield
            self.assertEqual(
                dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)], "DISABLED")

            yield dut.ctrl.enable.eq(1)
            yield
            yield
            # The new round restarts through RESET (a fresh round), never resuming the old
            # COMINIT attempt directly.
            self.assertEqual(
                dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)], "RESET")

            # The fresh round independently reaches COMINIT again.
            for _ in range(40):
                yield
                if (yield dut.trx.tx_cominit_stb):
                    break
            else:
                self.fail("no COMINIT from the re-enabled round")

        run_simulation(dut, generator())

    def test_repeated_toggle_accumulates_no_wait(self):
        dut = DUT()
        latencies   = []
        cold_latency = []

        def generator():
            yield dut.trx.ready.eq(1)
            yield dut.trx.tx_cominit_ack.eq(1)
            yield dut.trx.tx_comwake_ack.eq(1)
            yield dut.trx.rx_idle.eq(1)

            def time_to_cominit():
                for cycle in range(40):
                    if (yield dut.trx.tx_cominit_stb):
                        return cycle
                    yield
                self.fail("COMINIT not seen after re-enable")

            cold_latency.append((yield from time_to_cominit()))
            for _ in range(3):
                # Disable window well below the 10 ms retry timeout.
                yield dut.ctrl.enable.eq(0)
                for _ in range(5):
                    yield
                yield dut.ctrl.enable.eq(1)
                latencies.append((yield from time_to_cominit()))

        run_simulation(dut, generator())
        # Each re-enabled round reaches COMINIT after the same constant short latency: no timeout
        # wait is inherited or accumulated across the toggle cycles.
        self.assertEqual(latencies, [latencies[0]] * len(latencies))
        self.assertLessEqual(latencies[0] - cold_latency[0], 4)
        self.assertLess(latencies[0], 50)

    def test_idle_recovery_and_software_disable_have_distinct_outcomes(self):
        outcomes = {}

        def build():
            dut = DUT()
            def generator():
                yield dut.trx.ready.eq(1)
                yield dut.trx.tx_cominit_ack.eq(1)
                yield dut.trx.tx_comwake_ack.eq(1)
                yield dut.trx.rx_idle.eq(1)
                target = dut.ctrl.fsm.encoding["COMINIT"]
                for _ in range(200):
                    if (yield dut.ctrl.fsm.state) == target:
                        break
                    yield
                else:
                    self.fail("COMINIT not reached")
                yield dut.ctrl.enable.eq(1 if outcomes["enabled"] else 0)
                for _ in range(4):
                    yield
                outcomes["state"] = dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)]
                outcomes["cominit"] = yield dut.trx.tx_cominit_stb
                outcomes["tx_idle"] = yield dut.trx.tx_idle
            run_simulation(dut, generator())

        # Same OOB stage, two different software decisions.
        outcomes.update(enabled=True)
        build()
        enabled_state = outcomes["state"]
        self.assertNotEqual(enabled_state, "DISABLED")

        outcomes.update(enabled=False)
        build()
        self.assertEqual(outcomes["state"], "DISABLED")
        self.assertEqual(outcomes["cominit"], 0)
        self.assertEqual(outcomes["tx_idle"], 1)
        self.assertNotEqual(enabled_state, outcomes["state"])

    def test_established_link_is_untouched_while_enabled(self):
        dut = DUT()

        def wait_high(signal):
            for _ in range(32):
                if (yield signal):
                    return
                yield
            self.fail("PHY controller handshake timed out")

        def generator():
            yield dut.trx.ready.eq(1)
            yield dut.trx.tx_cominit_ack.eq(1)
            yield dut.trx.tx_comwake_ack.eq(1)
            yield dut.trx.rx_idle.eq(0)

            # Full OOB handshake (same sequence as the functional early-align test).
            yield from wait_high(dut.trx.tx_cominit_stb)
            yield
            while (yield dut.trx.tx_cominit_stb):
                yield
            yield dut.trx.rx_cominit_stb.eq(1)
            yield
            yield
            yield dut.trx.rx_cominit_stb.eq(0)

            yield from wait_high(dut.trx.tx_comwake_stb)
            yield
            while (yield dut.trx.tx_comwake_stb):
                yield
            yield dut.trx.rx_comwake_stb.eq(1)
            yield
            yield
            yield dut.trx.rx_comwake_stb.eq(0)

            # Feed ALIGN to enter SEND-ALIGN, then SYNC (its low byte is 0x7c) so the alignment
            # counter decrements four times and the FSM reaches READY.
            yield dut.ctrl.sink.valid.eq(1)
            yield dut.ctrl.sink.charisk.eq(0b0001)
            yield dut.ctrl.sink.data.eq(primitives["ALIGN"])
            for _ in range(256):
                yield
                if dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)] == "READY":
                    break
                if dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)] == "SEND-ALIGN":
                    yield dut.ctrl.sink.data.eq(primitives["SYNC"])
            self.assertEqual(
                dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)], "READY")

            # Staying enabled keeps the established link alive: no DISABLED, SYNC keeps flowing.
            yield dut.ctrl.sink.data.eq(primitives["SYNC"])
            for _ in range(8):
                yield
                self.assertEqual(
                    dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)], "READY")
                self.assertEqual((yield dut.ctrl.source.data), primitives["SYNC"])

        run_simulation(dut, generator())


class TestECP5PHYCtrlEnable(unittest.TestCase):
    def test_ecp5_overridden_states_are_enable_guarded(self):
        dut        = DUT(with_early_align=True)
        seen_state = []

        def generator():
            yield dut.trx.ready.eq(1)
            yield dut.trx.tx_cominit_ack.eq(1)
            yield dut.trx.tx_comwake_ack.eq(1)
            yield dut.trx.rx_idle.eq(1)

            target = dut.ctrl.fsm.encoding["COMINIT"]
            for _ in range(200):
                if (yield dut.ctrl.fsm.state) == target:
                    break
                yield
            else:
                self.fail("COMINIT not reached")

            # Disable inside the ECP5-controlled OOB sequence: it must reach DISABLED and silence
            # every training request, including through the states the subclass replaced.
            yield dut.ctrl.enable.eq(0)
            for _ in range(6):
                yield
                seen_state.append(
                    dut.ctrl.fsm.decoding[(yield dut.ctrl.fsm.state)])
                self.assertEqual((yield dut.trx.tx_cominit_stb), 0)
                self.assertEqual((yield dut.trx.tx_comwake_stb), 0)
            self.assertIn("DISABLED", seen_state)

        run_simulation(dut, generator())


class TestPHYLinkMonitor(unittest.TestCase):
    def test_link_events(self):
        class DUT(Module):
            def __init__(self):
                self.ready = Signal()
                self.submodules.monitor = LiteSATAPHYLinkMonitor(self.ready, down_cycles=16)

        dut    = DUT()
        events = []

        def generator():
            def drive(ready, cycles):
                yield dut.ready.eq(ready)
                for _ in range(cycles):
                    yield
                    if (yield dut.monitor.connect):
                        events.append("connect")
                    if (yield dut.monitor.disconnect):
                        events.append("disconnect")

            yield from drive(0, 4)
            self.assertEqual(events, [])
            # Ready: immediate link up + one connect pulse.
            yield from drive(1, 4)
            self.assertEqual((yield dut.monitor.link_up), 1)
            self.assertEqual(events, ["connect"])
            # Short drop (re-initialization): no event.
            yield from drive(0, 8)
            yield from drive(1, 4)
            self.assertEqual((yield dut.monitor.link_up), 1)
            self.assertEqual(events, ["connect"])
            # Long drop (unplug): one disconnect pulse after the timeout.
            yield from drive(0, 32)
            self.assertEqual((yield dut.monitor.link_up), 0)
            self.assertEqual(events, ["connect", "disconnect"])
            # Back: one connect pulse.
            yield from drive(1, 4)
            self.assertEqual(events, ["connect", "disconnect", "connect"])

        run_simulation(dut, generator())


if __name__ == "__main__":
    unittest.main()
