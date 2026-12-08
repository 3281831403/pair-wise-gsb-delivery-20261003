import json
import shutil
import subprocess
import unittest
from pathlib import Path

from amaranth.back import verilog
from amaranth.hdl import Period
from amaranth.sim import Simulator

from .utils import FHDLTestCase
from examples.basic.dynamic_divider import GlitchlessDivider


ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "divider"

# Row column indices returned by :func:`simulate`.
OUT, ACTIVE, PENDING, READY, ERROR, APPLIED = range(6)


def phase_lengths(ratio):
    """High and low phase lengths (in input beats) for ``ratio``."""
    return ratio // 2, ratio - ratio // 2


class Requester:
    """Stateful valid/ready driver invoked once per beat.

    Requests are queued in order; the head request keeps ``ratio_valid`` high
    until the beat after the interface reports ``ratio_ready``, then the next
    queued ratio is driven immediately.  This reproduces a back-to-back pair
    where the second request is presented while the pending slot is occupied,
    exercising the explicit not-ready backpressure.
    """

    def __init__(self, dut):
        self.dut = dut
        self.queue = []
        self.last_ready = 0

    def present(self, ratio):
        self.queue.append(ratio)

    def drive(self, ctx):
        if self.queue:
            ctx.set(self.dut.ratio, self.queue[0])
            ctx.set(self.dut.ratio_valid, 1)
            if self.last_ready:
                ctx.set(self.dut.ratio_valid, 0)
                self.queue.pop(0)

    def note_ready(self, ready):
        self.last_ready = ready


def simulate(dut, cycles, schedule, vcd_name, controller=None):
    """Run ``dut`` for exactly ``cycles`` sync beats on a single time base.

    ``schedule`` maps a post-edge beat index to a callable that drives inputs
    before that edge; ``controller`` (a :class:`Requester`) is invoked every
    beat.  The post-edge value of every observable signal is recorded, and a
    VCD is written under ``build/divider``.
    """
    BUILD.mkdir(parents=True, exist_ok=True)
    rows = []

    async def harness(ctx):
        ctx.set(dut.ratio_valid, 0)
        for _ in range(cycles):
            index = len(rows)
            if controller is not None:
                controller.drive(ctx)
            if index in schedule:
                schedule[index](ctx)
            _, _, out, active, pending, ready, err, applied = (
                await ctx.tick().sample(
                    dut.o, dut.active_ratio, dut.pending, dut.ratio_ready,
                    dut.error, dut.applied))
            rows.append((out, active, pending, ready, err, applied))
            if controller is not None:
                controller.note_ready(ready)

    sim = Simulator(dut)
    sim.add_clock(Period(us=1))
    sim.add_testbench(harness)
    traces = [
        dut.ratio, dut.ratio_valid, dut.ratio_ready, dut.error,
        dut.active_ratio, dut.pending, dut.applied, dut.o,
        dut._phase, dut._active, dut._queued, dut._has_queued,
    ]
    with (BUILD / vcd_name).open("w") as vcd_file, \
            (BUILD / (vcd_name + ".gtkw")).open("w") as gtkw_file:
        with sim.write_vcd(vcd_file, gtkw_file, traces=traces):
            sim.run()
    return rows


def output_phases(rows):
    """Group sampled output beats into ``(level, length)`` phases."""
    phases = []
    run_start = 0
    last_level = rows[0][OUT]
    for index, row in enumerate(rows):
        level = row[OUT]
        if level != last_level:
            phases.append((last_level, index - run_start))
            run_start = index
            last_level = level
    phases.append((last_level, len(rows) - run_start))
    return phases


def rising_edges(rows):
    """Beat indices at which the output rises (start of a period)."""
    return [
        index for index in range(1, len(rows))
        if rows[index][OUT] == 1 and rows[index - 1][OUT] == 0
    ]


def first_index(rows, column, value):
    return next(i for i, row in enumerate(rows) if row[column] == value)


