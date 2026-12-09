#
# This file is part of LiteDRAM.
#
# Copyright (c) 2018-2019 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest
import random

from migen import *

from litedram.common import *
from litedram.frontend.adapter import LiteDRAMNativePortConverter
from litedram.frontend.axi import *

from test.common import *

from litex.gen.sim import *


# Burst/Beat Helpers -------------------------------------------------------------------------------

class Burst:
    def __init__(self, addr, type=BURST_FIXED, len=0, size=0):
        self.addr = addr
        self.type = type
        self.len  = len
        self.size = size

    def to_beats(self):
        r = []
        for i in range(self.len + 1):
            if self.type == BURST_INCR:
                offset = i*2**(self.size)
                r += [Beat(self.addr + offset)]
            elif self.type == BURST_WRAP:
                offset = (i*2**(self.size))%((2**self.size)*(self.len))
                r += [Beat(self.addr + offset)]
            else:
                r += [Beat(self.addr)]
        return r


class Beat:
    def __init__(self, addr):
        self.addr = addr

# Access Helpers -----------------------------------------------------------------------------------

class Access(Burst):
    def __init__(self, addr, data, strb, id, **kwargs):
        Burst.__init__(self, addr, **kwargs)
        self.data = data
        self.strb = strb
        self.id   = id


class Write(Access): pass

class Read(Access): pass

