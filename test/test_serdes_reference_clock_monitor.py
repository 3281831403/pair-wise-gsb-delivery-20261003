#
# This file is part of LiteICLink.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litex.gen import *
from litex.gen.fhdl.verilog import convert
from litex.gen.sim import run_simulation

from liteiclink.serdes.common import ReferenceClockMonitor

# Test Reference Clock Monitor ---------------------------------------------------------------------

class TestReferenceClockMonitor(unittest.TestCase):
    def observations(self, dut, cycles, stimuli=(), clocks=None):
        results = []
        stimuli = dict(stimuli)
        def generator():
            yield dut.observations.ready.eq(1)
            for cycle in range(cycles):
                for signal, value in stimuli.get(cycle, {}).items():
                    yield signal.eq(value)
                if (yield dut.observations.valid):
                    results.append({
                        "value":    (yield dut.observations.value),
                        "source":   (yield dut.observations.source),
                        "locked":   (yield dut.observations.locked),
                        "active":   (yield dut.observations.active),
                        "state":    (yield dut.observations.state),
                        "initial":  (yield dut.observations.initial),
                        "sequence": (yield dut.observations.sequence),
                    })
                yield
        if clocks is None:
            clocks = {
                "sys":     4,
                "refclk0": 6,
                "refclk1": 8,
            }
        run_simulation(dut, {"sys": generator()}, clocks=clocks)
        return results

    def test_dual_reference_observations(self):
        refclk0, refclk1 = Signal(), Signal()
        sel, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=12)
        results = self.observations(dut, 240, {
            0: {lock0: 1, lock1: 1},
        })

        # Both references are sampled in turn, and each observation is source-attributed.
        self.assertEqual({o["source"] for o in results}, {0, 1})
        self.assertEqual([o["sequence"] for o in results], list(range(len(results))))
        self.assertEqual([o["source"] for o in results[:4]], [0, 1, 0, 1])

        # The first confirmed observation of each reference is marked, later ones are not.
        first = [o for o in results if o["initial"]]
        self.assertTrue(first)
        self.assertFalse(any(o["initial"] and o["state"] != ReferenceClockMonitor.READY
            for o in results))

        # No reference is lost here, so they remain READY.
        self.assertTrue(all(o["state"] == ReferenceClockMonitor.READY for o in results))

    def test_wait_and_recovery_boundaries(self):
        refclk0, refclk1 = Signal(), Signal()
        sel, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=12)
        results = self.observations(dut, 320, {
            0:   {lock0: 1, lock1: 0},
            120: {lock1: 1},
        })

        reference1 = [o for o in results if o["source"] == 1]

        # While the lock is missing, observations are explicitly WAIT/unlocked, never a normal
        # first item of a new rate.
        waiting = [o for o in reference1 if o["state"] == ReferenceClockMonitor.WAIT]
        self.assertTrue(waiting)
        self.assertTrue(all(not o["locked"] and not o["initial"] for o in waiting))

        # Once the reference is legal again, the first ready observation is marked as such.
        recovered = [o for o in reference1
            if o["state"] == ReferenceClockMonitor.READY and o["initial"]]
        self.assertTrue(recovered)
        self.assertTrue(recovered[0]["locked"])

    def test_switch_only_waits_selected_reference(self):
        refclk0, refclk1 = Signal(), Signal()
        sel, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=12)
        results = self.observations(dut, 360, {
            0:   {sel: 0, lock0: 1, lock1: 1},
            160: {sel: 1},
        })

        after_switch = [o for o in results if o["sequence"] >= 12]
        initial1 = [o for o in after_switch if o["source"] == 1 and o["initial"]]
        self.assertTrue(initial1)
        self.assertEqual(initial1[0]["state"], ReferenceClockMonitor.READY)

        # Reference 0 keeps its confirmed state; switching the selected reference does not reset
        # the stable path.
        reference0 = [o for o in after_switch if o["source"] == 0]
        self.assertTrue(reference0)
        self.assertTrue(all(o["state"] == ReferenceClockMonitor.READY for o in reference0))

    def test_lock_visible_in_three_sys_clocks(self):
        refclk0, refclk1 = Signal(), Signal()
        sel, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=12)
        result = {}
        def generator():
            yield dut.observations.ready.eq(1)
            yield lock0.eq(0)
            yield lock1.eq(1)
            yield
            yield lock0.eq(1)
            cycles = 0
            while not (yield dut.locked):
                cycles += 1
                yield
            result["latency"] = cycles
        run_simulation(dut, {"sys": generator()}, clocks={
            "sys":     4,
            "refclk0": 6,
            "refclk1": 8,
        })
        self.assertLessEqual(result["latency"], 3)

    def test_single_reference(self):
        refclk = Signal()
        lock   = Signal()
        dut    = ReferenceClockMonitor(refclk, lock=lock, dwell=12)
        results = self.observations(dut, 120, {
            0: {lock: 1},
        })
        self.assertTrue(results)
        self.assertTrue(all(o["source"] == 0 for o in results))
        self.assertTrue(all(o["state"] == ReferenceClockMonitor.READY for o in results))

    def test_constructor_keyword_aliases(self):
        refclk0, refclk1 = Signal(), Signal()
        select, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor(
            refclk0 = refclk0,
            refclk1 = refclk1,
            select  = select,
            locks   = [lock0, lock1],
            dwell   = 12,
        )
        self.assertIs(dut.sel, select)
        self.assertEqual(dut.ref_count, 2)

    def test_no_edges_is_a_valid_zero_observation(self):
        refclk0, refclk1 = Signal(), Signal()
        sel, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=12)
        state = {"valid_before": False}
        results = []
        def generator():
            yield dut.observations.ready.eq(1)
            yield sel.eq(0)
            yield lock0.eq(1)
            yield lock1.eq(1)
            for cycle in range(40):
                valid = (yield dut.observations.valid)
                if cycle < dut.dwell and not valid:
                    state["valid_before"] = True
                if valid:
                    results.append({
                        "value":  (yield dut.observations.value),
                        "active": (yield dut.observations.active),
                        "state":  (yield dut.observations.state),
                    })
                yield
        # Only sys runs here: no reference edges, but the observation window still completes.
        run_simulation(dut, {"sys": generator()}, clocks={"sys": 4})
        self.assertTrue(state["valid_before"])
        self.assertTrue(results)
        self.assertTrue(all(o["value"] == 0 and not o["active"] for o in results))
        self.assertTrue(all(o["state"] == ReferenceClockMonitor.LOST for o in results))

    def test_dwell_does_not_change_source_attribution(self):
        def sources(dwell):
            refclk0, refclk1 = Signal(), Signal()
            sel, lock0, lock1 = Signal(), Signal(), Signal()
            dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=dwell)
            results = self.observations(dut, 240, {
                0: {lock0: 1, lock1: 1},
            })
            return [(o["sequence"], o["source"]) for o in results]

        short = sources(8)
        long  = sources(24)
        for sequence, source in short + long:
            self.assertEqual(source, sequence % 2)

    def test_slow_reader_does_not_stall_round_robin(self):
        refclk0, refclk1 = Signal(), Signal()
        sel, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=12)
        result = {}
        def generator():
            yield dut.observations.ready.eq(0)
            yield lock0.eq(1)
            yield lock1.eq(1)
            for _ in range(80):
                yield
            result["sequence"] = (yield dut.sequence)
            result["dropped"]  = (yield dut.dropped)
            result["valid"]    = (yield dut.observations.valid)
        run_simulation(dut, {"sys": generator()}, clocks={
            "sys":     4,
            "refclk0": 6,
            "refclk1": 8,
        })
        self.assertGreater(result["sequence"], 2)
        self.assertGreater(result["dropped"], 0)
        self.assertTrue(result["valid"])

    def test_verilog_latch_free(self):
        # The generated combinational blocks all have explicit defaults; the coding style used by
        # the monitor (Signal reset values and fully assigned Case/If) must not infer latches.
        refclk0, refclk1 = Signal(), Signal()
        sel, lock0, lock1 = Signal(), Signal(), Signal()
        dut = ReferenceClockMonitor([refclk0, refclk1], sel=sel, lock=[lock0, lock1], dwell=12)
        top = Module()
        top.clock_domains.cd_sys = ClockDomain()
        top.submodules.monitor = dut
        verilog = str(convert(top, ios={
            top.cd_sys.clk, top.cd_sys.rst,
            refclk0, refclk1, sel, lock0, lock1,
            dut.observations.ready,
        }))
        self.assertNotIn("always_latch", verilog)
        self.assertNotIn("always @*", verilog)

if __name__ == "__main__":
    unittest.main()
