import unittest

from amaranth.sim import Simulator

from ..gateware.decoder import ImmediateDecoder, InstructionDecoder
from ..arch.opcode import *
from ..arch.opcode import Instr
from ..arch.stream import (
    DecodeStatus, DecodeResult, InstructionStreamDecoder, InstructionDecoderBank,
)


class InstructionStreamDecoderTestCase(unittest.TestCase):
    def test_empty_pending_and_zero_are_distinct(self):
        decoder = InstructionStreamDecoder()

        empty = decoder.read_empty()
        pending = decoder.push(int(EXTI(0)))
        zero = decoder.push(int(MOVI(R0, 0)))

        self.assertIs(empty.status, DecodeStatus.EMPTY)
        self.assertIs(pending.status, DecodeStatus.PENDING)
        self.assertIs(zero.status, DecodeStatus.VALID)
        self.assertTrue(zero.is_zero)
        self.assertFalse(pending.is_zero)
        self.assertNotEqual(empty, pending)
        self.assertNotEqual(pending, zero)

    def test_pending_retains_token_pc_and_value(self):
        decoder = InstructionStreamDecoder()

        pending = decoder.push(int(EXTI(0x123)), token="entry", pc=0x40)
        repeated = decoder.pending_result()

        self.assertEqual(pending.token, "entry")
        self.assertEqual(repeated.token, "entry")
        self.assertEqual(repeated.pc, 0x40)
        self.assertEqual(repeated.value, 0x123)
        self.assertEqual(repeated.words, (int(EXTI(0x123)),))

    def test_long_immediate_uses_adjacent_word(self):
        decoder = InstructionStreamDecoder()
        prefix = int(EXTI(0x123))
        consumer = int(ADDI(R1, R2, 3))

        self.assertTrue(decoder.push(prefix).pending)
        result = decoder.push(consumer)

        self.assertTrue(result.valid)
        self.assertEqual(result.length, 2)
        self.assertEqual(result.words, (prefix, consumer))
        self.assertEqual(result.instr, ADDI(R1, R2, 0x91b))

    def test_cancelled_or_incomplete_prefix_does_not_poison_next_read(self):
        decoder = InstructionStreamDecoder()

        decoder.push(int(EXTI(0x123)))
        invalid = decoder.push(0xffff)
        self.assertTrue(invalid.invalid)

        next_result = decoder.push(int(MOVI(R0, 3)))
        self.assertTrue(next_result.valid)
        self.assertEqual(next_result.length, 1)
        self.assertEqual(next_result.instr, MOVI(R0, 3))

        decoder.push(int(EXTI(0x123)))
        decoder.cancel()
        next_result = decoder.push(int(MOVI(R1, 3)))
        self.assertTrue(next_result.valid)
        self.assertEqual(next_result.length, 1)
        self.assertEqual(next_result.instr, MOVI(R1, 3))

        decoder.push(int(EXTI(0x123)))
        non_immediate = decoder.push(int(STW(R0)))
        next_result = decoder.push(int(MOVI(R2, 3)))
        self.assertTrue(non_immediate.valid)
        self.assertEqual(non_immediate.length, 1)
        self.assertTrue(next_result.valid)
        self.assertEqual(next_result.length, 1)
        self.assertEqual(next_result.instr, MOVI(R2, 3))

    def test_second_exti_cancels_first_prefix(self):
        decoder = InstructionStreamDecoder()

        first = decoder.push(int(EXTI(1)))
        second = decoder.push(int(EXTI(2)))
        result = decoder.push(int(MOVI(R0, 3)))

        self.assertNotEqual(first.token, second.token)
        self.assertEqual(result.token, second.token)
        self.assertEqual(result.value, 0x13)

    def test_equal_display_instructions_have_independent_tokens(self):
        decoder = InstructionStreamDecoder()
        first = decoder.push(int(MOVI(R0, 3)))
        second = decoder.push(int(MOVI(R0, 3)))

        self.assertEqual(str(first.instr), str(second.instr))
        self.assertNotEqual(first.token, second.token)
        self.assertEqual([first, second], list(decoder.results))

    def test_boundary_preserves_published_results_and_resumes_independently(self):
        decoder = InstructionStreamDecoder()
        before = decoder.push(int(MOVI(R0, 3)))
        pending = decoder.push(int(EXTI(1)), token="cancelled", pc=0x80)
        decoder.boundary()
        after = decoder.push(int(MOVI(R1, 4)), pc=0x90)

        self.assertEqual(before.token, 0)
        self.assertNotEqual(before.token, after.token)
        self.assertEqual(pending.token, "cancelled")
        self.assertEqual(decoder.pop(), before)
        self.assertEqual(decoder.pop(), after)

    def test_short_path_completes_on_accept_and_capacity_is_visible(self):
        decoder = InstructionStreamDecoder(capacity=1)

        pending = decoder.push(int(EXTI(1)))
        self.assertTrue(pending.pending)
        self.assertEqual(decoder.level, 1)
        self.assertTrue(decoder.full)
        completed = decoder.push(int(MOVI(R0, 3)))
        self.assertTrue(completed.valid)
        self.assertEqual(decoder.level, 1)

        decoder.pop()
        self.assertEqual(decoder.level, 0)

        first = decoder.push(int(MOVI(R0, 3)))
        self.assertTrue(first.valid)
        self.assertTrue(decoder.full)
        self.assertEqual(decoder.level, 1)
        self.assertEqual(decoder.available, 0)

        blocked = decoder.push(int(MOVI(R1, 4)))
        self.assertIs(blocked.status, DecodeStatus.FULL)
        decoder.pop()
        accepted = decoder.push(int(MOVI(R1, 4)))
        self.assertTrue(accepted.valid)

    def test_ports_progress_independently(self):
        bank = InstructionDecoderBank(ports=2)
        results = bank.push_parallel([
            (0, int(EXTI(0))),
            (1, int(MOVI(R1, 0))),
            (0, int(MOVI(R0, 3))),
        ])

        self.assertTrue(results[0].pending)
        self.assertTrue(results[1].valid)
        self.assertTrue(results[2].valid)
        self.assertEqual(str(bank.pop(1).instr), str(MOVI(R1, 0)))
        self.assertEqual(str(bank.pop(0).instr), str(MOVI(R0, 3)))
        self.assertTrue(bank[0].empty)
        self.assertTrue(bank[1].empty)

    def test_decode_result_exposes_pending_without_consuming_it(self):
        result = Instr.decode([int(EXTI(1))])
        self.assertTrue(result.pending)
        self.assertEqual(result, (EXTI(1), 1))

        result = Instr.decode_result([int(EXTI(1))])
        self.assertTrue(result.pending)
        self.assertIs(result.status, DecodeStatus.PENDING)

        result = Instr.decode_result([int(EXTI(1)), int(MOVI(R0, 3))])
        self.assertTrue(result.valid)
        self.assertEqual(result.length, 2)


