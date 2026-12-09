import unittest

import pyrtl
import pyrtl.rtllib.float as rtlfloat


def _bits(value):
    return pyrtl.concat(value.sign, value.exponent, value.mantissa)


class TestFusedMultiplyAdd(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()
        self.a = rtlfloat.Float16(name="a", concatenated_type=pyrtl.Input)
        self.b = rtlfloat.Float16(name="b", concatenated_type=pyrtl.Input)
        self.c = rtlfloat.Float16(name="c", concatenated_type=pyrtl.Input)
        self.result = rtlfloat.add(rtlfloat.mult(self.a, self.b), self.c)
        result_bits = pyrtl.Output(16, "result")
        result_bits <<= _bits(self.result)
        self.sim = pyrtl.Simulation()

    def check(self, a, b, c, expected):
        self.sim.step({"a": a, "b": b, "c": c})
        self.assertEqual(self.sim.inspect("result"), expected)

    def test_fused_cancellation_preserves_sign_and_magnitude(self):
        self.check(0x3C01, 0x3C01, 0xBC02, 0x0010)
        self.check(0xBC01, 0x3C01, 0x3C02, 0x8010)

    def test_exact_cancellation_and_ordinary_fma(self):
        self.check(0x3C00, 0x3C00, 0xBC00, 0x0000)
        self.check(0x3C00, 0x4000, 0x3800, 0x4100)

    def test_explicit_mult_addend_uses_fused_path(self):
        result = rtlfloat.mult(self.a, self.b, addend=self.c)
        result_bits = pyrtl.Output(16, "explicit_result")
        result_bits <<= _bits(result)
        sim = pyrtl.Simulation()
        sim.step({"a": 0x3C01, "b": 0x3C01, "c": 0xBC02})
        self.assertEqual(sim.inspect("explicit_result"), 0x0010)


class TestFMAStatus(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()
        self.a = rtlfloat.Float16(name="a", concatenated_type=pyrtl.Input)
        self.b = rtlfloat.Float16(name="b", concatenated_type=pyrtl.Input)
        self.c = rtlfloat.Float16(name="c", concatenated_type=pyrtl.Input)
        self.rne = pyrtl.Input(1, "rne")
        result = rtlfloat.fma(
            self.a, self.b, self.c, rounding_mode=self.rne
        )
        result_bits = pyrtl.Output(16, "result")
        result_bits <<= _bits(result)
        self.status_names = (
            "invalid",
            "overflow",
            "underflow",
            "inexact",
            "subnormal",
            "zero",
            "exact_zero",
            "cancellation",
            "infinite_cancellation",
            "rounded_to_zero",
            "subnormal_to_normal",
            "is_nan",
            "sign",
        )
        for name in self.status_names:
            output = pyrtl.Output(1, name)
            output <<= getattr(result.status, name)
        self.sim = pyrtl.Simulation()

    def check(self, a, b, c, rne=1):
        self.sim.step({"a": a, "b": b, "c": c, "rne": rne})
        return self.sim.inspect("result"), {
            name: self.sim.inspect(name) for name in self.status_names
        }

    def test_exact_zero_and_small_nonzero_are_distinct(self):
        _, cancel_status = self.check(0x3C00, 0x3C00, 0xBC00)
        self.assertEqual(cancel_status["cancellation"], 1)
        self.assertEqual(cancel_status["exact_zero"], 1)
        self.assertEqual(cancel_status["underflow"], 0)

        _, residual_status = self.check(0x3C01, 0x3C01, 0xBC02)
        self.assertEqual(residual_status["cancellation"], 0)
        self.assertEqual(residual_status["subnormal"], 1)
        self.assertEqual(residual_status["inexact"], 0)

    def test_rounded_to_zero_and_subnormal_to_normal(self):
        rounded, rounded_status = self.check(0x0001, 0x3800, 0x0000)
        self.assertEqual(rounded, 0x0000)
        self.assertEqual(rounded_status["rounded_to_zero"], 1)
        self.assertEqual(rounded_status["underflow"], 1)

        rounded, rounded_status = self.check(0x0001, 0x3800, 0x03FF)
        self.assertEqual(rounded, 0x0400)
        self.assertEqual(rounded_status["subnormal_to_normal"], 1)

    def test_infinite_cancellation_is_not_finite_cancellation(self):
        result, status = self.check(0x7C00, 0x3C00, 0xFC00)
        self.assertEqual(result, 0x7E00)
        self.assertEqual(status["invalid"], 1)
        self.assertEqual(status["infinite_cancellation"], 1)
        self.assertEqual(status["cancellation"], 0)


class TestMixedFormatFMA(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()
        self.a = rtlfloat.Float16(name="a", concatenated_type=pyrtl.Input)
        self.b = rtlfloat.BFloat16(name="b", concatenated_type=pyrtl.Input)
        self.c = rtlfloat.Float16(name="c", concatenated_type=pyrtl.Input)
        result = rtlfloat.fma(
            self.a, self.b, self.c, result_type=rtlfloat.Float16
        )
        result_bits = pyrtl.Output(16, "result")
        result_bits <<= _bits(result)
        self.sim = pyrtl.Simulation()

    def test_mixed_sources_select_half_result(self):
        self.sim.step({"a": 0x3C00, "b": 0x3F80, "c": 0x3800})
        self.assertEqual(self.sim.inspect("result"), 0x3E00)

    def test_conversion_selects_target_format(self):
        pyrtl.reset_working_block()
        source = rtlfloat.Float16(
            name="source", concatenated_type=pyrtl.Input
        )
        converted = rtlfloat.convert(source, rtlfloat.BFloat16)
        converted_bits = pyrtl.Output(16, "converted")
        converted_bits <<= _bits(converted)
        sim = pyrtl.Simulation()
        sim.step({"source": 0x3C00})
        self.assertEqual(sim.inspect("converted"), 0x3F80)

    def test_bfloat16_subnormal_rounds_into_minimum_normal(self):
        pyrtl.reset_working_block()
        a = rtlfloat.BFloat16(name="a", concatenated_type=pyrtl.Input)
        b = rtlfloat.BFloat16(name="b", concatenated_type=pyrtl.Input)
        c = rtlfloat.BFloat16(name="c", concatenated_type=pyrtl.Input)
        result = rtlfloat.fma(a, b, c)
        result_bits = pyrtl.Output(16, "result")
        result_bits <<= _bits(result)
        normalized = pyrtl.Output(1, "normalized")
        normalized <<= result.status.subnormal_to_normal
        sim = pyrtl.Simulation()
        sim.step({"a": 0x0001, "b": 0x3F00, "c": 0x007F})
        self.assertEqual(sim.inspect("result"), 0x0080)
        self.assertEqual(sim.inspect("normalized"), 1)


if __name__ == "__main__":
    unittest.main()
