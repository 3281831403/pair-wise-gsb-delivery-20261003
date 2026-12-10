import unittest

from migen import *

from litejesd204.core import LMFC

# LMFC reference monitoring: the zero grid keeps its phase when a SYSREF edge is missing, an
# edge is only accepted when the actual boundary and the round state agree, a long absence
# withdraws synced, a later edge re-acquires within one multiframe period without duplicating
# a grid point, and the sticky report flags stay reviewable until cleared.


def original_lmfc_zeros(lmfc_cycles, load, edges, cycles):
    # Python model of the original LMFC (reload on every SYSREF rising edge), the reference
    # for the backward-compatible zero sequence. In the migen simulator a jref driven at one
    # iteration reaches the synchronizer one cycle later, hence the cycle - 1.
    load %= lmfc_cycles
    count = j1 = j2 = 0
    for cycle in range(cycles):
        edge = j1 & ~j2 & 1
        if count == 0:
            yield cycle
        if edge:
            count = load
        elif count == lmfc_cycles - 1:
            count = 0
        else:
            count += 1
        j2, j1 = j1, int((cycle - 1) in edges)


class MonitorRecord:
    def __init__(self):
        self.zeros            = []
        self.rises            = {name: [] for name in ["missed", "realigned", "adjusted", "lost", "synced"]}
        self.falls            = {name: [] for name in ["missed", "realigned", "adjusted", "lost", "synced"]}
        self.missed_count_max = 0
        self.missed_count_end = 0


def run_monitor(lmfc_cycles, edges, cycles, load=0, window=1, miss_limit=4, clears=(),
    autoclear=False):
    dut    = LMFC(lmfc_cycles, load=load, window=window, miss_limit=miss_limit)
    edges  = set(edges)
    clears = set(clears)
    rec    = MonitorRecord()

    def generator(dut):
        prev = {name: 0 for name in rec.rises}
        for cycle in range(cycles):
            yield dut.jref.eq(int(cycle in edges))
            yield dut.clear.eq(int(cycle in clears) or (autoclear and any(prev.values())))
            if (yield dut.zero):
                rec.zeros.append(cycle)
            for name in prev:
                value = (yield getattr(dut, name))
                if value and not prev[name]:
                    rec.rises[name].append(cycle)
                if not value and prev[name]:
                    rec.falls[name].append(cycle)
                prev[name] = value
            count = (yield dut.missed_count)
            rec.missed_count_max = max(rec.missed_count_max, count)
            rec.missed_count_end = count
            yield

    run_simulation(dut, generator(dut))
    return rec