def strb_to_mask(strb, data_width):
    mask = 0
    for i in reversed(range(data_width//8)):
        mask <<= 8
        if (strb >> i) & 0x1:
            mask |= 0xff
    return mask

# Test AXI -----------------------------------------------------------------------------------------

class TestAXI(unittest.TestCase):
    def _test_axi2native(self,
        naccesses=16, simultaneous_writes_reads=False,
        # AXI WRAP burst support of the DUT (the harness only issues INCR/FIXED bursts).
        with_wrap = True,
        # Random: 0: min (no random), 100: max.
        # Burst randomness
        id_rand_enable   = False,
        len_rand_enable  = False,
        data_rand_enable = False,
        # Flow valid randomness
        aw_valid_random = 0,
        w_valid_random  = 0,
        ar_valid_random = 0,
        r_valid_random  = 0,
        # Flow ready randomness
        w_ready_random  = 0,
        b_ready_random  = 0,
        r_ready_random  = 0,
        # AXI base address of the DRAM
        base_address    = 0
        ):

        def writes_cmd_generator(axi_port, writes):
            prng = random.Random(42)
            for write in writes:
                while prng.randrange(100) < aw_valid_random:
                    yield
                # Send command
                yield axi_port.aw.valid.eq(1)
                yield axi_port.aw.addr.eq(base_address + (write.addr<<2))
                yield axi_port.aw.burst.eq(write.type)
                yield axi_port.aw.len.eq(write.len)
                yield axi_port.aw.size.eq(write.size)
                yield axi_port.aw.id.eq(write.id)
                yield
                while (yield axi_port.aw.ready) == 0:
                    yield
                yield axi_port.aw.valid.eq(0)

        def writes_data_generator(axi_port, writes):
            prng = random.Random(42)
            for write in writes:
                for i, (data, strb) in enumerate(zip(write.data, write.strb)):
                    while prng.randrange(100) < w_valid_random:
                        yield
                    # Send data
                    yield axi_port.w.valid.eq(1)
                    if (i == (len(write.data) - 1)):
                        yield axi_port.w.last.eq(1)
                    else:
                        yield axi_port.w.last.eq(0)
                    yield axi_port.w.data.eq(data)
                    yield axi_port.w.strb.eq(strb)
                    yield
                    while (yield axi_port.w.ready) == 0:
                        yield
                    yield axi_port.w.valid.eq(0)
            axi_port.reads_enable = True

        def writes_response_generator(axi_port, writes):
            prng = random.Random(42)
            self.writes_id_errors = 0
            for write in writes:
                # Wait response
                yield axi_port.b.ready.eq(0)
                yield
                while (yield axi_port.b.valid) == 0:
                    yield
                while prng.randrange(100) < b_ready_random:
                    yield
                yield axi_port.b.ready.eq(1)
                yield
                if (yield axi_port.b.id) != write.id:
                    self.writes_id_errors += 1
            axi_port.writes_done = True

        def reads_cmd_generator(axi_port, reads):
            prng = random.Random(42)
            while not axi_port.reads_enable:
                yield
            for read in reads:
                # AXI does not order reads with writes: wait for write responses before checked reads.
                while (not read.dummy) and (not axi_port.writes_done):
                    yield
                while prng.randrange(100) < ar_valid_random:
                    yield
                # Send command
                yield axi_port.ar.valid.eq(1)
                yield axi_port.ar.addr.eq(base_address + (read.addr<<2))
                yield axi_port.ar.burst.eq(read.type)
                yield axi_port.ar.len.eq(read.len)
                yield axi_port.ar.size.eq(read.size)
                yield axi_port.ar.id.eq(read.id)
                yield
                while (yield axi_port.ar.ready) == 0:
                    yield
                yield axi_port.ar.valid.eq(0)

        def reads_response_data_generator(axi_port, reads):
            prng = random.Random(42)
            self.reads_data_errors = 0
            self.reads_id_errors   = 0
            self.reads_last_errors = 0
            while not axi_port.reads_enable:
                yield
            for read in reads:
                for i, (data, strb) in enumerate(zip(read.data, read.strb)):
                    # Wait data / response
                    yield axi_port.r.ready.eq(0)
                    yield
                    while (yield axi_port.r.valid) == 0:
                        yield
                    while prng.randrange(100) < r_ready_random:
                        yield
                    yield axi_port.r.ready.eq(1)
                    yield
                    data_ref = data                    & strb_to_mask(strb, axi_port.data_width)
                    data_cur = (yield axi_port.r.data) & strb_to_mask(strb, axi_port.data_width)
                    if data_ref != data_cur:
                        print(f"ref: {data_ref:08x} vs cur: {data_cur:08x}")
                        self.reads_data_errors += 1
                    if (yield axi_port.r.id) != read.id:
                        self.reads_id_errors += 1
                    if i == (len(read.data) - 1):
                        if (yield axi_port.r.last) != 1:
                            self.reads_last_errors += 1
                    else:
                        if (yield axi_port.r.last) != 0:
                            self.reads_last_errors += 1

        # DUT
        axi_port  = LiteDRAMAXIPort(data_width=32, address_width=32, id_width=8)
        dram_port = LiteDRAMNativePort("both", 32, 32)
        dut       = LiteDRAMAXI2Native(axi_port, dram_port, with_read_modify_write=True,
            base_address=base_address, with_wrap=with_wrap)
        mem       = DRAMMemory(32, 1024)

        # Generate writes/reads
        prng   = random.Random(42)
        writes = []
        offset = 1
        for i in range(naccesses):
            _id   = prng.randrange(2**8)        if   id_rand_enable else i
            _len  = prng.randrange(32)          if  len_rand_enable else i
            _data = [prng.randrange(2**32)      if data_rand_enable else    j for j in range(_len + 1)]
            _strb = [prng.randrange(2**(32//8)) if data_rand_enable else 0xff for j in range(_len + 1)]
            writes.append(Write(offset, _data, _strb, _id, type=BURST_INCR, len=_len, size=log2_int(32//8)))
            offset += _len + 1
        # Dummy reads (simultaneous with writes) before the effective reads.
        dummy_reads = [Read(1023, [0], [2**(32//8)-1], 0, type=BURST_FIXED, len=0, size=log2_int(32//8)) for _ in range(32)]
        for read in dummy_reads:
            read.dummy = True
        for write in writes:
            write.dummy = False
        reads = dummy_reads + writes

        # Simulation
        axi_port.writes_done = False
        if simultaneous_writes_reads:
            axi_port.reads_enable = True
        else:
            axi_port.reads_enable = False # Will be set by writes_data_generator
        generators = [
            writes_cmd_generator(axi_port, writes),
            writes_data_generator(axi_port, writes),
            writes_response_generator(axi_port, writes),
            reads_cmd_generator(axi_port, reads),
            reads_response_data_generator(axi_port, reads),
            mem.read_handler(dram_port, rdata_valid_random=r_valid_random),
            mem.write_handler(dram_port, wdata_ready_random=w_ready_random)
        ]
        run_simulation(dut, generators)
        #mem.show_content()
        self.assertEqual(self.writes_id_errors, 0)
        self.assertEqual(self.reads_data_errors, 0)
        self.assertEqual(self.reads_id_errors, 0)
        self.assertEqual(self.reads_last_errors, 0)

    # Test with no randomness
    def test_axi2native_non_pow2_base_address(self):
        # The DRAM does not have to be mapped at a power-of-two address.
        self._test_axi2native(base_address=0x40010000)

    def test_axi2native_writes_then_reads_no_random(self):
        self._test_axi2native(simultaneous_writes_reads=False)

    def test_axi2native_writes_and_reads_no_random(self):
        self._test_axi2native(simultaneous_writes_reads=True)

    # Test without WRAP burst support (INCR/FIXED bursts only).
    def test_axi2native_without_wrap(self):
        self._test_axi2native(simultaneous_writes_reads=False, with_wrap=False)

    # Test randomness one parameter at a time
    def test_axi2native_writes_then_reads_random_bursts(self):
        self._test_axi2native(
            simultaneous_writes_reads = False,
            id_rand_enable   = True,
            len_rand_enable  = True,
            data_rand_enable = True)

    def test_axi2native_writes_and_reads_random_bursts(self):
        self._test_axi2native(
            simultaneous_writes_reads = True,
            id_rand_enable   = True,
            len_rand_enable  = True,
            data_rand_enable = True)

    def test_axi2native_random_w_ready(self):
        self._test_axi2native(w_ready_random=90)

    def test_axi2native_random_b_ready(self):
        self._test_axi2native(b_ready_random=90)

    def test_axi2native_random_r_ready(self):
        self._test_axi2native(r_ready_random=90)

    def test_axi2native_random_aw_valid(self):
        self._test_axi2native(aw_valid_random=90)

    def test_axi2native_random_w_valid(self):
        self._test_axi2native(w_valid_random=90)

    def test_axi2native_random_ar_valid(self):
        self._test_axi2native(ar_valid_random=90)

    def test_axi2native_random_r_valid(self):
        self._test_axi2native(r_valid_random=90)

    def test_axi2native_write_data_waits_for_cmd(self):
        axi_port  = LiteDRAMAXIPort(data_width=32, address_width=32, id_width=8)
        dram_port = LiteDRAMNativePort("both", 32, 32)
        dut       = LiteDRAMAXI2Native(axi_port, dram_port)

        self.unreserved_wdata_errors = 0

        def axi_write_generator():
            yield axi_port.aw.valid.eq(1)
            yield axi_port.aw.addr.eq(0)
            yield axi_port.aw.burst.eq(BURST_INCR)
            yield axi_port.aw.len.eq(0)
            yield axi_port.aw.size.eq(log2_int(32//8))
            yield axi_port.aw.id.eq(1)

            yield axi_port.w.valid.eq(1)
            yield axi_port.w.data.eq(0x12345678)
            yield axi_port.w.strb.eq(0xf)
            yield axi_port.w.last.eq(1)
            while (yield axi_port.w.ready) == 0:
                yield
            yield axi_port.w.valid.eq(0)

            for _ in range(8):
                yield

        def native_ready_monitor():
            yield dram_port.cmd.ready.eq(0)
            yield dram_port.wdata.ready.eq(1)
            for _ in range(8):
                if (yield dram_port.wdata.valid):
                    self.unreserved_wdata_errors += 1
                yield

        run_simulation(dut, [axi_write_generator(), native_ready_monitor()])
        self.assertEqual(self.unreserved_wdata_errors, 0)

    def _axi2native_single_writes(self, writes, w_buffer_depth=16, with_read_modify_write=False,
        mem_init=[], w_delay=0, aw_delay=0, b_ready_delay=0, ncycles=1000):
        # Issue single-beat writes with independent AW/W timings and return (B IDs, memory).
        axi_port  = LiteDRAMAXIPort(data_width=32, address_width=32, id_width=8)
        dram_port = LiteDRAMNativePort("both", 32, 32)
        dut       = LiteDRAMAXI2Native(axi_port, dram_port,
            w_buffer_depth         = w_buffer_depth,
            with_read_modify_write = with_read_modify_write)
        mem       = DRAMMemory(32, 1024, init=mem_init)
        b_ids     = []

        def aw_generator():
            for _ in range(aw_delay):
                yield
            for addr, data, strb, _id in writes:
                yield axi_port.aw.valid.eq(1)
                yield axi_port.aw.addr.eq(addr)
                yield axi_port.aw.burst.eq(BURST_INCR)
                yield axi_port.aw.len.eq(0)
                yield axi_port.aw.size.eq(log2_int(32//8))
                yield axi_port.aw.id.eq(_id)
                yield
                while (yield axi_port.aw.ready) == 0:
                    yield
                yield axi_port.aw.valid.eq(0)

        def w_generator():
            for _ in range(w_delay):
                yield
            for addr, data, strb, _id in writes:
                yield axi_port.w.valid.eq(1)
                yield axi_port.w.data.eq(data)
                yield axi_port.w.strb.eq(strb)
                yield axi_port.w.last.eq(1)
                yield
                while (yield axi_port.w.ready) == 0:
                    yield
                yield axi_port.w.valid.eq(0)

        def b_generator():
            yield axi_port.b.ready.eq(0)
            for _ in range(b_ready_delay):
                yield
            yield axi_port.b.ready.eq(1)
            for _ in range(ncycles):
                yield
                if (yield axi_port.b.valid) and (yield axi_port.b.ready):
                    b_ids.append((yield axi_port.b.id))

        generators = [
            aw_generator(),
            w_generator(),
            b_generator(),
            mem.read_handler(dram_port),
            mem.write_handler(dram_port),
        ]
        run_simulation(dut, generators)
        return b_ids, mem

    def test_axi2native_b_backpressure(self):
        # Holding BREADY low across more writes than the response buffer can hold must stall the
        # writes, not drop their responses.
        for depth in [2, 4]:
            for with_read_modify_write in [False, True]:
                with self.subTest(depth=depth, with_read_modify_write=with_read_modify_write):
                    writes = [(4*(16 + i), 0x100 + i, 0xf, i) for i in range(2*depth + 1)]
                    b_ids, mem = self._axi2native_single_writes(writes,
                        w_buffer_depth         = depth,
                        with_read_modify_write = with_read_modify_write,
                        b_ready_delay          = 200)
                    self.assertEqual(b_ids, [_id for _, _, _, _id in writes])
                    for addr, data, _, _ in writes:
                        self.assertEqual(mem.mem[addr//4], data)

    def test_axi2native_b_backpressure_rmw_partial(self):
        # Same with partial writes going through the Read-Modify-Write path.
        writes = [(4*(16 + i), 0x100 + i, 0x1, i) for i in range(5)]
        b_ids, mem = self._axi2native_single_writes(writes,
            w_buffer_depth         = 2,
            with_read_modify_write = True,
            mem_init               = [0xaabbcc00]*32,
            b_ready_delay          = 200)
        self.assertEqual(b_ids, [_id for _, _, _, _id in writes])
        for addr, data, _, _ in writes:
            self.assertEqual(mem.mem[addr//4], 0xaabbcc00 | (data & 0xff))

    def test_axi2native_rmw_w_before_aw(self):
        # A partial W beat arriving before its AW must be merged at the AW address and answered
        # with the AW ID.
        for warmup in [False, True]:
            with self.subTest(warmup=warmup):
                mem_init = [0]*64
                mem_init[0]  = 0xaabbcc11
                mem_init[16] = 0x11223344
                writes = [(0x40, 0x000000dd, 0x1, 7)]
                if warmup:
                    writes = [(0x80, 0x55667788, 0xf, 3)] + writes
                b_ids, mem = self._axi2native_single_writes(writes,
                    with_read_modify_write = True,
                    mem_init               = mem_init,
                    aw_delay               = 40)
                self.assertEqual(b_ids, [_id for _, _, _, _id in writes])
                self.assertEqual(mem.mem[0],  0xaabbcc11)
                self.assertEqual(mem.mem[16], 0x112233dd)
                if warmup:
                    self.assertEqual(mem.mem[32], 0x55667788)

    def test_axi2native_rmw_partial_w_behind_buffered_w(self):
        # A partial W beat queued behind full W beats whose AWs have not been seen yet must not
        # be merged at the address of the first buffered write.
        mem_init = [0]*64
        mem_init[18] = 0x11223344
        writes = [
            (0x40, 0x01010101, 0xf, 1),
            (0x44, 0x02020202, 0xf, 2),
            (0x48, 0x000000dd, 0x1, 3),
        ]
        b_ids, mem = self._axi2native_single_writes(writes,
            with_read_modify_write = True,
            mem_init               = mem_init,
            aw_delay               = 40)
        self.assertEqual(b_ids, [1, 2, 3])
        self.assertEqual(mem.mem[16], 0x01010101)
        self.assertEqual(mem.mem[17], 0x02020202)
        self.assertEqual(mem.mem[18], 0x112233dd)

    def _axi2native_rmw_burst(self, data_width, beats, addr=0x40):
        # Issue one INCR burst on a port converted to 128-bit and return the memory: read-modify-write
        # has to get its read data back in the middle of a burst, with the up-converter gathering.
        class DUT(Module):
            def __init__(self):
                self.axi  = LiteDRAMAXIPort(data_width=data_width, address_width=32, id_width=8)
                self.port = LiteDRAMNativePort("both", 20, data_width)
                self.dram = LiteDRAMNativePort("both", 20, 128)
                self.submodules.converter = LiteDRAMNativePortConverter(self.port, self.dram)
                self.submodules.bridge    = LiteDRAMAXI2Native(self.axi, self.port, with_read_modify_write=True)

        dut      = DUT()
        mem_init = [0x0f0e0d0c_0b0a0908_07060504_03020100 + i*(1 << 124) for i in range(8)]
        mem      = DRAMMemory(128, 32, init=mem_init)
        done     = []

        def generator():
            yield dut.axi.aw.valid.eq(1)
            yield dut.axi.aw.addr.eq(addr)
            yield dut.axi.aw.burst.eq(BURST_INCR)
            yield dut.axi.aw.len.eq(len(beats) - 1)
            yield dut.axi.aw.size.eq(log2_int(data_width//8))
            yield
            while not (yield dut.axi.aw.ready):
                yield
            yield dut.axi.aw.valid.eq(0)
            for i, (data, strb) in enumerate(beats):
                yield dut.axi.w.valid.eq(1)
                yield dut.axi.w.data.eq(data)
                yield dut.axi.w.strb.eq(strb)
                yield dut.axi.w.last.eq(i == len(beats) - 1)
                yield
                while not (yield dut.axi.w.ready):
                    yield
            yield dut.axi.w.valid.eq(0)
            yield dut.axi.b.ready.eq(1)
            yield
            while not (yield dut.axi.b.valid):
                yield
            yield dut.axi.b.ready.eq(0)
            for _ in range(32):
                yield
            done.append(True)

        run_simulation(dut, [
            generator(),
            mem.read_handler(dut.dram),
            mem.write_handler(dut.dram),
            timeout_generator(2000),
        ])
        self.assertTrue(done)
        return mem.mem, mem_init

    def _axi2native_rmw_burst_check(self, data_width, beats, addr=0x40):
        # Expected memory, byte by byte (128-bit words, little endian lanes).
        mem, mem_init = self._axi2native_rmw_burst(data_width, beats, addr)
        expected = bytearray(b"".join(word.to_bytes(16, "little") for word in mem_init))
        expected += bytes(len(mem)*16 - len(expected))
        nbytes = data_width//8
        for i, (data, strb) in enumerate(beats):
            for n in range(nbytes):
                if (strb >> n) & 1:
                    expected[addr + i*nbytes + n] = (data >> 8*n) & 0xff
        self.assertEqual(
            [word.to_bytes(16, "little") for word in mem],
            [bytes(expected[i*16:(i + 1)*16]) for i in range(len(mem))])

    def test_axi2native_rmw_burst_up_converted(self):
        # A partial beat that isn't the last of its burst used to hang: its read stayed in the
        # up-converter, which was waiting for the next beats of a word to gather.
        for data_width, full in [(32, 0xf), (64, 0xff)]:
            data = [0xa0a1a2a3_a4a5a6a7_a8a9aaab_acadaeaf >> (128 - data_width) ^ i for i in range(6)]
            patterns = {
                "all partial"       : [0x1, 0x2, 0x4, 0x8],
                "partial then full" : [0x1, full, full, full],
                "full then partial" : [full, full, full, 0x8],
                "full burst"        : [full, full],
                "across words"      : [0x1, full, 0x2, full, 0x4, 0x8],
            }
            for name, strbs in patterns.items():
                with self.subTest(data_width=data_width, pattern=name):
                    self._axi2native_rmw_burst_check(data_width, list(zip(data, strbs)))

    def test_axi2native_rmw_burst_same_width(self):
        # Reference without up-conversion.
        data = [0xa0a1a2a3_a4a5a6a7_a8a9aaab_acadaeaf ^ i for i in range(4)]
        self._axi2native_rmw_burst_check(128, list(zip(data, [0x1, 0xffff, 0x8000, 0x00f0])))

    # Now let's stress things a bit... :)
    def test_axi2native_random_all(self):
        self._test_axi2native(
            simultaneous_writes_reads=True,
            id_rand_enable  = True,
            len_rand_enable = True,
            aw_valid_random = 50,
            w_ready_random  = 50,
            b_ready_random  = 50,
            w_valid_random  = 50,
            ar_valid_random = 90,
            r_valid_random  = 90,
            r_ready_random  = 90
        )

    # Unsupported (WRAP) burst rejection -----------------------------------------------------------
    def _wrap_reject_dut(self, with_wrap=False, w_buffer_depth=16, r_buffer_depth=16,
        with_read_modify_write=False):
        axi_port  = LiteDRAMAXIPort(data_width=32, address_width=32, id_width=8)
        dram_port = LiteDRAMNativePort("both", 32, 32)
        dut       = LiteDRAMAXI2Native(axi_port, dram_port,
            w_buffer_depth=w_buffer_depth, r_buffer_depth=r_buffer_depth,
            with_read_modify_write=with_read_modify_write, with_wrap=with_wrap)
        mem       = DRAMMemory(32, 1024)
        return axi_port, dram_port, dut, mem

    def _ax_burst(self, ch, addr, _id, burst, length, size=log2_int(32//8)):
        # Drive one AW/AR burst request until accepted.
        yield ch.valid.eq(1)
        yield ch.addr.eq(addr)
        yield ch.burst.eq(burst)
        yield ch.len.eq(length)
        yield ch.size.eq(size)
        yield ch.id.eq(_id)
        yield
        while (yield ch.ready) == 0:
            yield
        yield ch.valid.eq(0)

    def _w_beats(self, axi_port, nbeats, data_base=0):
        for i in range(nbeats):
            yield axi_port.w.valid.eq(1)
            yield axi_port.w.data.eq(data_base + i)
            yield axi_port.w.strb.eq(0xf)
            yield axi_port.w.last.eq(i == nbeats - 1)
            yield
            while (yield axi_port.w.ready) == 0:
                yield
            yield axi_port.w.valid.eq(0)

    def _collect_b(self, axi_port, target, pre_stall=0):
        # Collect B responses until `target` tuples (id, resp) are gathered, optionally holding
        # BREADY low for `pre_stall` cycles first (back-pressure). BREADY is then held high and a
        # response is only recorded once its payload has settled: the response FIFO can assert
        # BVALID one cycle before presenting BID/BRESP, which read as the (0, 0) sentinel meanwhile.
        out = []
        yield axi_port.b.ready.eq(0)
        for _ in range(pre_stall):
            yield
        yield axi_port.b.ready.eq(1)
        while len(out) < target:
            cur_valid = yield axi_port.b.valid
            if cur_valid:
                _id  = yield axi_port.b.id
                resp = yield axi_port.b.resp
                if not ((_id == 0) and (resp == 0)):
                    out.append((_id, resp))
            yield
        return out

    def _collect_r(self, axi_port, target, stall=0):
        # Collect R beats until `target` tuples (id, resp, last, data) are gathered, optionally
        # pausing the receiver (RREADY low) to exercise back-pressure.
        out = []
        yield axi_port.r.ready.eq(0)
        while len(out) < target:
            for _ in range(stall):
                yield
            while (yield axi_port.r.valid) == 0:
                yield
            _id   = yield axi_port.r.id
            resp  = yield axi_port.r.resp
            last  = yield axi_port.r.last
            data  = yield axi_port.r.data
            out.append((_id, resp, last, data))
            yield axi_port.r.ready.eq(1)
            yield
            yield axi_port.r.ready.eq(0)
            yield
        return out

    def test_axi2native_wrap_write_rejected_no_native(self):
        # A rejected 4-beat WRAP write produces no native command/write and gets one SLVERR B.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut()
        native_cmds, native_w = [], []

        def master():
            yield from self._ax_burst(axi_port.aw, 0x10, 5, BURST_WRAP, 3)
            yield from self._w_beats(axi_port, 4, data_base=0x100)
            for _ in range(64):
                yield

        def monitor():
            yield dram_port.cmd.ready.eq(1)
            yield dram_port.wdata.ready.eq(1)
            for _ in range(300):
                if (yield dram_port.cmd.valid):
                    native_cmds.append((yield dram_port.cmd.addr))
                if (yield dram_port.wdata.valid):
                    native_w.append((yield dram_port.wdata.data))
                yield

        def b_collect():
            self.wrap_b = yield from self._collect_b(axi_port, 1)

        run_simulation(dut, [master(), monitor(), b_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(2000)])
        self.assertEqual(native_cmds, [])
        self.assertEqual(native_w, [])
        self.assertEqual(self.wrap_b, [(5, RESP_SLVERR)])
        self.assertEqual(any(x != 0 for x in mem.mem[:16]), False)

    def test_axi2native_wrap_read_rejected_beats_id_last(self):
        # A rejected 4-beat WRAP read returns 4 SLVERR beats, same ID, RLAST on the final beat,
        # and never reaches the native read port.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut()
        native_cmds = []

        def master():
            yield from self._ax_burst(axi_port.ar, 0x20, 9, BURST_WRAP, 3)

        def monitor():
            yield dram_port.cmd.ready.eq(1)
            for _ in range(300):
                if (yield dram_port.cmd.valid):
                    native_cmds.append((yield dram_port.cmd.addr))
                yield

        def r_collect():
            self.wrap_r = yield from self._collect_r(axi_port, 4)

        run_simulation(dut, [master(), monitor(), r_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(2000)])
        self.assertEqual(native_cmds, [])
        self.assertEqual(len(self.wrap_r), 4)
        self.assertEqual([r[0] for r in self.wrap_r], [9]*4)
        self.assertEqual([r[1] for r in self.wrap_r], [RESP_SLVERR]*4)
        self.assertEqual([r[2] for r in self.wrap_r], [0, 0, 0, 1])

    def test_axi2native_wrap_reject_then_legal_read_ordering(self):
        # After a rejected WRAP read (ID 1), a legal INCR read (ID 2) keeps its own data/ID/RLAST
        # and order, even with RREADY pausing between beats.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut()
        for i in range(8):
            mem.mem[0x40//4 + i] = 0xA000 + i

        def master():
            yield from self._ax_burst(axi_port.ar, 0x00, 1, BURST_WRAP, 1)  # 2-beat rejected
            yield from self._ax_burst(axi_port.ar, 0x40, 2, BURST_INCR, 2)  # 3-beat legal

        def r_collect():
            self.wrap_r = yield from self._collect_r(axi_port, 5, stall=3)

        run_simulation(dut, [master(), r_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(2000)])
        received = self.wrap_r
        self.assertEqual([r[0] for r in received[:2]], [1, 1])
        self.assertEqual([r[1] for r in received[:2]], [RESP_SLVERR, RESP_SLVERR])
        self.assertEqual(received[1][2], 1)
        legal = received[2:]
        self.assertEqual([r[0] for r in legal], [2, 2, 2])
        self.assertEqual([r[1] for r in legal], [RESP_OKAY, RESP_OKAY, RESP_OKAY])
        self.assertEqual([r[3] for r in legal], [0xA000, 0xA001, 0xA002])
        self.assertEqual([r[2] for r in legal], [0, 0, 1])

    def test_axi2native_wrap_read_then_legal_read_distinct_ids(self):
        # Rejected WRAP and a legal INCR with different IDs are distinguishable and each complete.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut()
        mem.mem[0x80//4] = 0xBEEF

        def master():
            yield from self._ax_burst(axi_port.ar, 0x80, 20, BURST_INCR, 0)  # legal 1-beat
            yield from self._ax_burst(axi_port.ar, 0x00, 30, BURST_WRAP, 0)  # rejected 1-beat

        def r_collect():
            beats = yield from self._collect_r(axi_port, 2)
            self.by_id = {}
            for _id, resp, last, data in beats:
                self.by_id.setdefault(_id, []).append((resp, last, data))

        run_simulation(dut, [master(), r_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(2000)])
        self.assertEqual(self.by_id[20], [(RESP_OKAY, 1, 0xBEEF)])
        self.assertEqual(self.by_id[30], [(RESP_SLVERR, 1, 2**32 - 1)])

    def test_axi2native_wrap_write_then_legal_write_isolation(self):
        # An unfinished rejected WRAP write must not pollute a following legal write's data or B.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut()

        def master():
            # Rejected 4-beat WRAP at id 3.
            yield from self._ax_burst(axi_port.aw, 0x00, 3, BURST_WRAP, 3)
            yield from self._w_beats(axi_port, 4, data_base=0xDEAD0)
            # Legal 2-beat INCR at id 4, addresses 0x40/0x44.
            yield from self._ax_burst(axi_port.aw, 0x40, 4, BURST_INCR, 1)
            yield from self._w_beats(axi_port, 2, data_base=0xCA00)
            for _ in range(64):
                yield

        def b_collect():
            self.b = yield from self._collect_b(axi_port, 2)

        run_simulation(dut, [master(), b_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(2000)])
        self.assertEqual(self.b, [(3, RESP_SLVERR), (4, RESP_OKAY)])
        # Rejected region untouched; legal write landed with its own data.
        self.assertEqual(any(x != 0 for x in mem.mem[0:0x40//4]), False)
        self.assertEqual(mem.mem[0x40//4], 0xCA00)
        self.assertEqual(mem.mem[0x44//4], 0xCA01)

    def test_axi2native_wrap_reject_with_b_and_r_backpressure(self):
        # Hold BREADY/RREADY low: pending valid responses stay put and later complete correctly.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut()

        def master():
            yield from self._ax_burst(axi_port.aw, 0x00, 7, BURST_WRAP, 0)
            yield from self._w_beats(axi_port, 1)
            yield from self._ax_burst(axi_port.ar, 0x00, 8, BURST_WRAP, 0)
            for _ in range(60):
                yield

        def collect():
            # Stall the B receiver (pre_stall) and the R receiver (stall) before accepting.
            b_resp = yield from self._collect_b(axi_port, 1, pre_stall=40)
            r_beats = yield from self._collect_r(axi_port, 1)
            self.bp_b, self.bp_r = b_resp, r_beats

        run_simulation(dut, [master(), collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(2000)])
        self.assertEqual(self.bp_b, [(7, RESP_SLVERR)])
        self.assertEqual([(x[0], x[1], x[2]) for x in self.bp_r], [(8, RESP_SLVERR, 1)])

    def test_axi2native_wrap_accepted_when_supported(self):
        # With with_wrap=True (default) WRAP bursts are accepted, not rejected: responses OKAY and
        # native commands are issued.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut(with_wrap=True)
        native_cmds = []

        def master():
            yield from self._ax_burst(axi_port.aw, 0x00, 2, BURST_WRAP, 3)
            yield from self._w_beats(axi_port, 4)
            for _ in range(40):
                yield

        def monitor():
            yield dram_port.cmd.ready.eq(1)
            yield dram_port.wdata.ready.eq(1)
            for _ in range(300):
                if (yield dram_port.cmd.valid) and (yield dram_port.cmd.ready):
                    native_cmds.append((yield dram_port.cmd.we))
                yield

        def b_collect():
            self.b = yield from self._collect_b(axi_port, 1)

        run_simulation(dut, [master(), monitor(), b_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(2000)])
        self.assertEqual(len(native_cmds), 4)
        self.assertEqual(self.b, [(2, RESP_OKAY)])

    def test_axi2native_wrap_rejected_with_read_modify_write(self):
        # With Read-Modify-Write enabled, a rejected WRAP write still gets its SLVERR and must not
        # disturb a following legal (partial, RMW) write.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut(with_read_modify_write=True)
        mem.mem[0x40//4] = 0xAABBCC00
        native_cmds = []

        def master():
            # Rejected 4-beat WRAP at id 3.
            yield from self._ax_burst(axi_port.aw, 0x00, 3, BURST_WRAP, 3)
            yield from self._w_beats(axi_port, 4, data_base=0x100)
            # Legal single-beat partial INCR at id 4 (exercises the RMW path).
            yield from self._ax_burst(axi_port.aw, 0x40, 4, BURST_INCR, 0)
            for i in range(1):
                yield axi_port.w.valid.eq(1)
                yield axi_port.w.data.eq(0xDD)
                yield axi_port.w.strb.eq(0x1)
                yield axi_port.w.last.eq(1)
                yield
                while (yield axi_port.w.ready) == 0:
                    yield
                yield axi_port.w.valid.eq(0)
            for _ in range(80):
                yield

        def monitor():
            yield dram_port.cmd.ready.eq(1)
            yield dram_port.wdata.ready.eq(1)
            for _ in range(400):
                if (yield dram_port.cmd.valid) and (yield dram_port.cmd.ready):
                    native_cmds.append((yield dram_port.cmd.we))
                yield

        def b_collect():
            self.b = yield from self._collect_b(axi_port, 2)

        run_simulation(dut, [master(), monitor(), b_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(3000)])
        # The rejected burst produces no native write; the only native write is the legal RMW one.
        self.assertEqual(native_cmds, [1])
        self.assertEqual(self.b, [(3, RESP_SLVERR), (4, RESP_OKAY)])
        # Rejected region untouched; the legal partial write merged via RMW at its own address.
        self.assertEqual(any(x != 0 for x in mem.mem[0:0x40//4]), False)
        self.assertEqual(mem.mem[0x40//4], 0xAABBCCDD)

    def test_axi2native_wrap_write_delayed_w_data(self):
        # AW of a rejected WRAP arrives well before its W data; the FSM must wait for and drain all
        # the data, still return SLVERR, and not corrupt a following legal write.
        axi_port, dram_port, dut, mem = self._wrap_reject_dut()
        native_cmds = []

        def master():
            # Rejected 4-beat WRAP at id 6, with W data delayed by 15 cycles.
            yield from self._ax_burst(axi_port.aw, 0x00, 6, BURST_WRAP, 3)
            for _ in range(15):
                yield
            yield from self._w_beats(axi_port, 4, data_base=0x900)
            # Legal single-beat INCR at id 7.
            yield from self._ax_burst(axi_port.aw, 0x40, 7, BURST_INCR, 0)
            yield from self._w_beats(axi_port, 1, data_base=0x77)
            for _ in range(60):
                yield

        def monitor():
            yield dram_port.cmd.ready.eq(1)
            yield dram_port.wdata.ready.eq(1)
            for _ in range(300):
                if (yield dram_port.cmd.valid) and (yield dram_port.cmd.ready):
                    native_cmds.append((yield dram_port.cmd.we))
                yield

        def b_collect():
            self.b = yield from self._collect_b(axi_port, 2)

        run_simulation(dut, [master(), monitor(), b_collect(),
                             mem.read_handler(dram_port), mem.write_handler(dram_port),
                             timeout_generator(3000)])
        # The rejected burst reaches the native port with no write command.
        self.assertEqual(native_cmds, [1])
        self.assertEqual(self.b, [(6, RESP_SLVERR), (7, RESP_OKAY)])
        self.assertEqual(any(x != 0 for x in mem.mem[0:0x40//4]), False)
        self.assertEqual(mem.mem[0x40//4], 0x77)
