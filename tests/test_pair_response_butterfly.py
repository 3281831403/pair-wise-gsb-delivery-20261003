"""Cycle-accurate tests for the paired butterfly response channel."""

from __future__ import annotations

import random

import pytest
import shutil
from amaranth.sim import Simulator

from amaranth_fp.building_blocks.pair_response import (
    DualButterflyPairResponder,
    PairLaneFIFO,
)
from amaranth_fp.complex import DualButterflyPairResponder as ComplexPairResponder


WIDTH = 16
MASK = (1 << WIDTH) - 1


def butterfly(pair):
    ar, ai, br, bi, scale0, scale1 = pair
    return (
        (ar + br) & MASK,
        (ai + bi) & MASK,
        scale0,
        (ar - br) & MASK,
        (ai - bi) & MASK,
        scale1,
    )


def run_channel(pairs, *, ready0=True, ready1=True, depth=4, max_cycles=None,
                 ready0_fn=None, ready1_fn=None, width=WIDTH):
    """Run one scenario and collect actual lane handshakes.

    Each returned event is sampled immediately before the clock edge that
    performs the output handshake, so its payload is the payload consumed by
    that handshake.
    """
    dut = DualButterflyPairResponder(
        width=width,
        depth=depth,
        scale_width=8,
        counter_width=32,
        time_width=32,
    )
    events0 = []
    events1 = []
    cycle_count = 0

    if max_cycles is None:
        max_cycles = max(200, len(pairs) * 30 + depth * 20)

    async def bench(ctx):
        nonlocal cycle_count

        ctx.set(dut.reset, 1)
        ctx.set(dut.in_valid, 0)
        ctx.set(dut.out0_ready, 0)
        ctx.set(dut.out1_ready, 0)
        await ctx.tick()
        ctx.set(dut.reset, 0)
        await ctx.tick()

        input_index = 0
        for cycle in range(max_cycles):
            cycle_count = cycle
            r0 = ready0_fn(cycle, len(events0), input_index) if ready0_fn else int(ready0)
            r1 = ready1_fn(cycle, len(events1), input_index) if ready1_fn else int(ready1)
            ctx.set(dut.out0_ready, int(bool(r0)))
            ctx.set(dut.out1_ready, int(bool(r1)))

            if input_index < len(pairs):
                pair = pairs[input_index]
                ctx.set(dut.in_valid, 1)
                ctx.set(dut.a_re, pair[0])
                ctx.set(dut.a_im, pair[1])
                ctx.set(dut.b_re, pair[2])
                ctx.set(dut.b_im, pair[3])
                ctx.set(dut.scale_in0, pair[4])
                ctx.set(dut.scale_in1, pair[5])
            else:
                ctx.set(dut.in_valid, 0)

            if ctx.get(dut.out0_valid) and ctx.get(dut.out0_ready):
                events0.append({
                    "re": ctx.get(dut.out0_re),
                    "im": ctx.get(dut.out0_im),
                    "scale": ctx.get(dut.out0_scale),
                    "pair_id": ctx.get(dut.out0_pair_id),
                    "accept_cycle": ctx.get(dut.out0_accept_cycle),
                    "cycle": cycle,
                })
            if ctx.get(dut.out1_valid) and ctx.get(dut.out1_ready):
                events1.append({
                    "re": ctx.get(dut.out1_re),
                    "im": ctx.get(dut.out1_im),
                    "scale": ctx.get(dut.out1_scale),
                    "pair_id": ctx.get(dut.out1_pair_id),
                    "accept_cycle": ctx.get(dut.out1_accept_cycle),
                    "cycle": cycle,
                })

            await ctx.tick()
            input_index = ctx.get(dut.accept_count)

            if (
                input_index == len(pairs)
                and len(events0) == len(pairs)
                and len(events1) == len(pairs)
            ):
                break

        result = {
            "events0": events0,
            "events1": events1,
            "cycles": cycle_count + 1,
            "accept_count": ctx.get(dut.accept_count),
            "completed0": ctx.get(dut.completed_count0),
            "completed1": ctx.get(dut.completed_count1),
            "pair_completed": ctx.get(dut.pair_completed_count),
            "outstanding": ctx.get(dut.outstanding_pairs),
            "occupancy0": ctx.get(dut.out0_occupancy),
            "occupancy1": ctx.get(dut.out1_occupancy),
            "last_id0": ctx.get(dut.last_completed_id0),
            "last_id1": ctx.get(dut.last_completed_id1),
            "dut": dut,
        }
        bench.result = result

    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_testbench(bench)
    sim.run()
    return bench.result