class TestLMFCMonitor(unittest.TestCase):
    def test_periodic_reference_keeps_original_sequence(self):
        # A fully periodic SYSREF with the same load gives the original zero sequence. The
        # check keeps O(1) state, so the report storage does not grow with the run length.
        for lmfc_cycles in [8, 10, 24, 96]:
            for load in [0, 5]:
                with self.subTest(lmfc_cycles=lmfc_cycles, load=load):
                    cycles = 64*lmfc_cycles
                    edges  = set(range(0, cycles, 4*lmfc_cycles))
                    dut    = LMFC(lmfc_cycles, load=load)
                    model  = original_lmfc_zeros(lmfc_cycles, load, edges, cycles)
                    report = {"expected": next(model), "checked": 0, "bad": [], "alarms": []}

                    def generator(dut):
                        for cycle in range(cycles):
                            yield dut.jref.eq(int(cycle in edges))
                            if (yield dut.zero):
                                if cycle != report["expected"]:
                                    report["bad"].append(cycle)
                                else:
                                    report["checked"] += 1
                                    report["expected"] = next(model, None)
                            if (yield dut.missed) | (yield dut.lost):
                                report["alarms"].append(cycle)
                            yield

                    run_simulation(dut, generator(dut))
                    self.assertEqual(report["bad"], [])
                    self.assertEqual(report["alarms"], [])
                    self.assertGreaterEqual(report["checked"], 40)

    def test_short_miss_holdover(self):
        # One dropped SYSREF pulse: the grid keeps its exact period, the miss is reported on
        # its own, sync is kept, and the next in-round edge re-acquires the round.
        lmfc, load = 16, 5
        edges = {0, 64, 128, 256, 320, 384, 448} # 192 missing
        rec   = run_monitor(lmfc, edges, 512, load=load, miss_limit=4, autoclear=True)

        # No stall and no removed period while the reference is away (zeros past the
        # startup acquisition).
        zeros = [z for z in rec.zeros if z > 3]
        self.assertEqual({b - a for a, b in zip(zeros, zeros[1:])}, {lmfc})
        # The miss is reported once, independently; sync is never withdrawn.
        self.assertEqual(len(rec.rises["missed"]), 1)
        self.assertTrue(192 < rec.rises["missed"][0] < 256)
        self.assertEqual(rec.rises["lost"], [])
        self.assertEqual(rec.falls["synced"], [])
        # Acquisition, then re-acquisition of the same round; the miss count returns to 0.
        self.assertEqual(len(rec.rises["realigned"]), 2)
        self.assertTrue(256 < rec.rises["realigned"][1] < 256 + 8)
        self.assertEqual(rec.missed_count_max, 1)
        self.assertEqual(rec.missed_count_end, 0)

    def test_long_loss_and_reacquire(self):
        # A long absence withdraws synced after miss_limit misses while the grid keeps
        # running; the report saturates instead of growing, and a later edge re-acquires
        # within one multiframe period without duplicating a grid point.
        lmfc, load = 16, 5
        edges = {0, 64, 403, 467, 531, 595, 659}
        rec   = run_monitor(lmfc, edges, 700, load=load, miss_limit=3)

        # Loss is declared once, the unaligned segment has a clear status.
        self.assertEqual(len(rec.rises["lost"]), 1)
        self.assertEqual(len(rec.falls["synced"]), 1)
        # The miss report saturates at miss_limit however long the absence lasts.
        self.assertEqual(rec.missed_count_max, 3)
        self.assertEqual(rec.missed_count_end, 0)

        # The grid never stalls; past the startup acquisition the recovery boundary is the
        # only irregular spacing and no grid point is produced twice.
        zeros    = [z for z in rec.zeros if z > 3]
        spacings = [b - a for a, b in zip(zeros, zeros[1:])]
        self.assertEqual(len(set(spacings)), 2)
        self.assertEqual(spacings.count(lmfc), len(spacings) - 1)
        self.assertGreater(min(spacings), 1)
        self.assertEqual(zeros, sorted(set(zeros)))

        # Recovery is visible within one multiframe period: synced rises right at the
        # re-acquiring edge and a grid point follows within lmfc_cycles clocks.
        self.assertEqual(len(rec.rises["synced"]), 2)
        reacquire = rec.rises["synced"][1]
        self.assertTrue(403 < reacquire <= 403 + 4)
        zero_after = min(z for z in zeros if z >= reacquire)
        self.assertLessEqual(zero_after - reacquire, lmfc)

    def test_stray_edge_ignored(self):
        # An edge that the boundary and the round state do not both confirm is not a new
        # legal round: it disturbs neither the grid nor the report.
        lmfc, load = 16, 5
        edges = {0, 64, 80, 100, 128, 192, 256} # 80: right boundary, wrong round; 100: wrong boundary
        rec   = run_monitor(lmfc, edges, 320, load=load, miss_limit=4, clears={70})

        zeros = [z for z in rec.zeros if z > 3]
        self.assertEqual({b - a for a, b in zip(zeros, zeros[1:])}, {lmfc})
        self.assertEqual(rec.rises["missed"], [])
        self.assertEqual(rec.rises["lost"], [])
        self.assertEqual(rec.falls["synced"], [])
        self.assertEqual(rec.missed_count_max, 0)
        # After the clear at 70, the strays set nothing; only the next legitimate edge
        # reports an adjustment.
        self.assertEqual(len(rec.rises["adjusted"]), 2)
        self.assertTrue(rec.rises["adjusted"][0] < 70)
        self.assertTrue(128 < rec.rises["adjusted"][1] < 128 + 8)
        self.assertEqual(len(rec.rises["realigned"]), 1)
        self.assertTrue(rec.rises["realigned"][0] < 8)

    def test_jittered_reference(self):
        # SYSREF edges jittered by one input sample period: the confirmed grid points stay
        # within one clock of the round period, edges further off are reported as misses
        # and sync is kept.
        lmfc, load = 16, 5
        edges = {0, 64, 129, 191, 257, 319, 385} # jitter 0, 0, +1, -1, +1, -1, +1
        rec   = run_monitor(lmfc, edges, 512, load=load, miss_limit=4)

        zeros    = [z for z in rec.zeros if z > 3]
        spacings = {b - a for a, b in zip(zeros, zeros[1:])}
        self.assertLessEqual(spacings, {lmfc - 1, lmfc, lmfc + 1})
        self.assertEqual(rec.falls["synced"], [])
        self.assertEqual(rec.rises["lost"], [])

    def test_flags_sticky_until_clear(self):
        # Established events stay reviewable until clear; clear empties the report but does
        # not touch the round state.
        lmfc, load = 16, 5
        rec   = run_monitor(lmfc, {0, 64}, 400, load=load, miss_limit=2, clears={300})

        self.assertEqual(len(rec.rises["missed"]), 1)
        self.assertEqual(len(rec.rises["lost"]),   1)
        # Both flags hold from their event until the clear.
        self.assertEqual(len(rec.falls["missed"]), 1)
        self.assertEqual(len(rec.falls["lost"]),   1)
        self.assertTrue(300 <= rec.falls["missed"][0] <= 303)
        self.assertTrue(300 <= rec.falls["lost"][0]   <= 303)
        self.assertLess(rec.rises["missed"][0], rec.rises["lost"][0])
        # The state is not cleared: sync stays withdrawn, the saturated count stays readable.
        self.assertEqual(rec.missed_count_end, 2)
        self.assertEqual(len(rec.falls["synced"]), 1)


if __name__ == "__main__":
    unittest.main()
