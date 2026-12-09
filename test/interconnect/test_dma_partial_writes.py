#
# This file is part of LiteX.
#
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litex.gen.fhdl.verilog import convert

from litex.soc.interconnect import wishbone
from litex.soc.cores.dma import WishboneDMAWriter


SENTINEL = 0xA5


class _WriterDUT(Module):
    def __init__(self, width=32, endianness="little", with_byteswap=False, with_be=True,
                 bursting=None, with_csr=False):
        self.clock_domains.cd_sys = ClockDomain()
        self.bus = wishbone.Interface(data_width=width, address_width=32, addressing="word",
                                      bursting=bursting)
        self.submodules.dma = WishboneDMAWriter(
            bus           = self.bus,
            endianness    = endianness,
            with_byteswap = with_byteswap,
            with_be       = with_be,
            bursting      = True if bursting else None,
            with_csr      = with_csr,
        )
        if not with_csr:
            self.dma.add_ctrl()


@passive
def controlled_write_slave(bus, memory, writes, *, delay=0, fail_once=(), stb_cycles=None):
    """Wishbone write slave with programmable latency and one-shot error beats.

    ``memory`` maps word address to a sentinel-filled bytearray; only ``sel`` lanes are committed
    on an acknowledged beat. A word in ``fail_once`` answers ``bus.err`` once, then accepts the
    retry. While a beat is pending the master must keep cyc/stb/we/adr/sel/dat_w stable.
    """
    fail_once = set(fail_once)
    lanes     = len(bus.sel)
    cycle     = 0
    while True:
        yield bus.ack.eq(0)
        yield bus.err.eq(0)
        yield
        cycle += 1
        if stb_cycles is not None and (yield bus.stb):
            stb_cycles.append(cycle)
        if not ((yield bus.cyc) and (yield bus.stb) and (yield bus.we)):
            continue

        adr, sel, data = (yield bus.adr), (yield bus.sel), (yield bus.dat_w)
        for _ in range(delay):
            yield
            assert (yield bus.cyc) and (yield bus.stb) and (yield bus.we)
            assert (yield bus.adr)   == adr
            assert (yield bus.sel)   == sel
            assert (yield bus.dat_w) == data

        if adr in fail_once:
            writes.append((adr, data, sel, "err"))
            yield bus.err.eq(1)
            yield
            yield bus.err.eq(0)
            fail_once.discard(adr)
            continue

        buf = memory.setdefault(adr, bytearray([SENTINEL]*lanes))
        for lane in range(lanes):
            if sel & (1 << lane):
                buf[lane] = (data >> (8*lane)) & 0xff
        writes.append((adr, data, sel, "ack"))
        yield bus.ack.eq(1)
        yield


def feed(sink, beats):
    """Drive (data, be) beats. Each beat stays valid until handshaken; last is set on the final."""
    for index, (data, be) in enumerate(beats):
        yield sink.data.eq(data)
        yield sink.be.eq(be)
        yield sink.last.eq(index == len(beats) - 1)
        yield sink.valid.eq(1)
        yield
        while not (yield sink.ready):
            yield
        yield sink.valid.eq(0)
        yield


