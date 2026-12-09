#
# This file is part of LiteDRAM.
#
# Copyright (c) 2019 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litedram.core.multiplexer import cmd_request_rw_layout
from litedram.core.refresher import (
    REFRESH_POSTPONING_MAX,
    RefreshSequencer,
    RefreshTimer,
    Refresher,
)


def c2bool(c):
    return {"-": 1, "_": 0}[c]

class TestRefresh(unittest.TestCase):
    def refresh_sequencer_test(self, trp, trfc, starts, dones, cmds):
        cmd = Record(cmd_request_rw_layout(a=16, ba=3))
        def generator(dut):
            dut.errors = 0
            for start, done, cas, ras in zip(starts, dones, cmds.cas, cmds.ras):
                yield dut.start.eq(c2bool(start))
                yield
                if (yield dut.done) != c2bool(done):
                    dut.errors += 1
                if (yield cmd.cas) != c2bool(cas):
                    dut.errors += 1
                if (yield cmd.ras) != c2bool(ras):
                    dut.errors += 1
        dut = RefreshSequencer(cmd, trp, trfc)
        run_simulation(dut, [generator(dut)])
        self.assertEqual(dut.errors, 0)

    def test_refresh_sequencer(self):
        trp  = 1
        trfc = 2
        class Obj: pass
        cmds = Obj()
        starts   = "_-______________"
        cmds.cas = "___-____________"
        cmds.ras = "__--____________"
        dones    = "_____-__________"
        self.refresh_sequencer_test(trp, trfc, starts, dones, cmds)

    def refresh_timer_test(self, trefi):
        def generator(dut):
            dut.errors = 0
            for i in range(16*trefi):
                if i%trefi == (trefi - 1):
                    if (yield dut.refresh.done) != 1:
                        dut.errors += 1
                else:
                    if (yield dut.refresh.done) != 0:
                        dut.errors += 1
                yield

        class DUT(Module):
            def __init__(self, trefi):
                self.submodules.refresh = RefreshTimer(trefi)
                self.comb += self.refresh.wait.eq(~self.refresh.done)

        dut = DUT(trefi)
        run_simulation(dut, [generator(dut)])
        self.assertEqual(dut.errors, 0)

    def test_refresh_timer(self):
        for trefi in range(1, 32):
            with self.subTest(trefi=trefi):
                self.refresh_timer_test(trefi)

    def refresher_test(self, postponing):
        class Obj: pass
        clk_freq = 100e6
        settings = Obj()
        settings.with_refresh = True
        # ZQCS every 1000 cycles: executed after the refresh sequence that follows the request.
        settings.refresh_zqcs_freq = clk_freq/1000
        settings.timing = Obj()
        settings.timing.tREFI = 128
        settings.timing.tRP   = 1
        settings.timing.tRFC  = 2
        settings.timing.tZQCS = 64
        settings.geom = Obj()
        settings.geom.addressbits = 16
        settings.geom.bankbits    = 3
        settings.phy = Obj()
        settings.phy.nranks = 1

        # ZQCS sequence (cas, ras, we, a): Precharge All then ZQ Short Calibration after tRP.
        precharge_all = (0, 1, 1, 2**10)
        zqcs          = (0, 0, 1, 0)

        def generator(dut):
            dut.errors = 0
            dut.zqcs   = 0
            yield dut.cmd.ready.eq(1)
            for i in range(16):
                while (yield dut.cmd.valid) == 0:
                    yield
                cmd_valid_gap = 0
                cmds = []
                while (yield dut.cmd.valid) == 1:
                    cmds.append(((yield dut.cmd.cas), (yield dut.cmd.ras), (yield dut.cmd.we), (yield dut.cmd.a)))
                    cmd_valid_gap += 1
                    yield
                while (yield dut.cmd.valid) == 0:
                    cmd_valid_gap += 1
                    yield
                if cmd_valid_gap != postponing*settings.timing.tREFI:
                    print(cmd_valid_gap)
                    dut.errors += 1
                for n in range(len(cmds) - settings.timing.tRP):
                    if cmds[n] == precharge_all and cmds[n + settings.timing.tRP] == zqcs:
                        dut.zqcs += 1

        dut = Refresher(settings, clk_freq=clk_freq, zqcs_freq=settings.refresh_zqcs_freq, postponing=postponing)
        run_simulation(dut, [generator(dut)])
        self.assertEqual(dut.errors, 0)
        # 16 refresh sequences of postponing*tREFI cycles, a ZQCS request every 1000 cycles: the
        # timer restarts after each ZQCS sequence, so the period is 1000 cycles plus the wait for
        # the following refresh sequence (the request is executed after it).
        self.assertGreaterEqual(dut.zqcs, 1)
        self.assertLessEqual(dut.zqcs, (16*postponing*settings.timing.tREFI)//1000)

    def refresh_debt_scenario(self, blocks, cycles, postponing=1,
                              trefi=100, trp=2, trfc=5, snapshot_ticks=()):
        class Obj: pass
        clk_freq = 100e6
        settings = Obj()
        settings.with_refresh = True
        settings.timing = Obj()
        settings.timing.tREFI = trefi
        settings.timing.tRP   = trp
        settings.timing.tRFC  = trfc
        settings.timing.tZQCS = None
        settings.geom = Obj()
        settings.geom.addressbits = 16
        settings.geom.bankbits    = 3
        settings.phy = Obj()
        settings.phy.nranks = 1

        dut = Refresher(settings, clk_freq=clk_freq, postponing=postponing)
        events = []
        snapshots = {}
        timer_pulses = 0
        max_pending = 0
        final = {}
        snapshot_ticks = set(snapshot_ticks)

        def generator(dut):
            nonlocal timer_pulses, max_pending
            for tick in range(cycles):
                granted = not any(start <= tick < stop for start, stop in blocks)
                yield dut.cmd.ready.eq(int(granted))
                valid = (yield dut.cmd.valid)
                ready = (yield dut.cmd.ready)
                cas   = (yield dut.cmd.cas)
                ras   = (yield dut.cmd.ras)
                we    = (yield dut.cmd.we)
                if valid and ready and cas and ras and not we:
                    events.append(tick)
                if (yield dut.timer.done):
                    timer_pulses += 1
                pending = (yield dut.pending)
                max_pending = max(max_pending, pending)
                if tick in snapshot_ticks:
                    snapshots[tick] = {
                        "pending": pending,
                        "due":     (yield dut.due_count),
                        "grant":   (yield dut.grant_count),
                        "done":    (yield dut.done_count),
                        "catchup": (yield dut.catchup_mode),
                    }
                yield
            for name in ("pending", "overdue", "due_count", "grant_count", "issued_count",
                         "done_count", "dropped_count", "catchup_mode"):
                final[name] = (yield getattr(dut, name))

        run_simulation(dut, [generator(dut)])
        return events, final, {
            "timer_pulses": timer_pulses,
            "max_pending":  max_pending,
            "snapshots":    snapshots,
        }

    def test_refresh_debt_unrestricted_keeps_periodic_commands(self):
        events, final, meta = self.refresh_debt_scenario([], 920)
        self.assertEqual(events, [104, 204, 304, 404, 504, 604, 704, 804, 904])
        self.assertEqual(meta["timer_pulses"], 9)
        self.assertEqual(meta["max_pending"], 1)
        self.assertEqual(final["due_count"], 9)
        self.assertEqual(final["grant_count"], 9)
        self.assertEqual(final["issued_count"], 9)
        self.assertEqual(final["done_count"], 9)
        self.assertEqual(final["pending"], 0)
        self.assertEqual(final["dropped_count"], 0)
        self.assertEqual(final["overdue"], 0)

    def test_refresh_debt_blocked_first_window_keeps_each_due_item(self):
        events, final, meta = self.refresh_debt_scenario([(0, 466)], 920)
        self.assertEqual(events, [470, 480, 490, 500, 510, 604, 704, 804, 904])
        self.assertEqual(meta["timer_pulses"], 9)
        self.assertEqual(meta["max_pending"], 4)
        self.assertEqual(final["due_count"], 9)
        self.assertEqual(final["grant_count"], 9)
        self.assertEqual(final["issued_count"], 9)
        self.assertEqual(final["done_count"], 9)
        self.assertEqual(final["pending"], 0)
        self.assertEqual(final["dropped_count"], 0)
        self.assertEqual(final["overdue"], 0)
        self.assertGreaterEqual(min(b - a for a, b in zip(events, events[1:])), 7)

    def test_refresh_debt_two_intervals_reconcile(self):
        blocks = [(96, 466), (535, 709)]
        events, final, meta = self.refresh_debt_scenario(blocks, 955)
        self.assertEqual(events, [470, 480, 490, 500, 510, 713, 723, 804, 904])
        self.assertEqual(meta["timer_pulses"], 9)
        self.assertEqual(meta["max_pending"], 4)
        self.assertEqual(final["due_count"], 9)
        self.assertEqual(final["issued_count"], 9)
        self.assertEqual(final["done_count"], 9)
        self.assertEqual(final["pending"], 0)
        self.assertEqual(final["dropped_count"], 0)
        self.assertEqual(final["overdue"], 0)

    def test_refresh_debt_second_grant_sees_old_and_new_debt(self):
        blocks = [(0, 466), (476, 709)]
        events, final, meta = self.refresh_debt_scenario(
            blocks, 955, snapshot_ticks=(709, 710))
        snapshots = meta["snapshots"]
        # At the second permission recovery, one first-round refresh has completed while three
        # first-round records and three records due during the second blocked interval remain.
        self.assertEqual(snapshots[709]["pending"], 6)
        self.assertEqual(snapshots[709]["due"], 7)
        self.assertEqual(snapshots[709]["done"], 1)
        self.assertEqual(snapshots[710]["pending"], 6)
        self.assertEqual(events, [470, 713, 723, 733, 743, 753, 763, 804, 904])
        self.assertEqual(final["due_count"], 9)
        self.assertEqual(final["done_count"], 9)
        self.assertEqual(final["pending"], 0)
        self.assertEqual(final["overdue"], 0)

    def test_refresh_debt_saturation_has_explicit_warning_boundary(self):
        blocks = [(300, 300 + 12*128)]
        events, final, meta = self.refresh_debt_scenario(
            blocks, 2600, trefi=128, trp=1, trfc=2)
        self.assertEqual(meta["timer_pulses"], 20)
        self.assertLessEqual(meta["max_pending"], REFRESH_POSTPONING_MAX)
        self.assertEqual(final["dropped_count"], 4)
        self.assertEqual(final["overdue"], 1)
        self.assertEqual(final["due_count"] + final["dropped_count"], meta["timer_pulses"])
        self.assertEqual(final["due_count"], final["done_count"])
        self.assertEqual(final["issued_count"], len(events))
        self.assertEqual(final["pending"], 0)

    def test_refresh_debt_grouped_postponing_drains_residual_batches(self):
        blocks = [(300, 300 + 6*128)]
        events, final, meta = self.refresh_debt_scenario(
            blocks, 2600, postponing=4, trefi=128, trp=1, trfc=2)
        self.assertEqual(meta["max_pending"], 8)
        self.assertEqual(final["overdue"], 0)
        self.assertEqual(final["dropped_count"], 0)
        self.assertEqual(final["pending"], 0)
        self.assertEqual(final["grant_count"], 5)
        self.assertEqual(final["issued_count"], 20)
        self.assertEqual(final["done_count"], 20)
        self.assertEqual(len(events), 20)

    def test_refresher(self):
        for postponing in [1, 2, 4, 8]:
            with self.subTest(postponing=postponing):
                self.refresher_test(postponing)
