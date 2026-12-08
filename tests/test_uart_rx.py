import importlib.util
import unittest
from pathlib import Path

from amaranth.sim import Period, Simulator


UART_PATH = (Path(__file__).parent / ".." / "examples" / "basic" / "uart.py").resolve()
SPEC = importlib.util.spec_from_file_location("uart_example", UART_PATH)
UART_MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UART_MODULE)
UART = UART_MODULE.UART


class UARTBench:
    def __init__(self, ctx, dut, auto_ack=True):
        self.ctx = ctx
        self.dut = dut
        self.auto_ack = auto_ack
        self.events = []
        self.start_errors = 0
        self._last_start_err = 0

    async def advance(self, cycles, ack=None):
        if ack is None:
            ack = self.auto_ack
        for _ in range(cycles):
            before = (
                self.ctx.get(self.dut.rx_rdy),
                self.ctx.get(self.dut.rx_ack),
                self.ctx.get(self.dut.rx_data),
                self.ctx.get(self.dut.rx_err),
                self.ctx.get(self.dut.rx_ovf),
            )
            await self.ctx.tick()
            if before[0] and before[1]:
                self.events.append(before[2:4] + before[4:5])

            start_err = self.ctx.get(self.dut.rx_start_err)
            if start_err and not self._last_start_err:
                self.start_errors += 1
            self._last_start_err = start_err

            if ack and self.ctx.get(self.dut.rx_rdy):
                self.ctx.set(self.dut.rx_ack, 1)
            else:
                self.ctx.set(self.dut.rx_ack, 0)

    async def drive(self, level, cycles, ack=None):
        self.ctx.set(self.dut.rx_i, level)
        await self.advance(cycles, ack=ack)

    async def send(self, value, stop=1, trailing_high=True, ack=None):
        await self.drive(0, self.dut.divisor, ack=ack)
        for bit in range(self.dut.data_bits):
            await self.drive((value >> bit) & 1, self.dut.divisor, ack=ack)
        await self.drive(stop, self.dut.divisor, ack=ack)
        if trailing_high:
            self.ctx.set(self.dut.rx_i, 1)


def simulate(test):
    def run_test(self):
        for divisor in (4, 5, 8):
            dut = UART(divisor)
            sim = Simulator(dut)
            sim.add_clock(Period(MHz=1))

            async def testbench(ctx):
                bench = UARTBench(ctx, dut)
                await test(self, bench)

            sim.add_testbench(testbench)
            sim.run()
    return run_test


class UARTRXTestCase(unittest.TestCase):
    @simulate
    async def test_false_start_then_adjacent_valid_bytes(self, bench):
        await bench.drive(1, 8)

        # A lone short low pulse must not become a frame that consumes the
        # valid byte which starts shortly afterwards.
        await bench.drive(0, 1)
        await bench.drive(1, 1)
        await bench.send(0x5A)
        await bench.send(0xC3)
        await bench.drive(1, 4)

        self.assertGreaterEqual(bench.start_errors, 1)
        self.assertEqual(bench.events, [(0x5A, 0, 0), (0xC3, 0, 0)])

    @simulate
    async def test_half_bit_noise_is_rejected(self, bench):
        await bench.drive(1, 8)

        for width, value in ((1, 0x5A), (bench.dut.divisor // 2, 0xC3)):
            await bench.drive(0, width)
            await bench.drive(1, 1)
            await bench.send(value)
            await bench.drive(1, 3)

        self.assertGreaterEqual(bench.start_errors, 2)
        self.assertEqual(bench.events, [(0x5A, 0, 0), (0xC3, 0, 0)])

    @simulate
    async def test_framing_error_then_immediate_valid_bytes(self, bench):
        await bench.drive(1, 8)

        # The bad stop bit stays low, so the following valid frame starts with
        # no extra idle time for the receiver to recover.
        await bench.send(0xA5, stop=0, trailing_high=False)
        await bench.send(0x3C, trailing_high=False)
        await bench.send(0x96)
        await bench.drive(1, 4)

        self.assertEqual(bench.events, [(0xA5, 1, 0), (0x3C, 0, 0), (0x96, 0, 0)])

    @simulate
    async def test_persistent_error_is_bounded_and_recovers(self, bench):
        await bench.drive(1, 8)

        for _ in range(6):
            await bench.send(0x00, stop=0, trailing_high=False)
        await bench.drive(1, 4)
        await bench.send(0x6D)
        await bench.drive(1, 4)

        # The break-like input may look like several zero frames.  Its exact
        # number is not the acceptance point; what matters is that the receiver
        # becomes ready again and the following normal frame is complete.
        self.assertTrue(all(err for _, err, _ in bench.events[:-1]))
        self.assertEqual(bench.events[-1], (0x6D, 0, 0))

    @simulate
    async def test_stalled_output_is_not_overwritten(self, bench):
        await bench.drive(1, 8)

        bench.auto_ack = False
        await bench.send(0x55)
        self.assertEqual(bench.ctx.get(bench.dut.rx_data), 0x55)
        self.assertEqual(bench.ctx.get(bench.dut.rx_err), 0)
        self.assertTrue(bench.ctx.get(bench.dut.rx_rdy))

        # Later bad and good frames are both dropped while the accepted byte
        # is still waiting for its reader.
        await bench.send(0xA5, stop=0, trailing_high=False)
        await bench.send(0x96)
        await bench.drive(1, 4)
        self.assertEqual(bench.ctx.get(bench.dut.rx_data), 0x55)
        self.assertEqual(bench.ctx.get(bench.dut.rx_err), 0)
        self.assertTrue(bench.ctx.get(bench.dut.rx_rdy))
        self.assertTrue(bench.ctx.get(bench.dut.rx_ovf))

        await bench.advance(2, ack=1)
        self.assertFalse(bench.ctx.get(bench.dut.rx_rdy))
        self.assertEqual(bench.events, [(0x55, 0, 1)])

        bench.auto_ack = True
        await bench.send(0xAA)
        await bench.drive(1, 4)
        self.assertEqual(bench.events, [(0x55, 0, 1), (0xAA, 0, 0)])

    @simulate
    async def test_error_result_clears_when_acknowledged(self, bench):
        await bench.drive(1, 8)

        bench.auto_ack = False
        await bench.send(0xA5, stop=0)
        self.assertTrue(bench.ctx.get(bench.dut.rx_rdy))
        self.assertTrue(bench.ctx.get(bench.dut.rx_err))

        await bench.advance(2, ack=1)
        self.assertFalse(bench.ctx.get(bench.dut.rx_rdy))
        self.assertFalse(bench.ctx.get(bench.dut.rx_err))
        self.assertEqual(bench.events, [(0xA5, 1, 0)])