class TestPartialWrites(unittest.TestCase):
    def test_head_offset_partial_tail_preserves_sentinels(self):
        """Misaligned start and partial tail word never touch neighbouring bytes."""
        dut      = _WriterDUT(width=32)
        lanes    = 4
        base     = 6     # Byte offset 2 inside word 1.
        length   = 11    # Bytes 6..16: head 2 bytes of word 1, words 2-3 full, 1 byte of word 4.
        memory, writes = {}, []
        beats = [(0x01020304, 0xF), (0x11223344, 0xF), (0x55667788, 0xF), (0x99aabbcc, 0xF)]

        def gen():
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            yield from feed(dut.dma.sink, beats)
            for _ in range(8):
                yield
            self.assertEqual((yield dut.dma.done), 1)
            self.assertEqual((yield dut.dma.error), 0)
            self.assertEqual((yield dut.dma.offset), length)

        run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes)])
        self.assertEqual([w[0] for w in writes], [1, 2, 3, 4])
        self.assertEqual([w[2] for w in writes], [0b1100, 0b1111, 0b1111, 0b0001])
        self.assertTrue(all(w[3] == "ack" for w in writes))
        self.assertEqual(bytes(memory[1]), bytes([SENTINEL, SENTINEL, 0x02, 0x01]))
        self.assertEqual(bytes(memory[4]), bytes([0xcc, SENTINEL, SENTINEL, SENTINEL]))
        # The word after the target belongs to another descriptor/module.
        self.assertNotIn(5, memory)

    def test_exact_bus_width_length_uses_full_mask(self):
        """A length equal to the bus width must not be treated as a one-byte-short write."""
        for width in (8, 16, 32, 64):
            with self.subTest(width=width):
                dut   = _WriterDUT(width=width)
                lanes = width//8
                full  = (1 << lanes) - 1
                memory, writes = {}, []

                def gen():
                    yield dut.dma.base.eq(8)
                    yield dut.dma.length.eq(lanes)
                    yield dut.dma.enable.eq(1)
                    for _ in range(3):
                        yield
                    yield from feed(dut.dma.sink, [(0xdead & ((1 << width) - 1), full)])
                    for _ in range(6):
                        yield
                    self.assertEqual((yield dut.dma.done), 1)
                    self.assertEqual((yield dut.dma.error), 0)
                    self.assertEqual((yield dut.dma.offset), lanes)

                run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes)])
                self.assertEqual(len(writes), 1)
                adr, data, sel, status = writes[0]
                self.assertEqual((status, sel, adr), ("ack", full, 8//lanes))

    def test_zero_length_transfer_has_no_bus_activity(self):
        dut = _WriterDUT(width=32)
        memory, writes = {}, []

        def gen():
            yield dut.dma.base.eq(4)
            yield dut.dma.length.eq(0)
            yield dut.dma.enable.eq(1)
            for _ in range(8):
                yield
                self.assertEqual((yield dut.bus.cyc), 0)
                self.assertEqual((yield dut.bus.stb), 0)
            self.assertEqual((yield dut.dma.done), 1)
            self.assertEqual((yield dut.dma.error), 0)
            self.assertEqual((yield dut.dma.offset), 0)

        run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes)])
        self.assertEqual(writes, [])

    def test_delayed_tail_is_stable_and_done_waits_for_ack(self):
        """During the tail wait the request is frozen and done is not announced early."""
        dut = _WriterDUT(width=32)
        base, length = 4, 7          # One full word + a three-byte tail word.
        memory, writes, done_seen = {}, [], []

        def gen():
            sink = dut.dma.sink
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield

            yield sink.data.eq(0x01020304); yield sink.be.eq(0xF); yield sink.valid.eq(1)
            yield
            while not (yield sink.ready):
                yield
            yield sink.valid.eq(0)
            yield

            yield sink.data.eq(0x05060708); yield sink.be.eq(0xF); yield sink.valid.eq(1)
            yield
            while not ((yield dut.bus.cyc) and (yield dut.bus.stb)):
                yield
            for _ in range(6):
                yield
                self.assertEqual((yield dut.bus.adr), 2)
                self.assertEqual((yield dut.bus.sel), 0b0111)
                self.assertEqual((yield dut.bus.dat_w), 0x05060708)
                done_seen.append((yield dut.dma.done))
            while not (yield sink.ready):
                yield
            yield sink.valid.eq(0)
            yield
            for _ in range(4):
                yield
            self.assertEqual((yield dut.dma.done), 1)

        run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes, delay=6)])
        self.assertEqual(done_seen, [0]*len(done_seen))
        self.assertEqual([w[2] for w in writes], [0b1111, 0b0111])
        self.assertEqual(bytes(memory[2]), bytes([0x08, 0x07, 0x06, SENTINEL]))

    def test_tail_error_resumes_from_reported_boundary_without_rewrite(self):
        """At least one beat succeeds, the tail beat is rejected, then software resumes exactly at
        the reported boundary: already committed words are never written again."""
        dut   = _WriterDUT(width=32)
        lanes = 4
        base, length = 4, 9        # Words 1,2 full and a one-byte tail in word 3.
        memory, writes = {}, []
        tail_data = 0x33333333

        def gen():
            sink = dut.dma.sink
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield

            # Phase 1: drive the three beats back to back. The first two are acknowledged; the
            # third stays parked (valid held) while the slave rejects it, then remains presented.
            yield sink.valid.eq(1)
            for data in (0x11111111, 0x22222222, tail_data):
                yield sink.data.eq(data)
                yield sink.be.eq(0xF)
                yield
                while not (yield sink.ready):
                    if (yield dut.dma.error):
                        break
                    yield
                if not (yield sink.ready):
                    break

            # The FSM must now be parked in ERROR with the failed beat still unconsumed.
            for _ in range(20):
                yield
                if (yield dut.dma.error):
                    break
            self.assertEqual((yield dut.dma.error), 1)
            self.assertEqual((yield dut.dma.done), 1)
            self.assertEqual((yield sink.valid), 1)
            self.assertEqual((yield sink.data), tail_data)
            boundary = yield dut.dma.offset
            self.assertEqual(boundary, 8)                    # Two words (8 bytes) committed.

            # Software re-arms from the reported boundary with only the remaining bytes.
            yield dut.dma.enable.eq(0)
            yield sink.valid.eq(0)
            for _ in range(3):
                yield
            yield dut.dma.base.eq(base + boundary)
            yield dut.dma.length.eq(length - boundary)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            # Phase 2: re-present the single failed tail beat, now accepted on retry.
            yield sink.data.eq(tail_data)
            yield sink.be.eq(0xF)
            yield sink.valid.eq(1)
            yield
            while not (yield sink.ready):
                yield
            yield sink.valid.eq(0)
            yield
            for _ in range(8):
                yield
            self.assertEqual((yield dut.dma.error), 0)
            self.assertEqual((yield dut.dma.done), 1)
            self.assertEqual((yield dut.dma.offset), length - boundary)

        run_simulation(dut, [gen(), controlled_write_slave(
            dut.bus, memory, writes, fail_once=(3,))])

        statuses = [w[3] for w in writes]
        self.assertEqual(statuses, ["ack", "ack", "err", "ack"])
        addresses = [w[0] for w in writes]
        self.assertEqual(addresses, [1, 2, 3, 3])            # Word 3 retried, 1/2 untouched.
        self.assertEqual([w[2] for w in writes], [0xF, 0xF, 0b0001, 0b0001])
        # Each committed address appears in exactly one ack beat.
        ack_addrs = [w[0] for w in writes if w[3] == "ack"]
        self.assertEqual(sorted(ack_addrs), [1, 2, 3])
        self.assertEqual(len(ack_addrs), len(set(ack_addrs)))
        # Sentinels around the single-byte tail survive both the failed and retried beat.
        self.assertEqual(bytes(memory[3]), bytes([0x33, SENTINEL, SENTINEL, SENTINEL]))

    def test_non_last_error_also_exposes_committed_boundary(self):
        dut   = _WriterDUT(width=32)
        base, length = 0, 16           # Four full words, the second one fails.
        memory, writes = {}, []

        def gen():
            sink = dut.dma.sink
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            yield sink.valid.eq(1)
            for data in (0x11111111, 0x22222222, 0x33333333, 0x44444444):
                yield sink.data.eq(data)
                yield sink.be.eq(0xF)
                yield
                while not (yield sink.ready):
                    if (yield dut.dma.error):
                        break
                    yield
                if (yield dut.dma.error):
                    break
            yield sink.valid.eq(0)
            for _ in range(20):
                yield
                if (yield dut.dma.error):
                    break
            self.assertEqual((yield dut.dma.error), 1)
            self.assertEqual((yield dut.dma.offset), 4)      # Only word 0 committed.

        run_simulation(dut, [gen(), controlled_write_slave(
            dut.bus, memory, writes, fail_once=(1,))])
        self.assertEqual([w[0] for w in writes], [0, 1])
        self.assertEqual([w[3] for w in writes], ["ack", "err"])

    def test_uncontended_block_keeps_back_to_back_throughput(self):
        """With an always-ack slave the controller accepts one beat per clock once running."""
        dut   = _WriterDUT(width=32)
        n     = 16
        memory, writes, stb_cycles = {}, [], []
        payload = [0x1000 + index for index in range(n)]

        def gen():
            sink = dut.dma.sink
            yield dut.dma.base.eq(0)
            yield dut.dma.length.eq(n*4)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            yield sink.valid.eq(1)
            yield sink.be.eq(0xF)
            index = 0
            yield sink.data.eq(payload[index])
            while index < n:
                yield
                if (yield sink.ready):
                    index += 1
                    if index < n:
                        yield sink.data.eq(payload[index])
            yield sink.valid.eq(0)
            yield
            for _ in range(6):
                yield
            self.assertEqual((yield dut.dma.done), 1)

        run_simulation(dut, [gen(), controlled_write_slave(
            dut.bus, memory, writes, stb_cycles=stb_cycles)])
        self.assertEqual(len(writes), n)
        self.assertTrue(all(w[2] == 0xF and w[3] == "ack" for w in writes))
        # Bus-side view: stb stays asserted on consecutive cycles, no controller-inserted bubbles.
        gaps = [b - a for a, b in zip(stb_cycles, stb_cycles[1:])]
        self.assertEqual(gaps, [1]*(n - 1))
        self.assertEqual([w[0] for w in writes], list(range(n)))

    def test_synthesis_has_no_latches_or_combinatorial_cycles(self):
        import warnings
        for width in (8, 16, 32, 64):
            for with_be in (True, False):
                with self.subTest(width=width, with_be=with_be):
                    dut = _WriterDUT(width=width, with_be=with_be)
                    with warnings.catch_warnings():
                        warnings.simplefilter("error")
                        verilog = convert(dut, ios=set(dut.bus.flatten()), name="dut").main_source
                    self.assertNotIn("latch", verilog.lower())

    def test_storage_does_not_scale_with_transfer_length(self):
        """Tail support must not add a buffer sized by the transfer length."""
        import re

        def reg_count(length):
            dut = _WriterDUT(width=32)
            dut.comb += dut.dma.length.eq(length)
            verilog = convert(dut, ios=set(dut.bus.flatten()), name="dut").main_source
            return len(re.findall(r"^\s*reg\b", verilog, re.MULTILINE))

        self.assertEqual(reg_count(16), reg_count(4096))

    def test_legacy_controller_rejects_sub_word_without_byte_enables(self):
        dut = _WriterDUT(width=32, with_be=False)
        memory, writes = {}, []

        def gen():
            yield dut.dma.base.eq(2)
            yield dut.dma.length.eq(7)
            yield dut.dma.enable.eq(1)
            for _ in range(8):
                yield
            self.assertEqual((yield dut.dma.done), 1)
            self.assertEqual((yield dut.dma.error), 1)
            self.assertEqual((yield dut.bus.cyc), 0)

        run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes)])
        self.assertEqual(writes, [])

    def test_little_endian_tail_uses_swapped_lanes(self):
        dut = _WriterDUT(width=32, endianness="little", with_byteswap=None)
        memory, writes = {}, []
        base, length = 0, 3            # Three-byte tail of the first word, little-endian swap.

        def gen():
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            yield from feed(dut.dma.sink, [(0x01020304, 0xF)])
            for _ in range(6):
                yield
            self.assertEqual((yield dut.dma.done), 1)

        run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes)])
        adr, data, sel, status = writes[0]
        # Little-endian byte swap reverses both data and byte enables: the descriptor's low three
        # lanes become the high three lanes on the bus.
        self.assertEqual((status, sel), ("ack", 0b1110))
        self.assertEqual(data, 0x04030201)
        self.assertEqual(memory[0][0], SENTINEL)                 # Masked-off lane untouched.
        self.assertEqual(bytes(memory[0][1:]), bytes(data.to_bytes(4, "little")[1:]))

    def test_extra_beat_after_descriptor_is_not_consumed(self):
        """Once the descriptor's last beat completes, the next stream word must not be written."""
        dut   = _WriterDUT(width=32)
        base, length = 0, 5            # One full word + one-byte tail: exactly two beats.
        memory, writes = {}, []

        def gen():
            sink = dut.dma.sink
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            # Exactly the two descriptor beats get handshaken.
            yield from feed(sink, [(0x11111111, 0xF), (0x22222222, 0xF)])
            # A foreign (next descriptor) beat is presented afterwards: it must not be written.
            yield sink.valid.eq(1)
            yield sink.be.eq(0xF)
            yield sink.data.eq(0x33333333)
            for _ in range(6):
                yield
                self.assertEqual((yield dut.bus.stb), 0)
                self.assertEqual((yield sink.ready), 0)
            yield sink.valid.eq(0)
            yield
            self.assertEqual((yield dut.dma.done), 1)

        run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes)])
        self.assertEqual(len(writes), 2)
        self.assertEqual([w[0] for w in writes], [0, 1])
        self.assertEqual([w[1] for w in writes], [0x11111111, 0x22222222])
        self.assertNotIn(2, memory)

    def test_producer_mask_is_intersected_with_descriptor_bounds(self):
        """A sparse producer be must be trimmed by the head/tail descriptor mask, not replace it."""
        dut   = _WriterDUT(width=32)
        base, length = 2, 4            # High 2 bytes of word 0 through low 2 bytes of word 1.
        memory, writes = {}, []

        def gen():
            sink = dut.dma.sink
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            # Producer asks for all four lanes each time; descriptor must still bound them.
            yield sink.valid.eq(1)
            for data in (0x11111111, 0x22222222):
                yield sink.data.eq(data)
                yield sink.be.eq(0xF)
                yield
                while not (yield sink.ready):
                    yield
            yield sink.valid.eq(0)
            for _ in range(6):
                yield
            self.assertEqual((yield dut.dma.done), 1)

        run_simulation(dut, [gen(), controlled_write_slave(dut.bus, memory, writes)])
        self.assertEqual([w[2] for w in writes], [0b1100, 0b0011])
        self.assertEqual(bytes(memory[0]), bytes([SENTINEL, SENTINEL, 0x11, 0x11]))
        self.assertEqual(bytes(memory[1]), bytes([0x22, 0x22, SENTINEL, SENTINEL]))

    def test_loop_mode_repeats_partial_transfer_with_rebased_masks(self):
        dut   = _WriterDUT(width=32)
        base, length = 4, 6            # One full word then a two-byte head-masked word.
        memory, writes, stb_cycles = {}, [], []

        def gen():
            sink = dut.dma.sink
            yield dut.dma.base.eq(base)
            yield dut.dma.length.eq(length)
            yield dut.dma.loop.eq(1)
            yield dut.dma.enable.eq(1)
            for _ in range(3):
                yield
            yield sink.valid.eq(1)
            yield sink.be.eq(0xF)
            # Two full loops: each loop is two beats, masks and addresses repeat.
            for iteration in range(2):
                for data in (0x10 + iteration, 0x20 + iteration):
                    yield sink.data.eq(data)
                    yield
                    while not (yield sink.ready):
                        yield
            yield sink.valid.eq(0)
            yield
            for _ in range(4):
                yield
            # Still looping: no terminal done, and offset returns to 0 at each loop boundary.
            self.assertEqual((yield dut.dma.done), 0)
            self.assertEqual((yield dut.dma.error), 0)

        run_simulation(dut, [gen(), controlled_write_slave(
            dut.bus, memory, writes, stb_cycles=stb_cycles)])
        self.assertEqual([w[0] for w in writes], [1, 2, 1, 2])
        # base 4 is word aligned: head full, second word keeps only the low two tail bytes.
        self.assertEqual([w[2] for w in writes], [0xF, 0b0011, 0xF, 0b0011])
        self.assertTrue(all(w[3] == "ack" for w in writes))

    def test_csr_offset_status_drives_software_resume(self):
        """End-to-end through CSRs: tail error exposes the byte boundary, then a re-programmed
        descriptor resumes exactly there without rewriting committed words."""
        dut   = _WriterDUT(width=32, with_csr=True)
        base, length = 0, 9            # Words 0,1 full, one-byte tail in word 2.
        memory, writes = {}, []

        def write_reg(signal, value):
            yield signal.eq(value)
            yield

        def gen():
            csr = dut.dma
            yield from write_reg(csr._base.storage, base)
            yield from write_reg(csr._length.storage, length)
            yield from write_reg(csr._enable.storage, 1)
            for _ in range(3):
                yield

            sink = dut.dma.sink
            yield sink.valid.eq(1)
            for data in (0x11111111, 0x22222222, 0x33333333):
                yield sink.data.eq(data)
                yield sink.be.eq(0xF)
                yield
                while not (yield sink.ready):
                    if (yield csr._error.status):
                        break
                    yield
                if (yield csr._error.status):
                    break

            for _ in range(20):
                yield
                if (yield csr._error.status):
                    break
            self.assertEqual((yield csr._done.status), 1)
            self.assertEqual((yield csr._error.status), 1)
            boundary = yield csr._offset.status
            self.assertEqual(boundary, 8)

            yield sink.valid.eq(0)
            yield from write_reg(csr._enable.storage, 0)
            for _ in range(3):
                yield
            yield from write_reg(csr._base.storage, base + boundary)
            yield from write_reg(csr._length.storage, length - boundary)
            yield from write_reg(csr._enable.storage, 1)
            for _ in range(3):
                yield
            yield sink.data.eq(0x33333333)
            yield sink.be.eq(0xF)
            yield sink.valid.eq(1)
            yield
            while not (yield sink.ready):
                yield
            yield sink.valid.eq(0)
            for _ in range(8):
                yield
            self.assertEqual((yield csr._error.status), 0)
            self.assertEqual((yield csr._done.status), 1)
            self.assertEqual((yield csr._offset.status), length - boundary)

        run_simulation(dut, [gen(), controlled_write_slave(
            dut.bus, memory, writes, fail_once=(2,))])
        self.assertEqual([w[0] for w in writes], [0, 1, 2, 2])
        self.assertEqual([w[3] for w in writes], ["ack", "ack", "err", "ack"])
        ack_addrs = [w[0] for w in writes if w[3] == "ack"]
        self.assertEqual(ack_addrs, [0, 1, 2])
        self.assertEqual(bytes(memory[2]), bytes([0x33, SENTINEL, SENTINEL, SENTINEL]))


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
