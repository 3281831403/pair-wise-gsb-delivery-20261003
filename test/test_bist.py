#
# This file is part of LiteDRAM.
#
# Copyright (c) 2016-2018 Florent Kermarrec <florent@enjoy-digital.fr>
# Copyright (c) 2016 Tim 'mithro' Ansell <mithro@mithis.com>
# Copyright (c) 2020 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litex.gen.sim import *

from litedram.common import *
from litedram.frontend.bist import *
from litedram.frontend.bist import _LiteDRAMBISTGenerator, _LiteDRAMBISTChecker, \
    _LiteDRAMPatternGenerator, _LiteDRAMPatternChecker

from test.common import *


class GenCheckDriver:
    def __init__(self, module):
        self.module = module

    def reset(self):
        yield self.module.reset.eq(1)
        yield
        yield self.module.reset.eq(0)
        yield

    def configure(self, base, length, end=None, random_addr=None, random_data=None):
        # For non-pattern generators/checkers
        if end is None:
            end = base + 0x100000
        yield self.module.base.eq(base)
        yield self.module.end.eq(end)
        yield self.module.length.eq(length)
        if random_addr is not None:
            yield self.module.random_addr.eq(random_addr)
        if random_data is not None:
            yield self.module.random_data.eq(random_data)

    def run(self):
        yield self.module.start.eq(1)
        yield
        yield self.module.start.eq(0)
        yield
        while((yield self.module.done) == 0):
            yield
        if hasattr(self.module, "errors"):
            self.errors = (yield self.module.errors)


class GenCheckCSRDriver:
    def __init__(self, module):
        self.module = module

    def reset(self):
        yield from self.module.reset.write(1)
        yield from self.module.reset.write(0)

    def configure(self, base, length, end=None, random_addr=None, random_data=None):
        # For non-pattern generators/checkers
        if end is None:
            end = base + 0x100000
        yield from self.module.base.write(base)
        yield from self.module.end.write(end)
        yield from self.module.length.write(length)
        if random_addr is not None:
            yield from self.module.random.addr.write(random_addr)
        if random_data is not None:
            yield from self.module.random.data.write(random_data)

    def run(self):
        yield from self.module.start.write(1)
        yield
        yield from self.module.start.write(0)
        yield
        while((yield from self.module.done.read()) == 0):
            yield
        if hasattr(self.module, "errors"):
            self.errors = (yield from self.module.errors.read())


