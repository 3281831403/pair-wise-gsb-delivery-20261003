# amaranth: UnusedElaboratable=no

import random
import unittest
from collections import deque

from amaranth.lib.fifo import FIFOInterface
from amaranth.lib.fifo_exchange import FullExchangeSyncFIFO
from amaranth.sim import Period, Simulator

import verify_fifo_exchange as verification

from .utils import FHDLTestCase


TEST_DIR = verification.ARTIFACT_DIR / "pytest"


def _icarus_available() -> bool:
    try:
        verification.find_tool("iverilog")
        verification.find_tool("vvp")
    except FileNotFoundError:
        return False
    return True


def _yosys_available() -> bool:
    try:
        verification.find_tool("yosys")
    except FileNotFoundError:
        return False
    return True


class FullExchangeSyncFIFOTestCase(FHDLTestCase):
    def test_uses_synchronous_fifo_interface(self):
        for depth in (1, 3, 5):
            fifo = FullExchangeSyncFIFO(width=8, depth=depth)
            self.assertIsInstance(fifo, FIFOInterface)
            self.assertEqual(fifo.width, 8)
            self.assertEqual(fifo.depth, depth)
            for attribute in (
                "w_data", "w_rdy", "w_en", "w_level",
                "r_data", "r_rdy", "r_en", "r_level",
                "level", "full", "empty", "w_accept", "r_accept",
            ):
                self.assertTrue(hasattr(fifo, attribute), attribute)

    def test_randomized_cycle_scoreboard(self):
        for depth in (1, 3, 5, 7):
            rng = random.Random(74890 + depth)
            fifo = FullExchangeSyncFIFO(width=8, depth=depth)
            simulator = Simulator(fifo)
            simulator.add_clock(Period(ns=10))
            errors: list[str] = []

            async def testbench(ctx):
                queue: deque[int] = deque()
                for _ in range(1200):
                    w_en = rng.randrange(2)
                    r_en = rng.randrange(2)
                    w_data = rng.randrange(256)
                    ctx.set(fifo.w_data, w_data)
                    ctx.set(fifo.w_en, w_en)
                    ctx.set(fifo.r_en, r_en)

                    level = len(queue)
                    full = int(level == depth)
                    do_read = int(bool(queue) and r_en)
                    w_rdy = int(level < depth or (full and do_read))
                    do_write = int(w_en and w_rdy)

                    actual = {
                        "level": ctx.get(fifo.level),
                        "full": ctx.get(fifo.full),
                        "w_rdy": ctx.get(fifo.w_rdy),
                        "r_rdy": ctx.get(fifo.r_rdy),
                        "w_accept": ctx.get(fifo.w_accept),
                        "r_accept": ctx.get(fifo.r_accept),
                        "r_data": ctx.get(fifo.r_data),
                    }
                    expected = {
                        "level": level,
                        "full": full,
                        "w_rdy": w_rdy,
                        "r_rdy": int(bool(queue)),
                        "w_accept": do_write,
                        "r_accept": do_read,
                    }
                    for signal_name, expected_value in expected.items():
                        if actual[signal_name] != expected_value:
                            errors.append(
                                f"D={depth} {signal_name}: expected "
                                f"{expected_value}, got {actual[signal_name]}"
                            )
                    if queue and actual["r_data"] != queue[0]:
                        errors.append(
                            f"D={depth} r_data: expected {queue[0]}, "
                            f"got {actual['r_data']}"
                        )

                    if do_read:
                        queue.popleft()
                    if do_write:
                        queue.append(w_data)
                    await ctx.tick()

                remaining = list(queue)
                drained: list[int] = []
                ctx.set(fifo.w_en, 0)
                ctx.set(fifo.r_en, 1)
                while ctx.get(fifo.level) != 0:
                    if ctx.get(fifo.r_data) != queue[0]:
                        errors.append(f"D={depth} drain data mismatch")
                    if not ctx.get(fifo.r_accept):
                        errors.append(f"D={depth} drain stalled")
                        break
                    drained.append(ctx.get(fifo.r_data))
                    queue.popleft()
                    await ctx.tick()
                await ctx.tick()
                if ctx.get(fifo.r_rdy) or ctx.get(fifo.r_accept):
                    errors.append(f"D={depth} outputs not idle after drain")
                if drained != remaining:
                    errors.append(f"D={depth} drain order {drained} != {remaining}")

            simulator.add_testbench(testbench)
            simulator.run()
            self.assertEqual(errors, [])

    def test_directed_amaranth_cycle_plan(self):
        TEST_DIR.mkdir(parents=True, exist_ok=True)
        for depth in (1, 3, 5):
            scenario = verification.build_scenario(depth)
            result = verification.run_amaranth(depth, scenario, TEST_DIR)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["actual_reads"], scenario.expected_reads)
            self.assertTrue(result["csv"].is_file())
            self.assertTrue(result["vcd"].is_file())

    @unittest.skipUnless(_icarus_available(), "Icarus Verilog is not available")
    def test_generated_verilog_icarus_cycle_plan(self):
        TEST_DIR.mkdir(parents=True, exist_ok=True)
        for depth in (1, 3, 5):
            scenario = verification.build_scenario(depth)
            dut_path, _ = verification.generate_verilog(depth, TEST_DIR)
            testbench_path = verification.write_verilog_testbench(
                depth, scenario, TEST_DIR)
            result = verification.run_icarus(
                depth, testbench_path, dut_path, TEST_DIR)
            self.assertEqual(result["errors"], [])
            self.assertTrue(result["vcd"].is_file())

    @unittest.skipUnless(_yosys_available(), "Yosys is not available")
    def test_synthesis_has_no_latch_or_extra_bank(self):
        TEST_DIR.mkdir(parents=True, exist_ok=True)
        for depth in (1, 3, 5):
            scenario = verification.build_scenario(depth)
            dut_path, _ = verification.generate_verilog(depth, TEST_DIR)
            result = verification.run_yosys(depth, dut_path, TEST_DIR)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["latch_cells"], 0)
            self.assertEqual(result["storage_declarations"], 1)
            self.assertEqual(len(result["storage_mappings"]), 1)