def expected_events(pairs, lane):
    result = []
    for pair_id, pair in enumerate(pairs):
        sum_re, sum_im, scale0, diff_re, diff_im, scale1 = butterfly(pair)
        if lane == 0:
            payload = (sum_re, sum_im, scale0)
        else:
            payload = (diff_re, diff_im, scale1)
        result.append((*payload, pair_id))
    return result


class TestPairedButterflyChannel:
    def test_equal_inputs_produce_zero_and_valid_lane_with_pair_metadata(self):
        pairs = [(10, 5, 10, 5, 3, 7)]
        result = run_channel(pairs)

        assert [(e["re"], e["im"], e["scale"], e["pair_id"]) for e in result["events0"]] == [
            (20, 10, 3, 0)
        ]
        assert [(e["re"], e["im"], e["scale"], e["pair_id"]) for e in result["events1"]] == [
            (0, 0, 7, 0)
        ]
        assert result["accept_count"] == 1
        assert result["completed0"] == 1
        assert result["completed1"] == 1
        assert result["pair_completed"] == 1
        assert result["outstanding"] == 0

    def test_repeated_equal_complex_values_are_distinguished_by_pair_id_and_time(self):
        value = (7, 3, 7, 3, 11, 22)
        pairs = [value for _ in range(8)]
        result = run_channel(pairs, depth=4)

        expected0 = expected_events(pairs, 0)
        expected1 = expected_events(pairs, 1)
        got0 = [(e["re"], e["im"], e["scale"], e["pair_id"]) for e in result["events0"]]
        got1 = [(e["re"], e["im"], e["scale"], e["pair_id"]) for e in result["events1"]]
        assert got0 == expected0
        assert got1 == expected1
        assert [e["pair_id"] for e in result["events0"]] == list(range(8))
        assert [e["pair_id"] for e in result["events1"]] == list(range(8))
        assert [e["accept_cycle"] for e in result["events0"]] == list(range(1, 9))
        assert [e["accept_cycle"] for e in result["events1"]] == list(range(1, 9))
        assert result["pair_completed"] == 8
        assert result["completed0"] == 8
        assert result["completed1"] == 8

    def test_one_lane_consumption_does_not_complete_pair(self):
        pairs = [(i + 1, i + 2, i + 3, i + 4, i, i + 10) for i in range(5)]

        dut = ComplexPairResponder(width=16, depth=8)

        async def scenario(ctx):
            ctx.set(dut.reset, 1)
            await ctx.tick()
            ctx.set(dut.reset, 0)
            await ctx.tick()

            ctx.set(dut.out1_ready, 0)
            ctx.set(dut.out0_ready, 1)
            for index, pair in enumerate(pairs):
                while not ctx.get(dut.in_ready):
                    await ctx.tick()
                ctx.set(dut.in_valid, 1)
                ctx.set(dut.a_re, pair[0])
                ctx.set(dut.a_im, pair[1])
                ctx.set(dut.b_re, pair[2])
                ctx.set(dut.b_im, pair[3])
                ctx.set(dut.scale_in0, pair[4])
                ctx.set(dut.scale_in1, pair[5])
                await ctx.tick()
            ctx.set(dut.in_valid, 0)

            for _ in range(12):
                await ctx.tick()

            assert ctx.get(dut.accept_count) == 5
            assert ctx.get(dut.completed_count0) == 5
            assert ctx.get(dut.completed_count1) == 0
            assert ctx.get(dut.pair_completed_count) == 0
            assert ctx.get(dut.out1_occupancy) == 5

            ctx.set(dut.out1_ready, 1)
            for _ in range(12):
                await ctx.tick()

            assert ctx.get(dut.completed_count1) == 5
            assert ctx.get(dut.pair_completed_count) == 5
            assert ctx.get(dut.outstanding_pairs) == 0

        sim = Simulator(dut)
        sim.add_clock(1e-6)
        sim.add_testbench(scenario)
        sim.run()

    def test_stalled_lane_does_not_block_other_granted_lane(self):
        pairs = [(i + 1, 100 + i, i + 20, 200 + i, i, 100 + i) for i in range(8)]

        def ready1(cycle, completed, accepted):
            return cycle >= 10

        result = run_channel(
            pairs,
            ready0=True,
            ready1_fn=ready1,
            depth=2,
            max_cycles=120,
        )

        assert result["accept_count"] == 8
        assert result["completed0"] == 8
        assert result["completed1"] == 8
        assert result["pair_completed"] == 8
        assert result["events0"] == [
            {
                "re": (p[0] + p[2]) & MASK,
                "im": (p[1] + p[3]) & MASK,
                "scale": p[4],
                "pair_id": i,
                "accept_cycle": result["events0"][i]["accept_cycle"],
                "cycle": result["events0"][i]["cycle"],
            }
            for i, p in enumerate(pairs)
        ]
        assert [e["pair_id"] for e in result["events1"]] == list(range(8))
        assert result["events1"][0]["cycle"] >= 10
        assert result["outstanding"] == 0

    def test_continuous_throughput_meets_ninety_five_percent(self):
        count = 256
        pairs = [(i & 0x7FFF, (i * 3) & MASK, (i * 5) & MASK, (i * 7) & MASK, i & 0xFF, (i >> 2) & 0xFF)
                 for i in range(count)]
        result = run_channel(pairs, ready0=True, ready1=True, depth=8, max_cycles=1000)

        assert result["completed0"] == count
        assert result["completed1"] == count
        assert result["pair_completed"] == count
        assert [event["cycle"] for event in result["events0"]] == list(range(1, count + 1))
        assert [event["cycle"] for event in result["events1"]] == list(range(1, count + 1))
        # First result appears after the one-cycle registered storage stage;
        # thereafter both lanes complete one item per cycle.  The measured
        # steady throughput is far above the 95% requirement.
        assert result["cycles"] <= count + 4
        throughput = count / max(1, result["cycles"] - 2)
        assert throughput >= 0.95

    def test_long_stall_keeps_fixed_inflight_cap_and_no_false_success(self):
        depth = 3
        dut = DualButterflyPairResponder(width=8, depth=depth, counter_width=16, time_width=16)

        async def scenario(ctx):
            ctx.set(dut.reset, 1)
            await ctx.tick()
            ctx.set(dut.reset, 0)
            await ctx.tick()

            ctx.set(dut.out0_ready, 1)
            ctx.set(dut.out1_ready, 0)
            ctx.set(dut.in_valid, 1)
            ctx.set(dut.a_re, 4)
            ctx.set(dut.a_im, 5)
            ctx.set(dut.b_re, 4)
            ctx.set(dut.b_im, 5)
            ctx.set(dut.scale_in0, 1)
            ctx.set(dut.scale_in1, 2)

            for _ in range(20):
                await ctx.tick()
                if ctx.get(dut.accept_count) == depth:
                    break

            assert ctx.get(dut.accept_count) == depth

            # A long external stall must not grow storage or create lane-1
            # completions merely because diagnostics/status are observed.
            for _ in range(500):
                await ctx.tick()

            assert ctx.get(dut.accept_count) == depth
            assert ctx.get(dut.out1_occupancy) == depth
            assert ctx.get(dut.completed_count1) == 0
            assert ctx.get(dut.diagnostic_event1) == 0
            assert ctx.get(dut.completed_count0) == depth

            ctx.set(dut.in_valid, 0)
            ctx.set(dut.out1_ready, 1)
            for _ in range(depth):
                await ctx.tick()

            assert ctx.get(dut.completed_count1) == depth
            assert ctx.get(dut.pair_completed_count) == depth
            assert ctx.get(dut.out1_occupancy) == 0
            assert ctx.get(dut.outstanding_pairs) == 0

        sim = Simulator(dut)
        sim.add_clock(1e-6)
        sim.add_testbench(scenario)
        sim.run()

    @pytest.mark.parametrize("seed", range(6))
    def test_random_ready_patterns_preserve_payload_and_attribution(self, seed):
        rng = random.Random(seed)
        count = 80
        pairs = [
            (
                rng.randrange(0, 1000),
                rng.randrange(0, 1000),
                rng.randrange(0, 1000),
                rng.randrange(0, 1000),
                rng.randrange(0, 256),
                rng.randrange(0, 256),
            )
            for _ in range(count)
        ]

        def make_ready(probability):
            state = {"value": True}

            def ready(cycle, completed, accepted):
                if cycle % 7 == seed % 7:
                    state["value"] = False
                elif cycle % 7 == (seed + 3) % 7:
                    state["value"] = True
                elif rng.random() < probability:
                    state["value"] = True
                else:
                    state["value"] = False
                return state["value"]

            return ready

        result = run_channel(
            pairs,
            ready0_fn=make_ready(0.82),
            ready1_fn=make_ready(0.72),
            depth=4,
            max_cycles=2000,
        )

        assert result["accept_count"] == count
        assert result["completed0"] == count
        assert result["completed1"] == count
        assert result["pair_completed"] == count
        assert [(e["re"], e["im"], e["scale"], e["pair_id"]) for e in result["events0"]] == expected_events(pairs, 0)
        assert [(e["re"], e["im"], e["scale"], e["pair_id"]) for e in result["events1"]] == expected_events(pairs, 1)
        assert result["outstanding"] == 0

    def test_fifo_bounds_are_fixed_by_parameter(self):
        fifo = PairLaneFIFO(width=8, depth=3, id_width=8, scale_width=4, time_width=8, name="bounded")
        assert fifo.depth == 3
        assert hasattr(fifo, "count")

        dut = DualButterflyPairResponder(width=8, depth=2)
        assert dut.depth == 2
        assert dut.latency == 1