class DynamicDividerTestCase(FHDLTestCase):
    def test_power_on_keeps_declared_default_ratio(self):
        dut = GlitchlessDivider(width=4, default_ratio=4)
        rows = simulate(dut, 24, {}, "default.vcd")
        # Output is high on the first post-reset beat and the active ratio is
        # the constructor-declared default until a reconfiguration applies.
        self.assertEqual(rows[0][OUT], 1)
        self.assertTrue(all(row[ACTIVE] == 4 for row in rows))
        self.assertTrue(all(row[APPLIED] == 0 for row in rows))
        self.assertEqual(
            [length for _, length in output_phases(rows)],
            [2, 2] * 6)

    def test_static_ratio_frequency_is_exact(self):
        for ratio in (2, 3, 4, 5, 7, 8):
            with self.subTest(ratio=ratio):
                dut = GlitchlessDivider(width=4, default_ratio=ratio)
                rows = simulate(dut, ratio * 6, {}, f"static_{ratio}.vcd")
                high, low = phase_lengths(ratio)
                # Six complete periods fit exactly, each opening high.
                self.assertEqual(output_phases(rows),
                                 [(1, high), (0, low)] * 6)
                gaps = [b - a for a, b in zip(rising_edges(rows),
                                               rising_edges(rows)[1:])]
                self.assertEqual(gaps, [ratio] * (len(gaps)))

    def test_change_right_after_reset_release(self):
        dut = GlitchlessDivider(width=4, default_ratio=4)
        ctrl = Requester(dut)
        schedule = {0: lambda ctx: ctrl.present(6)}
        rows = simulate(dut, 24, schedule, "reset_release.vcd", ctrl)
        # The first complete period (beats 0-3) stays on default ratio 4; the
        # request becomes effective exactly at the next period boundary.
        self.assertEqual(rows[0][ACTIVE], 4)
        applied_at = first_index(rows, APPLIED, 1)
        self.assertEqual(applied_at, 4)
        self.assertEqual(rows[applied_at][ACTIVE], 6)
        self.assertEqual(output_phases(rows)[:4],
                         [(1, 2), (0, 2), (1, 3), (0, 3)])

    def test_change_on_last_beat_of_high_phase(self):
        dut = GlitchlessDivider(width=4, default_ratio=4)
        ctrl = Requester(dut)
        # N=4 high phase covers beats 0-1; present on the last high beat (1).
        schedule = {1: lambda ctx: ctrl.present(5)}
        rows = simulate(dut, 24, schedule, "high_last_beat.vcd", ctrl)
        # The in-progress N=4 period still finishes with full 2+2 phases.
        self.assertEqual(output_phases(rows)[:2], [(1, 2), (0, 2)])
        applied_at = first_index(rows, APPLIED, 1)
        self.assertEqual(rows[applied_at][ACTIVE], 5)
        self.assertEqual(applied_at, 4)
        # Odd N=5 enters from the next complete period: high 2, low 3.
        self.assertEqual(output_phases(rows)[2:4], [(1, 2), (0, 3)])

    def test_change_in_middle_of_low_phase(self):
        dut = GlitchlessDivider(width=4, default_ratio=4)
        ctrl = Requester(dut)
        # N=4 low phase spans beats 2-3; present in its middle (beat 2).
        schedule = {2: lambda ctx: ctrl.present(6)}
        rows = simulate(dut, 28, schedule, "low_middle.vcd", ctrl)
        # The request is accepted on beat 3, so the whole current period
        # finishes at the old ratio and the next complete period (beats 4-7)
        # also remains N=4; the low phase keeps its full 2-beat width.
        self.assertEqual(output_phases(rows)[:4],
                         [(1, 2), (0, 2), (1, 2), (0, 2)])
        applied_at = first_index(rows, APPLIED, 1)
        self.assertEqual(rows[applied_at][ACTIVE], 6)
        self.assertEqual(applied_at, 8)
        self.assertEqual(output_phases(rows)[4:6], [(1, 3), (0, 3)])

    def test_back_to_back_changes_and_pending_backpressure(self):
        dut = GlitchlessDivider(width=4, default_ratio=4)
        ctrl = Requester(dut)
        # First request at beat 2 fills the single slot; the second follows
        # immediately at beat 3 and must wait for the slot to drain.
        schedule = {
            2: lambda ctx: ctrl.present(6),
            3: lambda ctx: ctrl.present(8),
        }
        rows = simulate(dut, 40, schedule, "back_to_back.vcd", ctrl)
        # Between the first acceptance and the boundary, pending is high and a
        # newly presented request sees ready low.
        self.assertTrue(any(
            row[PENDING] == 1 and row[READY] == 0 for row in rows[:8]))
        applied = [row[ACTIVE] for row in rows if row[APPLIED]]
        self.assertEqual(applied[:2], [6, 8])
        phases = output_phases(rows)
        self.assertLess(phases.index((1, 3)), phases.index((1, 4)))

    def test_not_ready_gives_explicit_interface_reaction(self):
        dut = GlitchlessDivider(width=4, default_ratio=4)
        ctrl = Requester(dut)
        schedule = {2: lambda ctx: ctrl.present(6)}
        rows = simulate(dut, 24, schedule, "not_ready.vcd", ctrl)
        # While the slot holds the request, pending=1 and ready is low on at
        # least one beat before the boundary: an explicit, observable refusal.
        self.assertTrue(any(
            row[PENDING] == 1 and row[READY] == 0 for row in rows))

    def test_illegal_ratio_is_refused_with_error(self):
        for bad_ratio, name in ((1, "illegal_one.vcd"), (0, "illegal_zero.vcd")):
            with self.subTest(bad_ratio=bad_ratio):
                dut = GlitchlessDivider(width=4, default_ratio=4)
                schedule = {
                    2: lambda ctx, r=bad_ratio: (
                        ctx.set(dut.ratio, r), ctx.set(dut.ratio_valid, 1)),
                    4: lambda ctx: ctx.set(dut.ratio_valid, 0),
                }
                rows = simulate(dut, 16, schedule, name)
                window = rows[2:4]
                self.assertTrue(all(row[READY] == 0 for row in window))
                self.assertTrue(all(row[ERROR] == 1 for row in window))
                self.assertTrue(all(row[ACTIVE] == 4 for row in rows))
                self.assertTrue(all(row[APPLIED] == 0 for row in rows))

    def test_odd_ratio_never_emits_sub_one_beat_pulse(self):
        dut = GlitchlessDivider(width=3, default_ratio=3)
        rows = simulate(dut, 39, {}, "odd_min_pulse.vcd")
        phases = output_phases(rows)
        self.assertTrue(all(length >= 1 for _, length in phases))
        # 39 beats = 13 complete N=3 periods, each high 1 then low 2.
        self.assertEqual(phases, [(1, 1), (0, 2)] * 13)

    def test_mixed_long_and_short_ratios_small_width(self):
        dut = GlitchlessDivider(width=3, default_ratio=2)
        sequence = [7, 2, 5, 3, 6, 2, 4]
        ctrl = Requester(dut)
        schedule = {}
        beat = 1
        for ratio in sequence:
            schedule[beat] = (lambda r: (lambda ctx: ctrl.present(r)))(ratio)
            beat += ratio + 4  # allow a full period plus slack per ratio
        rows = simulate(dut, beat, schedule, "mixed_small_width.vcd", ctrl)
        applied = [row[ACTIVE] for row in rows if row[APPLIED]]
        # Applied ratios form an ordered subsequence and cover every distinct
        # requested ratio; re-using an already-active ratio still strobes.
        cursor = 0
        for value in applied:
            cursor = sequence.index(value, cursor) + 1
        self.assertEqual(set(applied), set(sequence))
        self.assertTrue(all(
            row[ACTIVE] in set(sequence) | {2} for row in rows))
        self.assertTrue(all(length >= 1 for _, length in output_phases(rows)))

    def test_repeating_same_ratio_adds_no_extra_edges(self):
        baseline = GlitchlessDivider(width=4, default_ratio=4)
        dut = GlitchlessDivider(width=4, default_ratio=4)
        ctrl = Requester(dut)
        schedule = {4 + i: (lambda: (lambda ctx: ctrl.present(4)))()
                    for i in range(4)}
        base_rows = simulate(baseline, 40, {}, "repeat_baseline.vcd")
        rows = simulate(dut, 40, schedule, "repeat_same.vcd", ctrl)
        # Confirmations may strobe, but the output bitstream and every rising
        # edge position must match the untouched baseline: no extra edges.
        self.assertEqual([row[OUT] for row in rows],
                         [row[OUT] for row in base_rows])
        self.assertEqual(rising_edges(rows), rising_edges(base_rows))