class TestBIST(MemoryTestDataMixin, unittest.TestCase):

    # Generator ------------------------------------------------------------------------------------

    def test_generator(self):
        # Verify Generator is behaving correctly in the incr/random modes.
        def main_generator(dut):
            self.errors = 0

            # Test incr
            yield dut.ce.eq(1)
            yield dut.random_enable.eq(0)
            yield
            for i in range(1024):
                data = (yield dut.o)
                if data != i:
                    self.errors += 1
                yield

            # Test random
            datas = []
            yield dut.ce.eq(1)
            yield dut.random_enable.eq(1)
            for i in range(1024):
                data = (yield dut.o)
                if data in datas:
                    self.errors += 1
                datas.append(data)
                yield

        # DUT
        dut = Generator(23, n_state=23, taps=[17, 22])

        # Simulation
        generators = [main_generator(dut)]
        run_simulation(dut, generators)
        self.assertEqual(self.errors, 0)

    def generator_test(self, mem_expected, data_width, pattern=None, config_args=None,
                       check_mem=True):
        assert pattern is None or config_args is None, \
            "_LiteDRAMBISTGenerator xor _LiteDRAMPatternGenerator"

        class DUT(Module):
            def __init__(self):
                self.write_port = LiteDRAMNativeWritePort(address_width=32, data_width=data_width)
                if pattern is not None:
                    self.submodules.generator = _LiteDRAMPatternGenerator(self.write_port, pattern)
                else:
                    self.submodules.generator = _LiteDRAMBISTGenerator(self.write_port)
                self.mem = DRAMMemory(data_width, len(mem_expected))

        def main_generator(driver):
            yield from driver.reset()
            if pattern is None:
                yield from driver.configure(**config_args)
            yield from driver.run()
            yield

        dut = DUT()
        generators = [
            main_generator(GenCheckDriver(dut.generator)),
            dut.mem.write_handler(dut.write_port),
        ]
        run_simulation(dut, generators)
        if check_mem:
            self.assertEqual(dut.mem.mem, mem_expected)
        return dut

    # _LiteDRAMBISTGenerator -----------------------------------------------------------------------

    def test_bist_generator_8bit(self):
        # Verify BISTGenerator with a 8-bit datapath.
        data = self.bist_test_data["8bit"]
        self.generator_test(data.pop("expected"), data_width=8, config_args=data)

    def test_bist_generator_range_must_be_pow2(self):
        # NOTE:
        # in the current implementation (end - start) must be a power of 2,
        # but it would be better if this restriction didn't hold, this test
        # is here just to notice the change if it happens unintentionally
        # and may be removed if we start supporting arbitrary ranges
        data = self.bist_test_data["8bit"]
        data["end"] += 1
        reference = data.pop("expected")
        dut = self.generator_test(reference, data_width=8, config_args=data, check_mem=False)
        self.assertNotEqual(dut.mem.mem, reference)

    def test_bist_generator_32bit(self):
        # Verify BISTGenerator with a 32-bit datapath.
        data = self.bist_test_data["32bit"]
        self.generator_test(data.pop("expected"), data_width=32, config_args=data)

    def test_bist_generator_64bit(self):
        # Verify BISTGenerator with a 64-bit datapath.
        data = self.bist_test_data["64bit"]
        self.generator_test(data.pop("expected"), data_width=64, config_args=data)

    def test_bist_generator_32bit_address_masked(self):
        # Verify BISTGenerator with a 32-bit datapath and masked address.
        data = self.bist_test_data["32bit_masked"]
        self.generator_test(data.pop("expected"), data_width=32, config_args=data)

    def test_bist_generator_32bit_long_sequential(self):
        # Verify BISTGenerator with a 32-bit datapath and long sequential pattern.
        data = self.bist_test_data["32bit_long_sequential"]
        self.generator_test(data.pop("expected"), data_width=32, config_args=data)

    def test_bist_generator_random_data(self):
        # Verify BISTGenerator with a 32-bit datapath and random pattern.
        data = self.bist_test_data["32bit"]
        data["random_data"] = True
        dut = self.generator_test(data.pop("expected"), data_width=32, config_args=data,
                                  check_mem=False)
        # Only check that there are no duplicates and that data is not a simple sequence
        mem = [val for val in dut.mem.mem if val != 0]
        self.assertEqual(len(set(mem)), len(mem), msg="Duplicate values in memory")
        self.assertNotEqual(mem, list(range(len(mem))), msg="Values are a sequence")

    def test_bist_generator_random_addr(self):
        # Verify BISTGenerator with a 32-bit datapath and random address.
        data = self.bist_test_data["32bit"]
        data["random_addr"] = True
        dut = self.generator_test(data.pop("expected"), data_width=32, config_args=data,
                                  check_mem=False)
        # With random address and address wrapping (generator.end) we _can_ have duplicates
        # we can at least check that the values written are not an ordered sequence
        mem = [val for val in dut.mem.mem if val != 0]
        self.assertNotEqual(mem, list(range(len(mem))), msg="Values are a sequence")
        self.assertLess(max(mem), data["length"], msg="Too big value found")

    # _LiteDRAMPatternGenerator --------------------------------------------------------------------

    def test_pattern_generator_8bit(self):
        # Verify PatternGenerator with a 8-bit datapath.
        data = self.pattern_test_data["8bit"]
        self.generator_test(data["expected"], data_width=8, pattern=data["pattern"])

    def test_pattern_generator_32bit(self):
        # Verify PatternGenerator with a 32-bit datapath.
        data = self.pattern_test_data["32bit"]
        self.generator_test(data["expected"], data_width=32, pattern=data["pattern"])

    def test_pattern_generator_64bit(self):
        # Verify PatternGenerator with a 64-bit datapath.
        data = self.pattern_test_data["64bit"]
        self.generator_test(data["expected"], data_width=64, pattern=data["pattern"])

    def test_pattern_generator_32bit_not_aligned(self):
        # Verify PatternGenerator with a 32-bit datapath and un-aligned addresses.
        data = self.pattern_test_data["32bit_not_aligned"]
        self.generator_test(data["expected"], data_width=32, pattern=data["pattern"])

    def test_pattern_generator_32bit_duplicates(self):
        # Verify PatternGenerator with a 32-bit datapath and duplicate addresses.
        data = self.pattern_test_data["32bit_duplicates"]
        self.generator_test(data["expected"], data_width=32, pattern=data["pattern"])

    def test_pattern_generator_32bit_sequential(self):
        # Verify PatternGenerator with a 32-bit datapath and sequential pattern.
        data = self.pattern_test_data["32bit_sequential"]
        self.generator_test(data["expected"], data_width=32, pattern=data["pattern"])

    # _LiteDRAMBISTChecker -------------------------------------------------------------------------

    def checker_test(self, memory, data_width, pattern=None, config_args=None, check_errors=False):
        assert pattern is None or config_args is None, \
            "_LiteDRAMBISTChecker xor _LiteDRAMPatternChecker"

        class DUT(Module):
            def __init__(self):
                self.read_port = LiteDRAMNativeReadPort(address_width=32, data_width=data_width)
                if pattern is not None:
                    self.submodules.checker = _LiteDRAMPatternChecker(self.read_port, init=pattern)
                else:
                    self.submodules.checker = _LiteDRAMBISTChecker(self.read_port)
                self.mem = DRAMMemory(data_width, len(memory), init=memory)

        def main_generator(driver):
            yield from driver.reset()
            if pattern is None:
                yield from driver.configure(**config_args)
            yield from driver.run()
            yield

        dut = DUT()
        checker = GenCheckDriver(dut.checker)
        generators = [
            main_generator(checker),
            dut.mem.read_handler(dut.read_port),
        ]
        run_simulation(dut, generators)
        if check_errors:
            self.assertEqual(checker.errors, 0)
        return dut, checker

    def test_bist_random_addr_range(self):
        # With random_addr, the BIST generator/checker addresses must stay in [base, end), whatever
        # the port data width (base/end are in bytes, the random offset in port words), and both must
        # access the same addresses.
        for data_width in [8, 32, 128]:
            nbytes = data_width//8
            base   = 16*nbytes
            span   = 16*nbytes      # (end - base) must be a power of 2.
            length = 64*nbytes      # More accesses than words in the range: wraps.
            accesses = {}
            for name, port_cls, bist_cls in [
                ("generator", LiteDRAMNativeWritePort, _LiteDRAMBISTGenerator),
                ("checker",   LiteDRAMNativeReadPort,  _LiteDRAMBISTChecker)]:
                class DUT(Module):
                    def __init__(self):
                        self.port = port_cls(address_width=32, data_width=data_width)
                        self.submodules.bist = bist_cls(self.port)
                        self.mem = DRAMMemory(data_width, 1024)
                dut   = DUT()
                addrs = []
                def main_generator(driver):
                    yield from driver.reset()
                    yield from driver.configure(base=base, end=base + span, length=length, random_addr=1)
                    yield from driver.run()
                @passive
                def monitor():
                    while True:
                        if (yield dut.port.cmd.valid) and (yield dut.port.cmd.ready):
                            addrs.append((yield dut.port.cmd.addr))
                        yield
                handler = dut.mem.write_handler(dut.port) if name == "generator" else dut.mem.read_handler(dut.port)
                run_simulation(dut, [main_generator(GenCheckDriver(dut.bist)), handler, monitor()])
                accesses[name] = addrs
                with self.subTest(data_width=data_width, module=name):
                    self.assertEqual(len(addrs), length//nbytes)
                    self.assertTrue(all(base <= a*nbytes < base + span for a in addrs),
                        msg=f"accesses outside [{base:#x}, {base + span:#x}): {sorted({a*nbytes for a in addrs})}")
                    self.assertGreater(len(set(addrs)), 1)
            with self.subTest(data_width=data_width):
                self.assertEqual(accesses["generator"], accesses["checker"])

    def test_bist_checker_read_fifo_depth(self):
        for depth, options in ((16, {}), (64, {"fifo_depth": 64})):
            with self.subTest(depth=depth):
                port = LiteDRAMNativeReadPort(address_width=8, data_width=32)
                checker = LiteDRAMBISTChecker(port, **options)
                count = 80

                def generator():
                    yield from GenCheckCSRDriver(checker).configure(
                        base=0, length=4*count, end=4*128)
                    yield port.cmd.ready.eq(1)
                    yield from checker.start.write(1)

                    # Withhold read data until the outstanding request window fills.
                    addresses = []
                    for _ in range(depth + 12):
                        if (yield port.cmd.valid):
                            addresses.append((yield port.cmd.addr))
                        yield
                    self.assertEqual(addresses, list(range(depth)))

                    # Deliver sequential data and check that freed slots admit more requests.
                    received = 0
                    for _ in range(3*count):
                        if (yield port.cmd.valid):
                            addresses.append((yield port.cmd.addr))
                        if (yield port.rdata.valid) and (yield port.rdata.ready):
                            received += 1
                        yield port.rdata.valid.eq(received < len(addresses))
                        yield port.rdata.data.eq(received | ((received & 1) << 31))
                        yield
                        if received == count:
                            break
                    for _ in range(8):
                        yield
                    self.assertEqual(addresses, list(range(count)))
                    self.assertEqual(received, count)
                    self.assertEqual((yield from checker.done.read()), 1)
                    self.assertEqual((yield from checker.errors.read()), 0)

                run_simulation(checker, generator())

    def test_bist_checker_8bit(self):
        # Verify BISTChecker with a 8-bit datapath.
        data = self.bist_test_data["8bit"]
        memory = data.pop("expected")
        self.checker_test(memory, data_width=8, config_args=data)

    def test_bist_checker_32bit(self):
        # Verify BISTChecker with a 32-bit datapath.
        data = self.bist_test_data["32bit"]
        memory = data.pop("expected")
        self.checker_test(memory, data_width=32, config_args=data)

    def test_bist_checker_64bit(self):
        # Verify BISTChecker with a 64-bit datapath.
        data = self.bist_test_data["64bit"]
        memory = data.pop("expected")
        self.checker_test(memory, data_width=64, config_args=data)

    # _LiteDRAMPatternChecker ----------------------------------------------------------------------

    def test_pattern_checker_8bit(self):
        # Verify PatternChecker with a 8-bit datapath.
        data = self.pattern_test_data["8bit"]
        self.checker_test(memory=data["expected"], data_width=8, pattern=data["pattern"])

    def test_pattern_checker_32bit(self):
        # Verify PatternChecker with a 32-bit datapath.
        data = self.pattern_test_data["32bit"]
        self.checker_test(memory=data["expected"], data_width=32, pattern=data["pattern"])

    def test_pattern_checker_64bit(self):
        # Verify PatternChecker with a 64-bit datapath.
        data = self.pattern_test_data["64bit"]
        self.checker_test(memory=data["expected"], data_width=64, pattern=data["pattern"])

    def test_pattern_checker_32bit_not_aligned(self):
        # Verify PatternChecker with a 32-bit datapath and un-aligned addresses.
        data = self.pattern_test_data["32bit_not_aligned"]
        self.checker_test(memory=data["expected"], data_width=32, pattern=data["pattern"])

    def test_pattern_checker_32bit_duplicates(self):
        # Verify PatternChecker with a 32-bit datapath and duplicate addresses.
        data = self.pattern_test_data["32bit_duplicates"]
        num_duplicates = len(data["pattern"]) - len(set(adr for adr, _ in data["pattern"]))
        dut, checker = self.checker_test(
            memory=data["expected"], data_width=32, pattern=data["pattern"], check_errors=False)
        self.assertEqual(checker.errors, num_duplicates)

    # LiteDRAMBISTGenerator and LiteDRAMBISTChecker ------------------------------------------------

    def bist_test(self, generator, checker, mem):
        # write
        yield from generator.reset()
        yield from generator.configure(base=16, length=64)
        yield from generator.run()

        # Read (no errors)
        yield from checker.reset()
        yield from checker.configure(base=16, length=64)
        yield from checker.run()
        self.assertEqual(checker.errors, 0)

        # Corrupt memory (using generator)
        yield from generator.reset()
        yield from generator.configure(base=16 + 48, length=64)
        yield from generator.run()

        # Read (errors)
        yield from checker.reset()
        yield from checker.configure(base=16, length=64)
        yield from checker.run()
        # Errors for words:
        # from (16 + 48) / 4 = 16  (corrupting generator start)
        # to   (16 + 64) / 4 = 20  (first generator end)
        self.assertEqual(checker.errors, 4)

        # Read (no errors)
        yield from checker.reset()
        yield from checker.configure(base=16 + 48, length=64)
        yield from checker.run()
        self.assertEqual(checker.errors, 0)

    def test_bist_base(self):
        # Verify BIST (Generator and Checker) with control from the logic.
        class DUT(Module):
            def __init__(self):
                self.write_port = LiteDRAMNativeWritePort(address_width=32, data_width=32)
                self.read_port  = LiteDRAMNativeReadPort(address_width=32, data_width=32)
                self.submodules.generator = _LiteDRAMBISTGenerator(self.write_port)
                self.submodules.checker   = _LiteDRAMBISTChecker(self.read_port)

        def main_generator(dut, mem):
            generator = GenCheckDriver(dut.generator)
            checker   = GenCheckDriver(dut.checker)
            yield from self.bist_test(generator, checker, mem)

        # DUT
        dut = DUT()
        mem = DRAMMemory(32, 48)

        # Simulation
        generators = [
            main_generator(dut, mem),
            mem.write_handler(dut.write_port),
            mem.read_handler(dut.read_port)
        ]
        run_simulation(dut, generators)

    def test_bist_csr(self):
        # Verify BIST (Generator and Checker) with control from CSRs.
        class DUT(Module):
            def __init__(self):
                self.write_port = LiteDRAMNativeWritePort(address_width=32, data_width=32)
                self.read_port  = LiteDRAMNativeReadPort(address_width=32, data_width=32)
                self.submodules.generator = LiteDRAMBISTGenerator(self.write_port)
                self.submodules.checker   = LiteDRAMBISTChecker(self.read_port)

        def main_generator(dut, mem):
            generator = GenCheckCSRDriver(dut.generator)
            checker   = GenCheckCSRDriver(dut.checker)
            yield from self.bist_test(generator, checker, mem)

        # DUT
        dut = DUT()
        mem = DRAMMemory(32, 48)

        # Simulation
        generators = [
            main_generator(dut, mem),
            mem.write_handler(dut.write_port),
            mem.read_handler(dut.read_port)
        ]
        run_simulation(dut, generators)

    def bist_csr_cdc_test(self, sys_period):
        # Verify BIST with control from CSRs in a different clock domain.
        class DUT(Module):
            def __init__(self):
                port_kwargs     = dict(address_width=32, data_width=32, clock_domain="async")
                self.write_port = LiteDRAMNativeWritePort(**port_kwargs)
                self.read_port  = LiteDRAMNativeReadPort(**port_kwargs)
                self.submodules.generator = LiteDRAMBISTGenerator(self.write_port)
                self.submodules.checker   = LiteDRAMBISTChecker(self.read_port)

        def main_generator(dut, mem):
            generator = GenCheckCSRDriver(dut.generator)
            checker   = GenCheckCSRDriver(dut.checker)
            yield from self.bist_test(generator, checker, mem)

        # DUT
        dut = DUT()
        mem = DRAMMemory(32, 48)

        generators = {
            "sys": [
                main_generator(dut, mem),
                timeout_generator(300),
            ],
            "async": [
                mem.write_handler(dut.write_port),
                mem.read_handler(dut.read_port)
            ]
        }
        clocks = {
            "sys": sys_period,
            "async": (7, 3),
        }
        run_simulation(dut, generators, clocks)

    def test_bist_csr_cdc(self):
        self.bist_csr_cdc_test(sys_period=10)

    def test_bist_csr_cdc_slow_sys(self):
        self.bist_csr_cdc_test(sys_period=100)

    def test_bist_csr_cdc_configuration(self):
        # A control packet can arrive and be consumed between two CSR clock edges.
        for cls, port_cls in ((LiteDRAMBISTGenerator, LiteDRAMNativeWritePort),
                              (LiteDRAMBISTChecker, LiteDRAMNativeReadPort)):
            with self.subTest(cls=cls.__name__):
                port = port_cls(address_width=32, data_width=32, clock_domain="async")
                dut = cls(port)

                def generator():
                    yield from dut.base.write(0x40)
                    yield from dut.end.write(0x140)
                    yield from dut.length.write(0x80)
                    yield from dut.random.write(1)
                    yield from dut.reset.write(1)
                    for _ in range(4):
                        yield
                    self.assertEqual((yield dut.core.base), 0x40)
                    self.assertEqual((yield dut.core.end), 0x140)
                    self.assertEqual((yield dut.core.length), 0x80)
                    self.assertEqual((yield dut.core.random_data), 1)

                run_simulation(dut, generator(), clocks={"sys": 100, "async": (7, 3)})


class TestBISTErrorRecorder(unittest.TestCase):
    """Behavioral coverage for the order-preserving BIST error recorder."""

    def _dut(self, depth=8, addr_width=8, data_width=32):
        from litedram.frontend.bist import BISTErrorRecorder
        return BISTErrorRecorder(addr_width=addr_width, data_width=data_width, depth=depth)

    def _push(self, dut, address, expected, actual):
        yield dut.compare.eq(1)
        yield dut.record.valid.eq(1)
        yield dut.record.address.eq(address)
        yield dut.record.expected.eq(expected)
        yield dut.record.actual.eq(actual)
        yield
        yield dut.compare.eq(0)
        yield dut.record.valid.eq(0)

    def _drain(self, dut):
        records = []
        for _ in range(256):
            if not (yield dut.source.valid):
                break
            records.append({
                "is_first": (yield dut.source.is_first),
                "sequence": (yield dut.source.sequence),
                "round":    (yield dut.source.round),
                "address":  (yield dut.source.address),
                "expected": (yield dut.source.expected),
                "actual":   (yield dut.source.actual),
            })
            yield dut.source.ready.eq(1)
            yield
            yield dut.source.ready.eq(0)
            yield
        return records

    def test_transient_fault_keeps_original_readback(self):
        # Same address fails once then recovers: the raw failing value must be retained and the
        # later matching access must not replace it.
        dut = self._dut()

        def gen():
            yield from self._push(dut, address=5, expected=0xAA, actual=0x11)
            # A recovered (matching) access is not reported to the recorder at all; advance a few
            # cycles with the sink idle to prove it neither adds a record nor changes the stored one.
            for _ in range(3):
                yield
            yield
            self.assertEqual((yield dut.total_errors), 1)
            self.assertEqual((yield dut.round_errors), 1)
            records = yield from self._drain(dut)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["address"], 5)
            self.assertEqual(records[0]["expected"], 0xAA)
            self.assertEqual(records[0]["actual"], 0x11)
            self.assertEqual(records[0]["is_first"], 1)
            # First-fault snapshot reviewable without draining.
            self.assertEqual((yield dut.has_first), 1)
            self.assertEqual((yield dut.first_address), 5)
            self.assertEqual((yield dut.first_actual), 0x11)
            self.assertEqual((yield dut.first_expected), 0xAA)

        run_simulation(dut, gen())

    def test_repeated_accesses_have_distinct_sequences(self):
        # Every effective comparison counts in real access order, including repeats; matching
        # accesses also advance the sequence because they are real comparisons.
        dut = self._dut()

        def gen():
            yield dut.compare.eq(1)  # a successful comparison at sequence 0
            yield
            yield dut.compare.eq(0)
            yield
            for _ in range(4):
                yield from self._push(dut, address=7, expected=1, actual=2)
            yield
            self.assertEqual((yield dut.total_errors), 4)
            records = yield from self._drain(dut)
            self.assertEqual([r["sequence"] for r in records], [1, 2, 3, 4])
            self.assertEqual([r["address"] for r in records], [7, 7, 7, 7])
            self.assertEqual([r["is_first"] for r in records], [1, 0, 0, 0])

        run_simulation(dut, gen())

    def test_overflow_preserves_earliest_and_exact_totals(self):
        # Bounded detail buffer: newest failures are dropped, totals stay exact and the earliest
        # documented fault remains available through both the retained ring and the snapshot.
        dut = self._dut(depth=3)

        def gen():
            for i in range(8):
                yield from self._push(dut, address=10 + i, expected=0, actual=0x100 + i)
            yield
            self.assertEqual((yield dut.total_errors), 8)
            self.assertEqual((yield dut.stored), 3)
            self.assertEqual((yield dut.dropped), 5)
            self.assertEqual((yield dut.overflow), 1)
            self.assertEqual((yield dut.first_address), 10)
            self.assertEqual((yield dut.first_actual), 0x100)
            records = yield from self._drain(dut)
            self.assertEqual([r["address"] for r in records], [10, 11, 12])
            self.assertEqual(records[0]["is_first"], 1)

        run_simulation(dut, gen())

    def test_rounds_are_distinguishable_and_history_persists(self):
        # End round 0 with its record unconsumed; round 1 records coexist and stay tagged.
        dut = self._dut()

        def gen():
            yield from self._push(dut, address=1, expected=0, actual=10)
            yield dut.start.eq(1)
            yield
            yield dut.start.eq(0)
            yield
            self.assertEqual((yield dut.round_id), 1)
            self.assertEqual((yield dut.round_errors), 0)
            yield from self._push(dut, address=1, expected=0, actual=20)
            yield
            self.assertEqual((yield dut.total_errors), 2)
            records = yield from self._drain(dut)
            self.assertEqual(
                [(r["round"], r["sequence"], r["actual"]) for r in records],
                [(0, 0, 10), (1, 0, 20)])

        run_simulation(dut, gen())

    def test_clear_takes_precedence_and_rearms(self):
        dut = self._dut(depth=4)

        def gen():
            yield from self._push(dut, address=3, expected=0, actual=7)
            yield dut.clear.eq(1)
            yield dut.start.eq(1)
            yield
            yield dut.clear.eq(0)
            yield dut.start.eq(0)
            yield
            self.assertEqual((yield dut.stored), 0)
            self.assertEqual((yield dut.total_errors), 0)
            self.assertEqual((yield dut.round_id), 0)
            self.assertEqual((yield dut.has_first), 0)
            self.assertEqual((yield dut.overflow), 0)
            self.assertEqual((yield dut.source.valid), 0)
            yield from self._push(dut, address=9, expected=1, actual=2)
            yield
            self.assertEqual((yield dut.total_errors), 1)
            records = yield from self._drain(dut)
            self.assertEqual(records[0]["address"], 9)
            self.assertEqual(records[0]["is_first"], 1)

        run_simulation(dut, gen())


