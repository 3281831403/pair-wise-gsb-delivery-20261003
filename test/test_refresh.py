#
# This file is part of LiteDRAM.
#
# Copyright (c) 2019 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litedram.core.multiplexer import cmd_request_rw_layout
from litedram.core.refresher import RefreshSequencer, RefreshTimer, RefreshPostponer, Refresher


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

    def test_refresher(self):
        for postponing in [1, 2, 4, 8]:
            with self.subTest(postponing=postponing):
                self.refresher_test(postponing)

    def test_refresh_postponer_backlog(self):
        # A postponed refresh must not be replaced by a later one. The backlog saturates at the
        # maximum allowed postponing, with a warning and a drop record for the excess.
        dut = RefreshPostponer(postponing=2, max_postponing=8)

        def generator(dut):
            for _ in range(12):
                yield dut.req_i.eq(1)
                yield
                yield dut.req_i.eq(0)
                yield
            dut.counts = {
                "pending":  (yield dut.pending),
                "expired":  (yield dut.expired),
                "dropped":  (yield dut.dropped),
                "warning":  (yield dut.warning),
                "n":        (yield dut.n_o),
            }
            # Grant one burst and complete the whole backlog.
            yield dut.ack_i.eq(1)
            yield
            yield dut.ack_i.eq(0)
            for _ in range(8):
                yield dut.done_i.eq(1)
                yield
                yield dut.done_i.eq(0)
            yield
            dut.counts.update({
                "pending_after":   (yield dut.pending),
                "granted":         (yield dut.granted),
                "completed":       (yield dut.completed),
                "grants":          (yield dut.grants),
            })

        run_simulation(dut, [generator(dut)])
        self.assertEqual(dut.counts["pending"],  8)
        self.assertEqual(dut.counts["expired"],  12)
        self.assertEqual(dut.counts["dropped"],  4)
        self.assertEqual(dut.counts["warning"],  1)
        self.assertEqual(dut.counts["n"],        2)
        self.assertEqual(dut.counts["pending_after"], 0)
        self.assertEqual(dut.counts["granted"],  2)
        self.assertEqual(dut.counts["completed"], 8)
        self.assertEqual(dut.counts["grants"],   1)

    def test_refresher_backlog_across_grant_windows(self):
        # Withhold the refresh grant for several tREFI periods, let one bounded burst through,
        # then withhold it again. The backlog must stay visible across both windows.
        class Obj: pass
        settings = Obj()
        settings.with_refresh = True
        settings.refresh_zqcs_freq = 100e6/1000
        settings.timing = Obj()
        settings.timing.tREFI = 128
        settings.timing.tRP   = 1
        settings.timing.tRFC  = 2
        settings.timing.tZQCS = None
        settings.geom = Obj()
        settings.geom.addressbits = 16
        settings.geom.bankbits    = 3
        settings.phy = Obj()
        settings.phy.nranks = 1

        results = {"refs": 0}

        def generator(dut):
            yield dut.cmd.ready.eq(0)
            while (yield dut.expired) < 6:
                yield
            results["pending_before"] = (yield dut.pending)
            self.assertEqual(results["pending_before"], 6)
            self.assertEqual((yield dut.warning), 0)

            # Let the first burst complete, then close the grant window again.
            completed = (yield dut.completed)
            yield dut.cmd.ready.eq(1)
            while (yield dut.completed) < completed + 2:
                if (yield dut.cmd.ras) and (yield dut.cmd.cas) and not (yield dut.cmd.we):
                    results["refs"] += 1
                yield
            yield dut.cmd.ready.eq(0)
            for _ in range(16):
                if (yield dut.cmd.ras) and (yield dut.cmd.cas) and not (yield dut.cmd.we):
                    results["refs"] += 1
                yield
            results["pending_after_first"] = (yield dut.pending)
            self.assertEqual(results["pending_after_first"], 4)

            # One more tREFI expires: the remaining debt and the new request are both visible.
            expired = (yield dut.expired)
            while (yield dut.expired) == expired:
                yield
            results["pending_second_window"] = (yield dut.pending)
            self.assertEqual(results["pending_second_window"], 5)

            # The next grant completes the whole remaining backlog.
            yield dut.cmd.ready.eq(1)
            for _ in range(2000):
                if (yield dut.cmd.ras) and (yield dut.cmd.cas) and not (yield dut.cmd.we):
                    results["refs"] += 1
                if (yield dut.pending) == 0:
                    break
                yield
            results["expired"]   = (yield dut.expired)
            results["completed"] = (yield dut.completed)
            results["granted"]   = (yield dut.granted)
            results["dropped"]   = (yield dut.dropped)

        dut = Refresher(settings, clk_freq=100e6,
            zqcs_freq=settings.refresh_zqcs_freq, postponing=2)
        run_simulation(dut, [generator(dut)])
        self.assertEqual(results["refs"], results["expired"])
        self.assertEqual(results["completed"], results["expired"])
        self.assertEqual(results["granted"], results["expired"])
        self.assertEqual(results["dropped"], 0)