class DynamicDividerSynthesisTestCase(FHDLTestCase):
    def _run_yosys(self):
        yosys = shutil.which("yosys")
        if yosys is None:
            self.skipTest("yosys is not available")
        BUILD.mkdir(parents=True, exist_ok=True)
        dut = GlitchlessDivider(width=4, default_ratio=4)
        verilog_path = BUILD / "divider.v"
        json_path = BUILD / "divider.json"
        verilog_path.write_text(verilog.convert(dut, name="top"))
        script = "; ".join([
            f"read_verilog {verilog_path}",
            "synth -top top",
            f"write_json {json_path}",
        ])
        proc = subprocess.run(
            [yosys, "-q", "-p", script],
            cwd=ROOT, capture_output=True, text=True,
        )
        (BUILD / "yosys.log").write_text(proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        return json.loads(json_path.read_text())

    def test_no_latches_and_single_clock_domain(self):
        design = self._run_yosys()
        module = design["modules"]["top"]
        cells = list(module["cells"].values())

        self.assertEqual([c for c in cells if "DLATCH" in c["type"]], [])

        flops = [c for c in cells if "DFF" in c["type"]]
        self.assertTrue(flops)
        # Every sequential element shares the one sync clock net.
        clock_nets = {tuple(c["connections"]["C"]) for c in flops}
        self.assertEqual(len(clock_nets), 1)
        self.assertEqual(tuple(module["ports"]["clk"]["bits"]),
                         next(iter(clock_nets)))
        # Only the single sync domain clock/reset pair is exposed.
        self.assertEqual(set(module["ports"]), {
            "clk", "rst", "ratio", "ratio_valid", "ratio_ready", "error",
            "active_ratio", "pending", "applied", "o",
        })
