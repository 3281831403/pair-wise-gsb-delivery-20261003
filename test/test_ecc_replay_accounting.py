import unittest

from migen import *

from litex.gen.sim import run_simulation, passive
from litex.soc.cores.ecc import ECCEncoder

from litedram.common import LiteDRAMNativePort
from litedram.frontend.ecc import LiteDRAMNativePortECC

from test.common import timeout_generator


def encode_ecc_fragments(values, k=8):
    encoders = [ECCEncoder(k) for _ in values]

    class EncoderDUT(Module):
        def __init__(self):
            for encoder in encoders:
                self.submodules += encoder

    encoded = []

    def generator():
        for encoder, value in zip(encoders, values):
            yield encoder.i.eq(value)
        yield
        for encoder in encoders:
            encoded.append((yield encoder.o))

    run_simulation(EncoderDUT(), generator())
    return encoded


def pack_fragments(values, width=13):
    return sum(value << (width*i) for i, value in enumerate(values))


class ECCReplayDUT(Module):
    def __init__(self):
        self.user = LiteDRAMNativePort("both", 16, 64)
        self.mem  = LiteDRAMNativePort("both", 16, 104)
        self.ecc  = LiteDRAMNativePortECC(self.user, self.mem, burst_cycles=8)
        self.submodules.ecc = self.ecc


