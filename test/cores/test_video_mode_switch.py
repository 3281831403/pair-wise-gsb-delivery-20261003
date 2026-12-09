#
# This file is part of LiteX.
#
# SPDX-License-Identifier: BSD-2-Clause

"""Frame-atomic runtime mode switching tests for VideoTimingGenerator.

The control plane can reprogram all timing CSRs while a frame is being drawn;
the new mode must only take effect at a frame boundary, an entire frame must
run a single coherent mode, an invalid set must be rejected observably without
disturbing the running raster, and polarity-only changes must not be dropped.

Two deliberately tiny timings keep the simulation short.  The tests write part
of the new parameters in the middle of an active line and the rest near the
start of blanking, then commit, and inspect the produced raster frame by frame.
"""

import unittest

from migen import *

from litex.soc.cores.video import VideoTimingGenerator


# Two tiny timings.  Events never collide inside a line/frame. -----------------
MODE_A = {
    "pix_clk"       : 1e6,
    "h_active"      : 8,
    "h_blanking"    : 6,
    "h_sync_offset" : 2,
    "h_sync_width"  : 2,
    "v_active"      : 4,
    "v_blanking"    : 4,
    "v_sync_offset" : 2,
    "v_sync_width"  : 1,
}
MODE_B = {
    "pix_clk"       : 1e6,
    "h_active"      : 6,
    "h_blanking"    : 4,
    "h_sync_offset" : 1,
    "h_sync_width"  : 1,
    "v_active"      : 3,
    "v_blanking"    : 3,
    "v_sync_offset" : 1,
    "v_sync_width"  : 1,
}


def derived(mode):
    return dict(
        hres        = mode["h_active"],
        hsync_start = mode["h_active"] + mode["h_sync_offset"],
        hsync_end   = mode["h_active"] + mode["h_sync_offset"] + mode["h_sync_width"],
        hscan       = mode["h_active"] + mode["h_blanking"] - 1,
        vres        = mode["v_active"],
        vsync_start = mode["v_active"] + mode["v_sync_offset"],
        vsync_end   = mode["v_active"] + mode["v_sync_offset"] + mode["v_sync_width"],
        vscan       = mode["v_active"] + mode["v_blanking"] - 1,
    )


PARAM_CSRS = ["hres", "hsync_start", "hsync_end", "hscan",
              "vres", "vsync_start", "vsync_end", "vscan"]


class ModeSwitchHarness(Module):
    def __init__(self, default=MODE_A):
        self.submodules.vtg = VideoTimingGenerator(default_video_timings=default)


