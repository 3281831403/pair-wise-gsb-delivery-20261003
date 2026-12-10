#
# This file is part of LiteSPI.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *
from migen.fhdl.specials import Instance
from migen.sim import run_simulation

from litespi.clkgen import LiteSPIClkGen
from litespi.phy.generic_sdr import LiteSPISDRPHYCore
from litespi.phy.lattice import LiteSPIECP5USRMCLK


class _SPIPads:
    def __init__(self):
        self.cs_n = Signal(reset=1)
        self.mosi = Signal()
        self.miso = Signal()


class _ClockPads:
    def __init__(self):
        self.clk = Signal()


class _LiteSPISDRPHYDUT(Module):
    def __init__(self):
        self.pads = _SPIPads()
        self.submodules.phy = LiteSPISDRPHYCore(
            pads            = self.pads,
            flash           = None,
            device          = "xc7a35t",
            clock_domain    = "sys",
            default_divisor = 8,
            cs_delay        = 10,
        )


class _IgnoreInstance:
    @staticmethod
    def lower(instance):
        return Module()


class TestLiteSPISDRPHY(unittest.TestCase):
    def test_startup_cycles_validation(self):
        for startup_cycles in [-1, 0.5]:
            with self.subTest(startup_cycles=startup_cycles):
                with self.assertRaisesRegex(ValueError, "non-negative integer"):
                    LiteSPIClkGen(
                        pads           = _ClockPads(),
                        device         = None,
                        startup_cycles = startup_cycles,
                    )

    def test_startup_ready_without_backend(self):
        for device in ["xc7a35t", "LFE5U-45F"]:
            with self.subTest(device=device):
                dut = Module()
                dut.submodules.clkgen = LiteSPIClkGen(
                    pads   = _ClockPads(),
                    device = device,
                )

                def generator():
                    self.assertEqual((yield dut.clkgen.ready), 1)
                    yield
                    self.assertEqual((yield dut.clkgen.ready), 1)

                run_simulation(
                    dut,
                    generator(),
                    special_overrides = {Instance : _IgnoreInstance},
                )

    def test_clock_period_up_to_max_divisor(self):
        for div in [2, 8, 1022, 1023]:
            with self.subTest(div=div):
                dut = Module()
                dut.submodules.clkgen = clkgen = LiteSPIClkGen(
                    pads      = _ClockPads(),
                    device    = None,
                    div_width = 10,
                )
                posedges = []

                def generator():
                    yield clkgen.div.eq(div)
                    yield clkgen.en.eq(1)
                    for cycle in range(4*1024):
                        if (yield clkgen.posedge):
                            posedges.append(cycle)
                        yield

                run_simulation(dut, generator())
                periods = {b - a for a, b in zip(posedges, posedges[1:])}
                self.assertEqual(periods, {2*((div + 1)//2)})

    @staticmethod
    def _sim_clkgen(cycles, drive, div_width=10, extra_latency=0):
        dut = Module()
        dut.pads = _ClockPads()
        dut.submodules.clkgen = clkgen = LiteSPIClkGen(
            pads           = dut.pads,
            device         = None,
            div_width      = div_width,
            extra_latency  = extra_latency,
        )
        events = []

        def generator():
            for cycle in range(cycles):
                yield from drive(cycle, clkgen)
                events.append({
                    "cycle":   cycle,
                    "posedge": (yield clkgen.posedge),
                    "negedge": (yield clkgen.negedge),
                    "sample":  (yield clkgen.posedge_reg2),
                    "sck":     (yield dut.pads.clk),
                    "start":   (yield clkgen.start),
                    "en":      (yield clkgen.en),
                })
                yield

        run_simulation(dut, generator())
        return events

    @staticmethod
    def _levels(events, key):
        # Cycle numbers where the registered physical SCK changes level.
        changes = []
        previous = 0
        for event in events:
            if event[key] != previous:
                changes.append((event["cycle"], event[key]))
            previous = event[key]
        return changes

    def test_restart_start_cycle_emits_no_edge_or_sample(self):
        # A start immediately following the previous transfer must not report the old, delayed
        # sample as the first edge of the new transaction, in either idle polarity.
        for mode in (0, 2):
            with self.subTest(mode=mode):
                def drive(cycle, clkgen):
                    yield clkgen.div.eq(8)
                    yield clkgen.mode.eq(mode)
                    yield clkgen.start.eq(1 if cycle in (2, 19) else 0)
                    yield clkgen.en.eq(1 if (3 <= cycle <= 17) or (20 <= cycle <= 34) else 0)

                events = self._sim_clkgen(40, drive)
                restart_start = next(e for e in events if e["cycle"] == 20 and e["start"])
                self.assertEqual(restart_start["posedge"], 0)
                self.assertEqual(restart_start["negedge"], 0)
                self.assertEqual(restart_start["sample"], 0)
                # No edge strobe is allowed once the generator has fully settled (the cycle after
                # each enable window ends) or on any start cycle: the stopped clock must not
                # invent data edges. The final edge legitimately shares the en-deassertion cycle.
                en_windows = []
                in_window = False
                for event in events:
                    if event["en"] and not in_window:
                        in_window = True
                    elif not event["en"] and in_window:
                        en_windows.append(event["cycle"])
                        in_window = False
                allowed_edge_cycles = set(en_windows)
                self.assertEqual(
                    [
                        e["cycle"] for e in events
                        if not e["en"] and not e["start"] and e["cycle"] not in allowed_edge_cycles
                        and (e["posedge"] or e["negedge"])
                    ],
                    [],
                )

    def test_idle_polarity_change_is_not_a_data_edge(self):
        # Moving from one idle polarity to the other while stopped changes the held SCK level but
        # must never produce a posedge/negedge strobe or a sampling pulse.
        def drive(cycle, clkgen):
            yield clkgen.div.eq(8)
            yield clkgen.start.eq(0)
            yield clkgen.en.eq(0)
            yield clkgen.mode.eq(0 if cycle < 8 else 2)

        events = self._sim_clkgen(24, drive)
        self.assertEqual([e["cycle"] for e in events if e["posedge"] or e["negedge"]], [])
        self.assertEqual([e["cycle"] for e in events if e["sample"]], [])
        # The physical clock does settle at the new idle level, exactly once, with no toggling.
        self.assertEqual(self._levels(events, "sck"), [(11, 1)])

    def test_divisor_is_latched_for_the_whole_transfer(self):
        # Changing the requested divisor mid-transfer must not alter the running clock. The new
        # value takes effect only after the generator stops and a new transfer starts.
        def drive(cycle, clkgen):
            yield clkgen.mode.eq(0)
            yield clkgen.div.eq(8 if cycle < 12 else 4)
            yield clkgen.start.eq(1 if cycle in (2, 20) else 0)
            yield clkgen.en.eq(1 if (3 <= cycle <= 18) or (21 <= cycle <= 34) else 0)

        events = self._sim_clkgen(38, drive)
        active_pos = [e["cycle"] for e in events if e["posedge"]]
        # First transfer (div=8): evenly spaced rising edges with the latched 8-cycle period.
        first_transfer = [c for c in active_pos if c <= 19]
        self.assertEqual({b - a for a, b in zip(first_transfer, first_transfer[1:])}, {8})
        # Second transfer runs with the new divisor and shows the shorter 4-cycle period.
        second_transfer = [c for c in active_pos if c >= 21]
        self.assertEqual({b - a for a, b in zip(second_transfer, second_transfer[1:])}, {4})

    def test_pause_emits_no_sample_and_resume_keeps_sampling(self):
        # While en is low the physical SCK must stay idle with no sampling hint; after restart the
        # delayed sample strobe resumes aligned to the new transaction's own rising edges.
        def drive(cycle, clkgen):
            yield clkgen.div.eq(8)
            yield clkgen.start.eq(1 if cycle in (2, 16) else 0)
            yield clkgen.en.eq(1 if (3 <= cycle <= 9) or (17 <= cycle <= 29) else 0)

        events = self._sim_clkgen(34, drive)
        # Pause window between the two start pulses. The final falling edge still propagates for
        # one cycle after en drops; skip that settling cycle, then the clock must hold its idle
        # polarity and never emit a sampling hint until the next start begins a new transaction.
        start_cycles = [e["cycle"] for e in events if e["start"]]
        restart_begin = start_cycles[1]
        # The registered output needs two cycles after en goes low to return to the idle level
        # (last edge strobe plus its SDR output registration).
        en_low = next(e["cycle"] for e in events if e["cycle"] > start_cycles[0] and not e["en"])
        settled = en_low + 2
        paused = [e for e in events if settled <= e["cycle"] < restart_begin]
        self.assertEqual([e["cycle"] for e in paused if e["sample"]], [])
        self.assertTrue(paused)
        self.assertEqual({e["sck"] for e in paused}, {0})
        # Resume produces fresh sampling hints and every sample is preceded by a real posedge.
        resumed_samples = [e["cycle"] for e in events if e["cycle"] >= 17 and e["sample"]]
        self.assertTrue(resumed_samples)
        pos_cycles = {e["cycle"] for e in events if e["posedge"]}
        for sample_cycle in resumed_samples:
            self.assertIn(sample_cycle - 2, pos_cycles)

    def test_back_to_back_has_no_extra_idle_pulses(self):
        # Two transactions back to back. Between the end of one enable window and the next start
        # the physical SCK must stay at its idle level (no extra pulse), and the restart start
        # must sit within two system cycles of the previous enable ending.
        for mode in (0, 2):
            with self.subTest(mode=mode):
                def drive(cycle, clkgen):
                    yield clkgen.div.eq(8)
                    yield clkgen.mode.eq(mode)
                    yield clkgen.start.eq(1 if cycle in (2, 18) else 0)
                    yield clkgen.en.eq(1 if (3 <= cycle <= 16) or (19 <= cycle <= 30) else 0)

                events = self._sim_clkgen(34, drive)
                idle_level = mode >> 1
                en_end = next(e["cycle"] for e in events if e["cycle"] > 3 and not e["en"])
                restart = next(e["cycle"] for e in events if e["start"] and e["cycle"] > 2)
                self.assertLessEqual(restart - en_end, 2)
                gap = [e for e in events if en_end < e["cycle"] < restart]
                # The only allowed transition is settling into the idle polarity, never a pulse.
                self.assertTrue(all(e["sck"] in (idle_level,) or e["cycle"] == en_end + 1
                                    for e in gap))
                self.assertEqual([e["cycle"] for e in gap if e["posedge"] or e["negedge"]], [])

    def test_ecp5_clock_backend_selection(self):
        dut = Module()
        dut.submodules.phy = LiteSPISDRPHYCore(
            pads         = _SPIPads(),
            flash        = None,
            device       = "LFE5U-45F",
            clock_domain = "sys",
            cs_delay     = 0,
        )
        fragment = dut.get_fragment()

        self.assertIsInstance(dut.phy.clk_io, LiteSPIECP5USRMCLK)
        instances = [
            special for special in fragment.specials
            if isinstance(special, Instance) and special.of == "USRMCLK"
        ]
        self.assertEqual(len(instances), 1)

        ports = {
            item.name: item.expr
            for item in instances[0].items
            if hasattr(item, "expr")
        }
        self.assertIs(ports["USRMCLKI"], dut.phy.clk_io.clk)

    @staticmethod
    def _run_first_transfer(idle_cycles):
        dut       = _LiteSPISDRPHYDUT()
        completed = []

        def generator():
            yield dut.phy.clk_divisor.storage.eq(8)
            yield dut.phy.source.ready.eq(1)
            for _ in range(idle_cycles):
                yield

            yield dut.phy.cs.eq(1)
            yield dut.phy.sink.data.eq(0x9f)
            yield dut.phy.sink.len.eq(8)
            yield dut.phy.sink.width.eq(1)
            yield dut.phy.sink.mask.eq(1)
            yield dut.phy.sink.valid.eq(1)

            accepted = False
            for cycle in range(200):
                if (yield dut.phy.sink.ready):
                    accepted = True
                    yield dut.phy.sink.valid.eq(0)

                if (yield dut.phy.source.valid):
                    completed.append((accepted, cycle))
                    break
                yield

        run_simulation(
            dut,
            generator(),
            special_overrides = {Instance : _IgnoreInstance},
        )
        return completed

    def test_first_transfer_waits_for_startup(self):
        # Sweep the first request across startup and an entire SCK period. This includes the
        # boundary where transfer start previously coincided with the last STARTUPE2 edge.
        for idle_cycles in range(64):
            with self.subTest(idle_cycles=idle_cycles):
                completed = self._run_first_transfer(idle_cycles)
                self.assertTrue(completed)
                self.assertTrue(completed[0][0])

    def test_cs_stays_inactive_during_startup(self):
        dut          = _LiteSPISDRPHYDUT()
        accepted     = []
        cs_errors    = []
        ready_errors = []

        def generator():
            yield dut.phy.clk_divisor.storage.eq(8)
            yield dut.phy.cs.eq(1)
            yield dut.phy.sink.data.eq(0x9f)
            yield dut.phy.sink.len.eq(8)
            yield dut.phy.sink.width.eq(1)
            yield dut.phy.sink.mask.eq(1)
            yield dut.phy.sink.valid.eq(1)

            for cycle in range(64):
                startup_ready = yield dut.phy.clkgen.ready
                if not startup_ready and not (yield dut.pads.cs_n):
                    cs_errors.append(cycle)
                if (yield dut.phy.sink.ready):
                    accepted.append(cycle)
                    if not startup_ready:
                        ready_errors.append(cycle)
                    break
                yield

        run_simulation(
            dut,
            generator(),
            special_overrides = {Instance : _IgnoreInstance},
        )
        self.assertTrue(accepted)
        self.assertEqual(cs_errors, [])
        self.assertEqual(ready_errors, [])