class TestSynthesisReadiness:
    def test_verilog_conversion_and_yosys_check(self, tmp_path):
        from amaranth.back import verilog

        dut = DualButterflyPairResponder(width=8, depth=2, scale_width=4, counter_width=16, time_width=16)
        ports = [
            dut.reset, dut.enable, dut.in_valid, dut.in_ready,
            dut.a_re, dut.a_im, dut.b_re, dut.b_im, dut.scale_in0, dut.scale_in1,
            dut.out0_valid, dut.out0_ready, dut.out0_re, dut.out0_im, dut.out0_scale,
            dut.out0_pair_id, dut.out0_accept_cycle, dut.out0_handshake, dut.out0_occupancy,
            dut.out1_valid, dut.out1_ready, dut.out1_re, dut.out1_im, dut.out1_scale,
            dut.out1_pair_id, dut.out1_accept_cycle, dut.out1_handshake, dut.out1_occupancy,
            dut.accept_count, dut.completed_count0, dut.completed_count1, dut.pair_completed_count,
            dut.outstanding_pairs, dut.cycle_count, dut.last_accept_id,
            dut.last_completed_id0, dut.last_completed_id1,
            dut.last_completed_cycle0, dut.last_completed_cycle1,
            dut.diagnostic_event0, dut.diagnostic_event1,
        ]
        verilog_path = tmp_path / "pair_response.v"
        text = verilog.convert(dut, ports=ports, name="PairResponseChannel")
        verilog_path.write_text(text, encoding="utf-8")
        assert "module PairResponseChannel" in text
        assert "latch" not in text.lower()

        yosys = shutil.which("yosys")
        if yosys:
            import subprocess

            proc = subprocess.run(
                [
                    yosys,
                    "-q",
                    "-p",
                    "read_verilog " + verilog_path.as_posix()
                    + "; synth -top PairResponseChannel -noabc; check",
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert proc.returncode == 0, proc.stdout + proc.stderr
            assert "ERROR" not in proc.stderr.upper()