class TestECCReplayAccounting(unittest.TestCase):
    def test_backpressure_clear_boundary_and_mixed_fragments(self):
        values = list(range(8))
        clean = pack_fragments(encode_ecc_fragments(values))
        expected_user = sum(value << (8*i) for i, value in enumerate(values))

        old_sec = clean ^ (1 << (2*13 + 3))
        mixed = clean
        mixed ^= 1 << (1*13 + 2)
        mixed ^= 1 << (3*13 + 4)
        mixed ^= 1 << (5*13 + 1)
        mixed ^= 1 << (5*13 + 2)

        dut = ECCReplayDUT()
        received = []

        @passive
        def monitor():
            while True:
                if (yield dut.user.rdata.valid) and (yield dut.user.rdata.ready):
                    received.append((yield dut.user.rdata.data))
                yield

        def main_generator():
            yield dut.ecc.enable.storage.eq(1)
            yield dut.user.rdata.ready.eq(0)
            yield dut.mem.rdata.valid.eq(0)
            yield

            yield dut.mem.rdata.data.eq(old_sec)
            yield dut.mem.rdata.valid.eq(1)
            yield
            while (yield dut.mem.rdata.ready) == 0:
                yield
            yield dut.mem.rdata.valid.eq(0)
            yield dut.mem.rdata.data.eq(0)
            for _ in range(2):
                yield

            self.assertEqual((yield dut.user.rdata.valid), 1)
            self.assertEqual((yield dut.user.rdata.data), expected_user)
            self.assertEqual((yield dut.ecc.sec_errors.status), 1)
            self.assertEqual((yield dut.ecc.ded_errors.status), 0)
            self.assertEqual((yield dut.ecc.fragment_sec), 1 << 2)

            yield dut.mem.rdata.data.eq(mixed)
            yield dut.mem.rdata.valid.eq(1)
            for _ in range(4):
                yield
                self.assertEqual((yield dut.mem.rdata.ready), 0)
                self.assertEqual((yield dut.ecc.sec_errors.status), 1)
                self.assertEqual((yield dut.ecc.ded_errors.status), 0)
                self.assertEqual((yield dut.ecc.fragment_sec), 1 << 2)
                self.assertEqual((yield dut.ecc.fragment_ded), 0)

            yield from dut.ecc.clear.write(1)
            for _ in range(2):
                yield
            self.assertEqual((yield dut.ecc.sec_errors.status), 0)
            self.assertEqual((yield dut.ecc.ded_errors.status), 0)
            self.assertEqual((yield dut.user.rdata.valid), 1)
            self.assertEqual((yield dut.user.rdata.data), expected_user)
            self.assertEqual((yield dut.ecc.fragment_sec), 1 << 2)

            yield dut.user.rdata.ready.eq(1)
            while not ((yield dut.mem.rdata.valid) and (yield dut.mem.rdata.ready)):
                yield
            yield dut.mem.rdata.valid.eq(0)
            yield dut.mem.rdata.data.eq(0)
            for _ in range(8):
                yield
                if len(received) == 2:
                    break
            yield dut.user.rdata.ready.eq(0)
            for _ in range(2):
                yield

            self.assertEqual(received[0], expected_user)
            self.assertEqual(len(received), 2)
            self.assertEqual((yield dut.ecc.sec_errors.status), 1)
            self.assertEqual((yield dut.ecc.ded_errors.status), 1)
            self.assertEqual((yield dut.ecc.fragment_sec), (1 << 1) | (1 << 3))
            self.assertEqual((yield dut.ecc.fragment_ded), 1 << 5)

        run_simulation(dut, [main_generator(), monitor(), timeout_generator(5000)])

    def test_clear_same_cycle_accept_and_enable_hold(self):
        values = list(range(8))
        clean = pack_fragments(encode_ecc_fragments(values))
        expected_user = sum(value << (8*i) for i, value in enumerate(values))
        old_sec = clean ^ (1 << (2*13 + 3))
        new_sec = clean ^ (1 << (0*13 + 5))

        dut = ECCReplayDUT()
        received = []

        @passive
        def monitor():
            while True:
                if (yield dut.user.rdata.valid) and (yield dut.user.rdata.ready):
                    received.append((yield dut.user.rdata.data))
                yield

        def main_generator():
            yield dut.ecc.enable.storage.eq(1)
            yield dut.user.rdata.ready.eq(0)
            yield dut.mem.rdata.valid.eq(0)
            yield

            yield dut.mem.rdata.data.eq(old_sec)
            yield dut.mem.rdata.valid.eq(1)
            yield
            while (yield dut.mem.rdata.ready) == 0:
                yield
            yield dut.mem.rdata.valid.eq(0)
            yield dut.mem.rdata.data.eq(0)
            for _ in range(2):
                yield
            self.assertEqual((yield dut.ecc.sec_errors.status), 1)

            yield from dut.ecc.clear.write(1)
            for _ in range(2):
                yield
            self.assertEqual((yield dut.ecc.sec_errors.status), 0)

            yield dut.ecc.enable.storage.eq(0)
            for _ in range(3):
                yield
            self.assertEqual((yield dut.ecc.sec_errors.status), 0)
            self.assertEqual((yield dut.ecc.fragment_sec), 1 << 2)
            self.assertEqual((yield dut.user.rdata.data), expected_user)

            yield dut.ecc.enable.storage.eq(1)
            for _ in range(3):
                yield
            self.assertEqual((yield dut.ecc.sec_errors.status), 0)
            self.assertEqual((yield dut.ecc.fragment_sec), 1 << 2)
            self.assertEqual((yield dut.user.rdata.data), expected_user)

            yield dut.mem.rdata.data.eq(new_sec)
            yield dut.mem.rdata.valid.eq(1)
            yield
            self.assertEqual((yield dut.mem.rdata.ready), 0)

            yield dut.user.rdata.ready.eq(1)
            yield dut.ecc.clear.wr_stb.eq(1)
            yield
            yield dut.ecc.clear.wr_stb.eq(0)
            yield dut.mem.rdata.valid.eq(0)
            yield dut.mem.rdata.data.eq(0)
            for _ in range(8):
                yield
                if len(received) == 2:
                    break
            yield dut.user.rdata.ready.eq(0)
            for _ in range(2):
                yield

            self.assertEqual(received, [expected_user, expected_user])
            self.assertEqual((yield dut.ecc.sec_errors.status), 1)
            self.assertEqual((yield dut.ecc.ded_errors.status), 0)
            self.assertEqual((yield dut.ecc.fragment_sec), 1 << 0)

        run_simulation(dut, [main_generator(), monitor(), timeout_generator(5000)])

    def test_continuous_reads_keep_one_word_per_cycle(self):
        nwords = 8
        words = []
        expected = []
        for word_index in range(nwords):
            values = [(word_index*17 + fragment*3) & 0xff for fragment in range(8)]
            words.append(pack_fragments(encode_ecc_fragments(values)))
            expected.append(sum(value << (8*i) for i, value in enumerate(values)))

        dut = ECCReplayDUT()
        outputs = []

        @passive
        def monitor():
            cycle = 0
            while True:
                if (yield dut.user.rdata.valid) and (yield dut.user.rdata.ready):
                    outputs.append((cycle, (yield dut.user.rdata.data)))
                yield
                cycle += 1

        def main_generator():
            yield dut.ecc.enable.storage.eq(1)
            yield dut.user.rdata.ready.eq(1)
            yield dut.mem.rdata.valid.eq(1)
            for word in words:
                yield dut.mem.rdata.data.eq(word)
                yield
                while (yield dut.mem.rdata.ready) == 0:
                    yield
            yield dut.mem.rdata.valid.eq(0)
            for _ in range(20):
                yield

        run_simulation(dut, [main_generator(), monitor(), timeout_generator(5000)])
        self.assertEqual([data for _, data in outputs], expected)
        cycles = [cycle for cycle, _ in outputs]
        self.assertEqual(len(cycles), nwords)
        self.assertTrue(all(next_cycle == cycle + 1
                            for cycle, next_cycle in zip(cycles, cycles[1:])))


if __name__ == "__main__":
    unittest.main()