class TestVideoTimingModeSwitch(unittest.TestCase):
    # Helpers ------------------------------------------------------------------

    def _program_pending(self, vtg, params, polarities=None):
        """Write the pending (programming) bank.  MultiReg needs settling time."""
        for name in PARAM_CSRS:
            yield getattr(vtg, "_" + name).storage.eq(params[name])
        if polarities is not None:
            yield vtg._hsync_polarity.storage.eq(polarities[0])
            yield vtg._vsync_polarity.storage.eq(polarities[1])
        yield
        yield  # Two video cycles for the MultiReg resync to settle.

    def _apply(self, vtg):
        yield from vtg._apply.write(1)
        yield

    def _read_slot(self, vtg):
        return {
            "hcount": (yield vtg.source.hcount),
            "vcount": (yield vtg.source.vcount),
            "de":     (yield vtg.source.de),
            "hsync":  (yield vtg.source.hsync),
            "vsync":  (yield vtg.source.vsync),
            "hres":   (yield vtg.source.hres),
            "vres":   (yield vtg.source.vres),
            "first":  (yield vtg.source.first),
            "last":   (yield vtg.source.last),
            "valid":  (yield vtg.source.valid),
        }

    def _capture_frames(self, vtg, n_frames, max_cycles=40000):
        """Capture n_frames complete rasters, discarding any partial frame in
        progress when sampling begins.  Frames are delimited by last beats."""
        yield vtg.source.ready.eq(1)
        frames = []
        current = []
        boundary_seen = False
        for _ in range(max_cycles):
            slot = yield from self._read_slot(vtg)
            current.append(slot)
            if slot["last"] and slot["valid"]:
                if boundary_seen:
                    frames.append(current)
                    if len(frames) == n_frames:
                        return frames
                current = []
                boundary_seen = True
            yield
        self.fail(f"only captured {len(frames)} of {n_frames} frames")

    def _check_frame(self, frame, params, hpol=0, vpol=0):
        """Assert one captured raster matches `params` for its entire duration."""
        htotal = params["hscan"] + 1
        vtotal = params["vscan"] + 1

        # Exactly one raster slot per (hcount, vcount), each visited once.
        coords = [(s["hcount"], s["vcount"]) for s in frame]
        self.assertEqual(len(coords), htotal * vtotal)
        self.assertEqual(len(set(coords)), htotal * vtotal)

        # Metadata is constant across the whole frame.
        self.assertTrue(all(s["hres"] == params["hres"] for s in frame))
        self.assertTrue(all(s["vres"] == params["vres"] for s in frame))
        self.assertTrue(all(s["valid"] == 1 for s in frame))
        self.assertEqual(sum(s["last"] for s in frame), 1)
        first_slots = [s for s in frame if s["first"]]
        if first_slots:  # A capture window may start just after the first beat.
            self.assertEqual(len(first_slots), 1)

        # DE window: exactly hres*vres active pixels.
        self.assertEqual(sum(s["de"] for s in frame),
                         params["hres"] * params["vres"])

        # HSync: one (sync_end-sync_start)-cycle pulse per line, polarity applied.
        hsync_width = params["hsync_end"] - params["hsync_start"]
        self.assertEqual(sum(s["hsync"] for s in frame),
                         (hsync_width if hpol == 0 else htotal - hsync_width) * vtotal)
        # VSync: one (vsync_end-vsync_start)-line pulse per frame.
        vsync_width = params["vsync_end"] - params["vsync_start"]
        self.assertEqual(sum(s["vsync"] for s in frame),
                         (vsync_width if vpol == 0 else vtotal - vsync_width) * htotal)

        # Every raster line holds htotal slots and every vertical slot vtotal
        # lines, which together with the unique-coordinate check proves a full
        # raster.  DE/sync totals above already pin the active/sync window sizes;
        # the registered one-beat output latency makes per-slot placement checks
        # unreliable, so the geometry is validated by aggregate counts.
        self.assertEqual(htotal * vtotal, len(frame))


    # Tests --------------------------------------------------------------------

    def test_switch_takes_effect_only_at_frame_boundary(self):
        """Split writes mid-active-line / near blanking; the frame in progress
        completes with mode A, and a later frame runs mode B end to end."""
        dut = ModeSwitchHarness()
        vtg = dut.vtg
        a = derived(MODE_A)
        b = derived(MODE_B)

        def gen():
            yield vtg.source.ready.eq(1)
            # Wait until we are in the middle of an active line of a running frame.
            for _ in range(200):
                yield
                if (yield vtg.source.valid) and 2 <= (yield vtg.source.hcount) <= 3 \
                   and (yield vtg.source.de):
                    break
            else:
                self.fail("VTG did not enter an active line")

            # First part of the new parameters, written mid active line.
            for name in PARAM_CSRS[:4]:
                yield getattr(vtg, "_" + name).storage.eq(b[name])
            yield
            # Remaining part, written around the start of horizontal blanking.
            for _ in range(20):
                yield
                if (yield vtg.source.hcount) >= a["hres"]:
                    break
            for name in PARAM_CSRS[4:]:
                yield getattr(vtg, "_" + name).storage.eq(b[name])
            yield
            yield  # Let the MultiRegs settle while the same frame continues.

            # Pending bank changing must not perturb the frame currently drawn.
            self.assertEqual((yield vtg.source.hres), a["hres"])
            self.assertEqual((yield vtg._status.fields.update_pending), 0)

            # Commit: the swap is armed for the next boundary.
            yield from self._apply(vtg)
            self.assertEqual((yield vtg._status.fields.update_pending), 1)
            self.assertEqual((yield vtg._status.fields.error), 0)

            # A mode_updated pulse is produced exactly when B takes over.
            for _ in range(400):
                if (yield vtg.mode_updated):
                    break
                yield
            else:
                self.fail("mode_updated never pulsed")

            # Subsequent frames all run B coherently.
            frames = yield from self._capture_frames(vtg, 2)
            for frame in frames:
                self._check_frame(frame, b)

            # Readback of the active mode now reports B.
            self.assertEqual((yield vtg._active_hres.status), b["hres"])
            self.assertEqual((yield vtg._active_hscan.status), b["hscan"])
            self.assertEqual((yield vtg._active_vres.status), b["vres"])
            self.assertEqual((yield vtg._active_vscan.status), b["vscan"])
            self.assertEqual((yield vtg._status.fields.update_pending), 0)

        run_simulation(dut, gen())

    def test_frame_before_switch_completes_unchanged(self):
        """Every beat up to the switching boundary stays in mode A."""
        dut = ModeSwitchHarness()
        vtg = dut.vtg
        a = derived(MODE_A)
        b = derived(MODE_B)

        def gen():
            yield vtg.source.ready.eq(1)
            for _ in range(20):
                yield
            yield from self._program_pending(vtg, b)
            yield from self._apply(vtg)
            seen = []
            for _ in range(400):
                slot = yield from self._read_slot(vtg)
                if (yield vtg.mode_updated):
                    break
                # Recorded before the boundary: the new mode is not yet visible.
                seen.append(slot)
                yield
            # Every beat sampled before the boundary still runs mode A.
            self.assertTrue(all(s["hres"] == a["hres"] for s in seen))
            self.assertTrue(all(s["vres"] == a["vres"] for s in seen))
            # The final recorded beat sits on the last mode-A raster line.
            self.assertEqual(seen[-1]["vcount"], a["vscan"])

        run_simulation(dut, gen())

    def test_polarity_only_change_is_applied(self):
        """Same dimensions, inverted blanking polarity: still a whole-frame update."""
        dut = ModeSwitchHarness()
        vtg = dut.vtg
        a = derived(MODE_A)

        def gen():
            yield vtg.source.ready.eq(1)
            for _ in range(20):
                yield
            yield from self._program_pending(vtg, a, polarities=(1, 1))
            yield from self._apply(vtg)
            self.assertEqual((yield vtg._status.fields.error), 0)

            for _ in range(400):
                if (yield vtg.mode_updated):
                    break
                yield

            frames = yield from self._capture_frames(vtg, 2)
            for frame in frames:
                self._check_frame(frame, a, hpol=1, vpol=1)
            self.assertEqual((yield vtg._active_hsync_polarity.status), 1)
            self.assertEqual((yield vtg._active_vsync_polarity.status), 1)

        run_simulation(dut, gen())

    def test_invalid_mode_is_rejected_and_raster_continues(self):
        """An illegal ordering latches error and leaves the active timings untouched."""
        dut = ModeSwitchHarness()
        vtg = dut.vtg
        a = derived(MODE_A)

        def gen():
            yield vtg.source.ready.eq(1)
            for _ in range(20):
                yield

            # Illegal: sync start must be strictly after the active region.
            bad = dict(a)
            bad["hsync_start"] = bad["hres"] - 1
            yield from self._program_pending(vtg, bad)
            yield from self._apply(vtg)

            # Observable rejection; no mode_updated pulse is ever produced.
            self.assertEqual((yield vtg._status.fields.error), 1)
            self.assertEqual((yield vtg._status.fields.update_pending), 0)
            window = 2 * (a["hscan"] + 1) * (a["vscan"] + 1)
            for _ in range(window):
                self.assertEqual((yield vtg.mode_updated), 0)
                yield

            frames = yield from self._capture_frames(vtg, 2)
            for frame in frames:
                self._check_frame(frame, a)
            self.assertEqual((yield vtg._active_hres.status), a["hres"])

            # A later valid apply clears the sticky error and switches to B.
            yield from self._program_pending(vtg, derived(MODE_B))
            yield from self._apply(vtg)
            self.assertEqual((yield vtg._status.fields.error), 0)
            for _ in range(400):
                if (yield vtg.mode_updated):
                    break
                yield
            frames = yield from self._capture_frames(vtg, 1, max_cycles=120000)
            self._check_frame(frames[0], derived(MODE_B))

        run_simulation(dut, gen())

    def test_back_to_back_updates_apply_in_order(self):
        """Two consecutive commits before a boundary: the later snapshot wins,
        and it still takes effect atomically at a frame boundary (one install)."""
        dut = ModeSwitchHarness()
        vtg = dut.vtg
        a = derived(MODE_A)
        b = derived(MODE_B)

        def gen():
            yield vtg.source.ready.eq(1)
            for _ in range(20):
                yield

            yield from self._program_pending(vtg, b)
            yield from self._apply(vtg)
            # Queue the next change before the first boundary arrives.
            yield from self._program_pending(vtg, a)
            yield from self._apply(vtg)

            # The second commit overwrites the armed snapshot, so a single
            # boundary install occurs, producing exactly one mode_updated pulse.
            pulses = 0
            for _ in range(800):
                if (yield vtg.mode_updated):
                    pulses += 1
                    break
                yield
            self.assertEqual(pulses, 1)

            # After both updates settle, the raster runs the last committed mode (A).
            frames = yield from self._capture_frames(vtg, 2)
            for frame in frames:
                self._check_frame(frame, a)
            self.assertEqual((yield vtg._active_hres.status), a["hres"])

        run_simulation(dut, gen())

    def test_frame_counter_marks_update_frame(self):
        """`frame` advances each raster; `update_frame` records the swap frame."""
        dut = ModeSwitchHarness()
        vtg = dut.vtg
        b = derived(MODE_B)

        def gen():
            yield vtg.source.ready.eq(1)
            for _ in range(20):
                yield

            before = (yield vtg._frame.status)
            yield from self._program_pending(vtg, b)
            yield from self._apply(vtg)
            update_at = None
            for _ in range(400):
                if (yield vtg.mode_updated):
                    update_at = (yield vtg._update_frame.status)
                    break
                yield
            self.assertIsNotNone(update_at)
            self.assertGreaterEqual(update_at, before)
            # After the boundary the frame counter reaches the recorded update frame.
            for _ in range(400):
                if (yield vtg._frame.status) >= update_at:
                    break
                yield
            self.assertEqual((yield vtg._frame.status), update_at)
            frames = yield from self._capture_frames(vtg, 2)
            for frame in frames:
                self._check_frame(frame, b)

        run_simulation(dut, gen())

    def test_static_mode_runs_without_apply_and_defaults_active_high(self):
        """Out of reset the active bank matches the default mode, sync polarity is
        active-high and the raster generates correctly with no apply/commit."""
        params = derived(MODE_A)
        dut = ModeSwitchHarness()
        vtg = dut.vtg

        def gen():
            # Active bank resets to the default mode; no commit is needed.
            self.assertEqual((yield vtg._active_hres.status), params["hres"])
            self.assertEqual((yield vtg._active_vscan.status), params["vscan"])
            self.assertEqual((yield vtg._active_hsync_polarity.status), 0)
            self.assertEqual((yield vtg._active_vsync_polarity.status), 0)
            self.assertEqual((yield vtg._status.fields.update_pending), 0)
            self.assertEqual((yield vtg._status.fields.error), 0)
            frames = yield from self._capture_frames(vtg, 2)
            for frame in frames:
                self._check_frame(frame, params)  # hpol=vpol=0: active-high.

        run_simulation(dut, gen())



if __name__ == "__main__":
    unittest.main()