class HardwarePrefixStateTestCase(unittest.TestCase):
    def test_immediate_prefix_value_is_held(self):
        dut = ImmediateDecoder()
        observed = {}

        async def process(ctx):
            ctx.set(dut.i_insn, int(EXTI(0x123)))
            ctx.set(dut.c_exti, 1)
            await ctx.tick()
            observed["captured"] = ctx.get(dut.r_ext13)

        simulator = Simulator(dut)
        simulator.add_clock(1e-6)
        simulator.add_testbench(process)
        simulator.run()

        self.assertEqual(observed["captured"], 0x123)

    def test_instruction_prefix_can_be_cancelled_before_next_read(self):
        dut = InstructionDecoder()
        observed = {}

        async def process(ctx):
            ctx.set(dut.i_pc, 0x20)
            ctx.set(dut.i_insn, int(EXTI(0x123)))
            ctx.set(dut.c_fetch, 1)
            ctx.set(dut.c_cancel, 0)
            await ctx.tick()
            observed["pending"] = ctx.get(dut.o_pending)

            ctx.set(dut.i_insn, int(MOVI(R0, 3)))
            ctx.set(dut.c_fetch, 0)
            ctx.set(dut.c_cancel, 1)
            await ctx.tick()
            observed["cancelled"] = ctx.get(dut.o_pending)

            ctx.set(dut.c_cancel, 0)
            await ctx.tick()
            observed["imm16"] = ctx.get(dut.o_imm16)

        simulator = Simulator(dut)
        simulator.add_clock(1e-6)
        simulator.add_testbench(process)
        simulator.run()

        self.assertEqual(observed["pending"], 1)
        self.assertEqual(observed["cancelled"], 0)
        self.assertEqual(observed["imm16"], 3)


if __name__ == "__main__":
    unittest.main()