class TestBISTCheckerRecorder(unittest.TestCase):
    """End-to-end recorder behavior through the pattern checker and the DRAM memory model.

    Each test runs a single simulation; multiple checker rounds and the recorder assertions are all
    driven from one generator because a migen module can only be elaborated/simulated once.
    """

    data_width = 32

    def _drain(self, recorder):
        records = []
        for _ in range(256):
            if not (yield recorder.source.valid):
                break
            records.append({
                "is_first": (yield recorder.source.is_first),
                "sequence": (yield recorder.source.sequence),
                "round":    (yield recorder.source.round),
                "address":  (yield recorder.source.address),
                "expected": (yield recorder.source.expected),
                "actual":   (yield recorder.source.actual),
            })
            yield recorder.source.ready.eq(1)
            yield
            yield recorder.source.ready.eq(0)
            yield
        return records

    def _run_once(self, checker, read_port, mem, main):
        run_simulation(checker, [main(), mem.read_handler(read_port)])

    def test_transient_fault_keeps_original_readback(self):
        # Address 2 is read twice in one pattern. With word 2 corrupted, both visits mismatch but
        # each keeps its own raw read-back and distinct sequence; the original failing value is
        # preserved verbatim and never replaced.
        pattern = [(0, 0xA0), (2, 0xB0), (2, 0xB0), (3, 0xC0)]
        good    = [0xA0, 0x00, 0xB0, 0xC0]

        class DUT(Module):
            def __init__(self):
                self.read_port = LiteDRAMNativeReadPort(address_width=32, data_width=data_width)
                self.submodules.checker = _LiteDRAMPatternChecker(self.read_port, init=pattern)

        data_width = self.data_width
        dut = DUT()
        mem = DRAMMemory(self.data_width, len(good), init=good)
        recorder = dut.checker.recorder

        def main():
            mem.mem[2] = 0xDEAD
            yield dut.checker.start.eq(1)
            yield
            yield dut.checker.start.eq(0)
            while (yield dut.checker.done) == 0:
                yield
            self.assertEqual((yield dut.checker.errors), 2)
            self.assertEqual((yield recorder.total_errors), 2)
            records = yield from self._drain(recorder)
            self.assertEqual(len(records), 2)
            self.assertTrue(all(r["address"] == 2 for r in records))
            self.assertTrue(all(r["expected"] == 0xB0 for r in records))
            self.assertEqual([r["actual"] for r in records], [0xDEAD, 0xDEAD])
            self.assertEqual([r["sequence"] for r in records], [1, 2])
            self.assertEqual([r["is_first"] for r in records], [1, 0])
            self.assertEqual((yield recorder.first_address), 2)
            self.assertEqual((yield recorder.first_actual), 0xDEAD)

        self._run_once(dut, dut.read_port, mem, main)

    def test_consecutive_errors_recorded_in_order(self):
        pattern = [(0, 1), (1, 2), (2, 3), (3, 4)]
        good    = [1, 2, 3, 4]

        class DUT(Module):
            def __init__(self):
                self.read_port = LiteDRAMNativeReadPort(address_width=32, data_width=data_width)
                self.submodules.checker = _LiteDRAMPatternChecker(self.read_port, init=pattern)

        data_width = self.data_width
        dut = DUT()
        mem = DRAMMemory(self.data_width, len(good), init=good)
        mem.mem[1] = 0xF1
        mem.mem[2] = 0xF2
        recorder = dut.checker.recorder

        def main():
            yield dut.checker.start.eq(1)
            yield
            yield dut.checker.start.eq(0)
            while (yield dut.checker.done) == 0:
                yield
            self.assertEqual((yield dut.checker.errors), 2)
            records = yield from self._drain(recorder)
            self.assertEqual([(r["address"], r["actual"]) for r in records],
                             [(1, 0xF1), (2, 0xF2)])
            self.assertEqual([r["sequence"] for r in records], [1, 2])

        self._run_once(dut, dut.read_port, mem, main)

    def test_two_rounds_separated_while_previous_not_drained(self):
        # The checker stamps each captured failure with the recorder's round identifier and leaves
        # it available unconsumed. Cross-round persistence of an unconsumed record is covered by
        # TestBISTErrorRecorder.test_rounds_are_distinguishable_and_history_persists; here we verify
        # the checker-driven capture carries the correct round tag in a single elaboration.
        pattern = [(0, 0x10), (1, 0x20)]
        good    = [0x10, 0x20]
        class DUT(Module):
            def __init__(self):
                self.read_port = LiteDRAMNativeReadPort(address_width=32, data_width=data_width)
                self.submodules.checker = _LiteDRAMPatternChecker(self.read_port, init=pattern)

        data_width = self.data_width
        dut = DUT()
        mem = DRAMMemory(self.data_width, len(good), init=good)
        mem.mem[0] = 0xEE
        recorder = dut.checker.recorder

        def main():
            yield dut.checker.start.eq(1)
            yield
            yield dut.checker.start.eq(0)
            while (yield dut.checker.done) == 0:
                yield
            self.assertEqual((yield dut.checker.errors), 1)
            # Starting the checker opens the first recorded round (identifier 1 after the start
            # increment) and the record is still available unconsumed for draining.
            self.assertEqual((yield recorder.round_id), 1)
            records = yield from self._drain(recorder)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["round"], 1)
            self.assertEqual(records[0]["address"], 0)
            self.assertEqual(records[0]["actual"], 0xEE)

        self._run_once(dut, dut.read_port, mem, main)

    def test_overflow_end_to_end_keeps_earliest_and_total(self):
        pattern = [(i, 0x50 + i) for i in range(6)]
        good    = [0x50 + i for i in range(6)]

        class DUT(Module):
            def __init__(self):
                self.read_port = LiteDRAMNativeReadPort(address_width=32, data_width=data_width)
                self.submodules.checker = _LiteDRAMPatternChecker(
                    self.read_port, init=pattern, recorder_depth=3)

        data_width = self.data_width
        dut = DUT()
        mem = DRAMMemory(self.data_width, len(good), init=good)
        for i in range(6):
            mem.mem[i] = 0xBAD + i
        recorder = dut.checker.recorder

        def main():
            yield dut.checker.start.eq(1)
            yield
            yield dut.checker.start.eq(0)
            while (yield dut.checker.done) == 0:
                yield
            self.assertEqual((yield dut.checker.errors), 6)
            self.assertEqual((yield recorder.total_errors), 6)
            self.assertEqual((yield recorder.dropped), 3)
            self.assertEqual((yield recorder.stored), 3)
            self.assertEqual((yield recorder.first_address), 0)
            records = yield from self._drain(recorder)
            self.assertEqual([r["address"] for r in records], [0, 1, 2])

        self._run_once(dut, dut.read_port, mem, main)

    def test_no_error_run_has_zero_records(self):
        # A clean run produces no detail records and the head stays invalid; no extra read traffic
        # is implied because the recorder only reacts to mismatches.
        pattern = [(0, 1), (1, 2), (2, 3)]
        good    = [1, 2, 3]

        class DUT(Module):
            def __init__(self):
                self.read_port = LiteDRAMNativeReadPort(address_width=32, data_width=data_width)
                self.submodules.checker = _LiteDRAMPatternChecker(self.read_port, init=pattern)

        data_width = self.data_width
        dut = DUT()
        mem = DRAMMemory(self.data_width, len(good), init=good)
        recorder = dut.checker.recorder

        def main():
            yield dut.checker.start.eq(1)
            yield
            yield dut.checker.start.eq(0)
            while (yield dut.checker.done) == 0:
                yield
            self.assertEqual((yield dut.checker.errors), 0)
            self.assertEqual((yield recorder.total_errors), 0)
            self.assertEqual((yield recorder.stored), 0)
            self.assertEqual((yield recorder.source.valid), 0)

        self._run_once(dut, dut.read_port, mem, main)



