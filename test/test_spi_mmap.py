#
# This file is part of LiteSPI
#
# Copyright (c) 2020 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litespi.core.mmap import LiteSPIMMAP
from litespi.common import *
from litespi.opcodes import SpiNorFlashOpCodes as Codes
from litespi.spi_nor_flash_module import SpiNorFlashModule
from litespi.ids import SpiNorFlashManufacturerIDs


class TestSPIMMAP(unittest.TestCase):
    class DummyChip(SpiNorFlashModule):

        manufacturer_id = SpiNorFlashManufacturerIDs.NONJEDEC
        device_id = 0x0204
        name = "dummychip1"

        total_size  =    2097152   # bytes
        page_size   =        256   # bytes
        total_pages =       8192

        supported_opcodes = [
            Codes.READ_1_1_1,
            Codes.PP_1_1_1
        ]
        dummy_bits = 8

    class WideProgramDummyChip(DummyChip):
        supported_opcodes = [
            Codes.READ_1_1_1,
            Codes.PP_1_1_1,
            Codes.PP_1_1_4,
            Codes.PP_1_4_4,
        ]

    class WideReadDummyChip(DummyChip):
        supported_opcodes = [
            Codes.READ_1_1_1,
            Codes.READ_1_1_1_FAST,
            Codes.READ_1_1_4,
            Codes.READ_1_4_4,
            Codes.READ_1_1_8,
            Codes.PP_1_1_1,
        ]

    class FourByteAddressDummyChip(DummyChip):
        supported_opcodes = [
            Codes.READ_1_1_1,
            Codes.READ_1_1_1_4B,
            Codes.PP_1_1_1,
            Codes.PP_1_1_1_4B,
        ]

    @staticmethod
    def _record_spi_transfers(dut, transfers, transfer_count=None, cycles=256, read_data=0):
        yield dut.sink.valid.eq(0)
        yield dut.source.ready.eq(1)

        for _ in range(cycles):
            if (yield dut.source.valid):
                transfer = {
                    "data"  : (yield dut.source.data),
                    "len"   : (yield dut.source.len),
                    "width" : (yield dut.source.width),
                    "mask"  : (yield dut.source.mask),
                }
                transfers.append(transfer)
                yield
                if transfer["len"] == 32 and transfer["mask"] == 0:
                    yield dut.sink.data.eq(read_data)
                yield dut.sink.valid.eq(1)
                yield
                yield dut.sink.valid.eq(0)
                if transfer_count is not None and len(transfers) >= transfer_count:
                    break
            else:
                yield

        yield dut.sink.valid.eq(0)

    @staticmethod
    def _write_with_timeout(dut, addr, data, sel=0xf, cycles=64):
        acked = []

        def generator():
            yield dut.bus.adr.eq(addr)
            yield dut.bus.dat_w.eq(data)
            yield dut.bus.sel.eq(sel)
            yield dut.bus.we.eq(1)
            yield dut.bus.cyc.eq(1)
            yield dut.bus.stb.eq(1)
            yield

            for _ in range(cycles):
                if (yield dut.bus.ack):
                    acked.append(True)
                    break
                yield

            yield dut.bus.cyc.eq(0)
            yield dut.bus.stb.eq(0)
            yield dut.bus.we.eq(0)

        return acked, generator()

    def test_spi_mmap_core_syntax(self):
        spi_mmap = LiteSPIMMAP(flash=self.DummyChip(Codes.READ_1_1_1, []))
        spi_write_mmap = LiteSPIMMAP(flash=self.DummyChip(Codes.READ_1_1_1, [], program_cmd=Codes.PP_1_1_1), with_write=True)

    def test_spi_mmap_write_test(self):
        opcode = Codes.PP_1_1_1
        dut = LiteSPIMMAP(flash=self.DummyChip(Codes.READ_1_1_1, [], program_cmd=opcode), with_write=True, endianness="little")

        def wb_gen(dut, addr, data):
            dut.done = 0

            yield from dut.bus.write(addr, data)

            dut.done = 1

        def phy_gen(dut, addr, data):
            dut.addr_ok = 0
            dut.opcode_ok = 0
            dut.cmd_ok = 0
            dut.data_ok = 0
            yield dut.sink.valid.eq(0)
            yield dut.source.ready.eq(1)

            while (yield dut.source.valid) == 0:
                yield


            # WRITE CMD
            if (yield dut.source.data) == opcode.code: # cmd ok
                dut.opcode_ok = 1

            yield
            yield dut.sink.valid.eq(1)
            while (yield dut.source.valid) == 0:
                yield
            yield dut.sink.valid.eq(0)

            # WRITE ADDR
            if (yield dut.source.data) == (addr<<2): # address cmd
                dut.addr_ok = 1

            yield
            yield dut.sink.valid.eq(1)
            while (yield dut.source.valid) == 0:
                yield
            yield dut.sink.valid.eq(0)

            # WRITE DATA
            if (yield dut.source.data) == (data): # data ok
                dut.data_ok = 1

            yield
            yield dut.sink.valid.eq(1)
            yield
        addr = 0xcafe
        data = 0xdeadbeef

        run_simulation(dut, [wb_gen(dut, addr, data), phy_gen(dut, addr, data)])
        self.assertEqual(dut.done, 1)
        self.assertEqual(dut.addr_ok, 1)
        self.assertEqual(dut.opcode_ok, 1)
        self.assertEqual(dut.data_ok, 1)

    def test_spi_mmap_program_opcode_widths(self):
        opcode = Codes.PP_1_4_4
        dut = LiteSPIMMAP(
            flash      = self.WideProgramDummyChip(Codes.READ_1_1_1, [], program_cmd=opcode),
            with_write = True,
            endianness = "little",
        )
        addr      = 0xcafe
        data      = 0xdeadbeef
        transfers = []

        def wb_gen():
            yield from dut.bus.write(addr, data, sel=0b0001)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=3),
        ])

        self.assertEqual(transfers, [
            {"data" : opcode.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : addr << 2,   "len" : 24, "width" : 4, "mask" : 0b1111},
            {"data" : data,        "len" : 8,  "width" : 4, "mask" : 0b1111},
        ])

    def test_spi_mmap_csr_disabled_write_acks_without_spi_transfer(self):
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(Codes.READ_1_1_1, [], program_cmd=Codes.PP_1_1_1),
            with_write = "csr",
            endianness = "little",
        )
        transfers = []
        acked, wb_gen = self._write_with_timeout(dut, addr=0xcafe, data=0xdeadbeef)

        run_simulation(dut, [
            wb_gen,
            self._record_spi_transfers(dut, transfers, cycles=64),
        ])

        self.assertEqual(acked, [True])
        self.assertEqual(transfers, [])

    def test_spi_mmap_read_only_write_returns_error(self):
        dut       = LiteSPIMMAP(flash=self.DummyChip(Codes.READ_1_1_1, []))
        transfers = []
        result    = {}

        def wb_gen():
            yield dut.bus.adr.eq(0xcafe)
            yield dut.bus.we.eq(1)
            yield dut.bus.cyc.eq(1)
            yield dut.bus.stb.eq(1)
            yield
            for _ in range(64):
                if (yield dut.bus.err) or (yield dut.bus.ack):
                    result["err"] = (yield dut.bus.err)
                    result["ack"] = (yield dut.bus.ack)
                    break
                yield
            yield dut.bus.cyc.eq(0)
            yield dut.bus.stb.eq(0)
            yield dut.bus.we.eq(0)
            yield
            # The next read still works.
            yield from dut.bus.read(0x10)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=3, cycles=256),
        ])

        self.assertEqual(result, {"err" : 1, "ack" : 0})
        self.assertEqual([t["data"] for t in transfers], [Codes.READ_1_1_1.code, 0x10 << 2, 0])

    def test_spi_mmap_write_sel_skips_unselected_bytes(self):
        opcode = Codes.PP_1_1_1
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(Codes.READ_1_1_1, [], program_cmd=opcode),
            with_write = True,
            endianness = "little",
        )
        addr      = 0xcafe
        data      = 0xaabbccdd
        transfers = []

        def wb_gen():
            yield from dut.bus.write(addr, data, sel=0b1010)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=6),
        ])

        self.assertEqual(transfers, [
            {"data" : opcode.code,       "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : (addr << 2) | 1,   "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : data >> 8,         "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : opcode.code,       "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : (addr << 2) | 3,   "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : data >> 24,        "len" : 8,  "width" : 1, "mask" : 0b0001},
        ])

    def test_spi_mmap_read_after_csr_write_disable_starts_new_burst(self):
        read_opcode  = Codes.READ_1_1_1
        write_opcode = Codes.PP_1_1_1
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(read_opcode, [], program_cmd=write_opcode),
            with_write = "csr",
            endianness = "little",
        )
        addr      = 0xcafe
        data      = 0x44332211
        transfers = []

        def wb_gen():
            yield dut.write_config.fields.write_enable.eq(1)
            yield
            yield from dut.bus.write(addr, data)
            yield dut.write_config.fields.write_enable.eq(0)
            yield
            yield from dut.bus.read(addr + 1)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=12, cycles=512),
        ])

        # Flash write ("csr"): WREN before the program command, WIP polled (RDSR, status 0 here)
        # before the next command.
        self.assertEqual(transfers, [
            {"data" : Codes.WREN.code,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : write_opcode.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : addr << 2,         "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : data,              "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : data >> 8,         "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : data >> 16,        "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : data >> 24,        "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : Codes.RDSR.code,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : 0,                 "len" : 8,  "width" : 1, "mask" : 0b0000},
            {"data" : read_opcode.code,  "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : (addr + 1) << 2,   "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : 0,                 "len" : 32, "width" : 1, "mask" : 0b0000},
        ])

    def test_spi_mmap_sequential_write_continues_data_burst_then_read_restarts(self):
        read_opcode  = Codes.READ_1_1_1
        write_opcode = Codes.PP_1_1_1
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(read_opcode, [], program_cmd=write_opcode),
            with_write = True,
            endianness = "little",
        )
        addr       = 0xcafe
        first_data = 0x44332211
        next_data  = 0x88776655
        transfers  = []

        def wb_gen():
            yield from dut.bus.write(addr, first_data)
            yield from dut.bus.write(addr + 1, next_data)
            yield from dut.bus.read(addr + 2)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=13, cycles=768),
        ])

        self.assertEqual(transfers, [
            {"data" : write_opcode.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : addr << 2,         "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : first_data,        "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : first_data >> 8,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : first_data >> 16,  "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : first_data >> 24,  "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : next_data,         "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : next_data >> 8,    "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : next_data >> 16,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : next_data >> 24,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : read_opcode.code,  "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : (addr + 2) << 2,   "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : 0,                 "len" : 32, "width" : 1, "mask" : 0b0000},
        ])

    def test_spi_mmap_csr_write_polls_wip_at_burst_timeout(self):
        # Flash write ("csr") followed by no access: WIP is polled once the burst times out.
        write_opcode = Codes.PP_1_1_1
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(Codes.READ_1_1_1, [], program_cmd=write_opcode),
            with_write = "csr",
            endianness = "little",
        )
        addr      = 0x100
        data      = 0x44332211
        transfers = []

        def wb_gen():
            yield dut.write_config.fields.write_enable.eq(1)
            yield
            yield from dut.bus.write(addr, data)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=9, cycles=1024),
        ])

        self.assertEqual([t["data"] for t in transfers], [
            Codes.WREN.code, write_opcode.code, addr << 2,
            data, data >> 8, data >> 16, data >> 24,
            Codes.RDSR.code, 0,
        ])

    def test_spi_mmap_write_restarts_at_page_boundary(self):
        write_opcode = Codes.PP_1_1_1
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(Codes.READ_1_1_1, [], program_cmd=write_opcode),
            with_write = "csr",
            endianness = "little",
        )
        page_words = self.DummyChip.page_size // 4
        addr       = 0x1000 + page_words - 1
        first_data = 0x44332211
        next_data  = 0x88776655
        transfers  = []

        def wb_gen():
            yield dut.write_config.fields.write_enable.eq(1)
            yield
            yield from dut.bus.write(addr, first_data)
            yield from dut.bus.write(addr + 1, next_data)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=16, cycles=768),
        ])

        self.assertEqual(transfers, [
            {"data" : Codes.WREN.code,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : write_opcode.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : addr << 2,         "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : first_data,        "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : first_data >> 8,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : first_data >> 16,  "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : first_data >> 24,  "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : Codes.RDSR.code,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : 0,                 "len" : 8,  "width" : 1, "mask" : 0b0000},
            {"data" : Codes.WREN.code,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : write_opcode.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : (addr + 1) << 2,   "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : next_data,         "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : next_data >> 8,    "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : next_data >> 16,   "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : next_data >> 24,   "len" : 8,  "width" : 1, "mask" : 0b0001},
        ])

    def test_spi_mmap_read_test(self):
        opcode = Codes.READ_1_1_1
        dut = LiteSPIMMAP(flash=self.DummyChip(opcode, []))

        def wb_gen(dut, addr, data):
            dut.data_ok = 0

            dat = yield from dut.bus.read(addr)

            if dat == data:
                dut.data_ok = 1

        def phy_gen(dut, addr, data):
            dut.addr_ok = 0
            dut.opcode_ok = 0
            dut.cmd_ok = 0
            dut.no_dummy = 0
            yield dut.sink.valid.eq(0)
            yield dut.source.ready.eq(1)

            while (yield dut.source.valid) == 0:
                yield


            # READ CMD
            if (yield dut.source.data) == opcode.code: # cmd ok
                dut.opcode_ok = 1

            yield
            yield dut.sink.valid.eq(1)
            while (yield dut.source.valid) == 0:
                yield
            yield dut.sink.valid.eq(0)

            # READ ADDR
            if (yield dut.source.data) == (addr<<2): # address cmd
                dut.addr_ok = 1

            yield
            yield dut.sink.valid.eq(1)
            while (yield dut.source.valid) == 0:
                yield
            yield dut.sink.valid.eq(0)

            # NO DUMMY, mask should be 0 cause we attept to read data
            if (yield dut.source.mask) == 0:
                dut.no_dummy = 1

            # SEND DATA
            yield dut.source.ready.eq(0)
            yield
            yield dut.sink.data.eq(data)
            yield dut.sink.valid.eq(1)

            while (yield dut.sink.ready) == 0:
                yield

            yield
            yield dut.sink.valid.eq(0)
            yield
        addr = 0xcafe
        data = 0xdeadbeef

        run_simulation(dut, [wb_gen(dut, addr, data), phy_gen(dut, addr, data)])
        self.assertEqual(dut.data_ok, 1)
        self.assertEqual(dut.addr_ok, 1)
        self.assertEqual(dut.opcode_ok, 1)
        self.assertEqual(dut.no_dummy, 1)

    def test_spi_mmap_fast_read_dummy_cycles(self):
        cases = [
            (Codes.READ_1_1_1_FAST, 1, 1, 1, 8),
            (Codes.READ_1_1_4,      1, 1, 4, 8),
            (Codes.READ_1_4_4,      1, 4, 4, 32),
            (Codes.READ_1_1_8,      1, 1, 8, 8),
        ]

        for opcode, cmd_width, addr_width, data_width, dummy_bits in cases:
            with self.subTest(opcode=opcode.desc):
                dut = LiteSPIMMAP(flash=self.WideReadDummyChip(opcode, []))
                addr      = 0xcafe
                transfers = []

                def wb_gen():
                    yield from dut.bus.read(addr)

                run_simulation(dut, [
                    wb_gen(),
                    self._record_spi_transfers(dut, transfers, transfer_count=4),
                ])

                self.assertEqual(transfers, [
                    {"data" : opcode.code, "len" : 8,          "width" : cmd_width,  "mask" : (1 << cmd_width) - 1},
                    {"data" : addr << 2,   "len" : 24,         "width" : addr_width, "mask" : (1 << addr_width) - 1},
                    {"data" : 0xdead,      "len" : dummy_bits, "width" : addr_width, "mask" : 0b0000},
                    {"data" : 0,           "len" : 32,         "width" : data_width, "mask" : 0b0000},
                ])

    def test_spi_mmap_dummy_bits_above_transfer_length(self):
        # mmap_dummy_bits is 8-bit, the transfer length 6-bit: limit to whole cycles, no modulo.
        for opcode, addr_width, dummy_bits, dummy_len in [
            (Codes.READ_1_1_1_FAST, 1,  80, 63),
            (Codes.READ_1_1_1_FAST, 1,  64, 63),
            (Codes.READ_1_4_4,      4, 255, 60),
            (Codes.READ_1_4_4,      4,  40, 40),
        ]:
            with self.subTest(opcode=opcode.desc, dummy_bits=dummy_bits):
                dut       = LiteSPIMMAP(flash=self.WideReadDummyChip(opcode, []))
                transfers = []

                def wb_gen():
                    yield dut.dummy_bits.storage.eq(dummy_bits)
                    yield
                    yield from dut.bus.read(0xcafe)

                run_simulation(dut, [
                    wb_gen(),
                    self._record_spi_transfers(dut, transfers, transfer_count=4),
                ])

                self.assertEqual(transfers[2], {"data" : 0xdead, "len" : dummy_len, "width" : addr_width, "mask" : 0b0000})

    def test_spi_mmap_default_dummy_bits_above_transfer_length(self):
        class LongDummyChip(self.WideReadDummyChip):
            dummy_bits = 64
        with self.assertRaises(ValueError):
            LiteSPIMMAP(flash=LongDummyChip(Codes.READ_1_1_1_FAST, []))

    def test_spi_mmap_4byte_address_phases(self):
        addr = 0x12345678

        read_dut = LiteSPIMMAP(
            flash = self.FourByteAddressDummyChip(Codes.READ_1_1_1_4B, []),
        )
        read_transfers = []

        def read_wb_gen():
            yield from read_dut.bus.read(addr)

        run_simulation(read_dut, [
            read_wb_gen(),
            self._record_spi_transfers(read_dut, read_transfers, transfer_count=3),
        ])

        self.assertEqual(read_transfers, [
            {"data" : Codes.READ_1_1_1_4B.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : addr << 2,                "len" : 32, "width" : 1, "mask" : 0b0001},
            {"data" : 0,                        "len" : 32, "width" : 1, "mask" : 0b0000},
        ])

        write_dut = LiteSPIMMAP(
            flash      = self.FourByteAddressDummyChip(
                Codes.READ_1_1_1_4B, [],
                program_cmd = Codes.PP_1_1_1_4B,
            ),
            with_write = True,
            endianness = "little",
        )
        write_transfers = []
        data            = 0xdeadbeef

        def write_wb_gen():
            yield from write_dut.bus.write(addr, data, sel=0b0001)

        run_simulation(write_dut, [
            write_wb_gen(),
            self._record_spi_transfers(write_dut, write_transfers, transfer_count=3),
        ])

        self.assertEqual(write_transfers, [
            {"data" : Codes.PP_1_1_1_4B.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : addr << 2,              "len" : 32, "width" : 1, "mask" : 0b0001},
            {"data" : data,                   "len" : 8,  "width" : 1, "mask" : 0b0001},
        ])

    def test_spi_mmap_big_endian_write_matches_read_byte_order(self):
        opcode = Codes.PP_1_1_1
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(Codes.READ_1_1_1, [], program_cmd=opcode),
            with_write = True,
            endianness = "big",
        )
        addr      = 0xcafe
        data      = 0x11223344
        transfers = []

        def wb_gen():
            # Big endian: sel[3]/dat_w[31:24] is the lowest flash address (as dat_r on reads).
            yield from dut.bus.write(addr, data, sel=0b1101)

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(dut, transfers, transfer_count=7),
        ])

        self.assertEqual([(t["data"] & 0xff) if t["len"] == 8 else t["data"] for t in transfers], [
            opcode.code, (addr << 2) | 0, 0x11, 0x22,
            opcode.code, (addr << 2) | 3, 0x44,
        ])

    def test_spi_mmap_little_endian_read_reverses_bytes(self):
        dut = LiteSPIMMAP(
            flash      = self.DummyChip(Codes.READ_1_1_1, []),
            endianness = "little",
        )
        addr        = 0xcafe
        read_values = []
        transfers   = []

        def wb_gen():
            read_values.append((yield from dut.bus.read(addr)))

        run_simulation(dut, [
            wb_gen(),
            self._record_spi_transfers(
                dut,
                transfers,
                transfer_count = 3,
                read_data      = 0x11223344,
            ),
        ])

        self.assertEqual(read_values, [0x44332211])
        self.assertEqual(transfers, [
            {"data" : Codes.READ_1_1_1.code, "len" : 8,  "width" : 1, "mask" : 0b0001},
            {"data" : addr << 2,             "len" : 24, "width" : 1, "mask" : 0b0001},
            {"data" : 0,                     "len" : 32, "width" : 1, "mask" : 0b0000},
        ])


class TestSPIMMAPWindows(unittest.TestCase):
    class SmallChip(SpiNorFlashModule):
        manufacturer_id = SpiNorFlashManufacturerIDs.NONJEDEC
        device_id       = 0x0204
        name            = "small-window-chip"

        total_size  =    64   # bytes
        page_size   =    16   # bytes
        total_pages =     4

        supported_opcodes = [
            Codes.READ_1_1_1,
            Codes.PP_1_1_1,
        ]
        dummy_bits = 0

    @staticmethod
    def _simulate_reads(mmap, reads, devices):
        """Run bus reads against a small per-CS SPI device model.

        ``reads`` is a list of ``(word_address, idle_cycles)``.  The model streams one 32-bit
        word for each data phase from the memory of the device whose CS is actually asserted.
        """
        results    = []
        events     = []
        cs_errors  = []
        cs_at_done = []
        addr_by_cs = {cs: 0 for cs in devices}
        zero_gap   = True
        finished   = [False]

        def wb_gen():
            for address, idle in reads:
                yield mmap.bus.adr.eq(address)
                yield mmap.bus.we.eq(0)
                yield mmap.bus.cyc.eq(1)
                yield mmap.bus.stb.eq(1)
                yield
                for _ in range(1024):
                    ack = yield mmap.bus.ack
                    err = yield mmap.bus.err
                    if ack or err:
                        break
                    yield
                results.append({
                    "address" : address,
                    "data"    : (yield mmap.bus.dat_r),
                    "ack"     : ack,
                    "err"     : err,
                })
                cs_at_done.append((yield mmap.cs))
                yield mmap.bus.cyc.eq(0)
                yield mmap.bus.stb.eq(0)
                for _ in range(idle):
                    yield
            finished[0] = True

        def phy_gen():
            nonlocal zero_gap
            yield mmap.source.ready.eq(1)
            yield mmap.sink.valid.eq(0)
            while not finished[0]:
                cs = yield mmap.cs
                if cs == 0:
                    zero_gap = True
                elif cs & (cs - 1):
                    cs_errors.append(cs)
                if (yield mmap.source.valid) and (yield mmap.source.ready):
                    data  = yield mmap.source.data
                    bits  = yield mmap.source.len
                    width = yield mmap.source.width
                    mask  = yield mmap.source.mask
                    events.append({
                        "cs"    : cs,
                        "data"  : data,
                        "len"   : bits,
                        "width" : width,
                        "mask"  : mask,
                        "gap"   : zero_gap,
                    })
                    zero_gap = False

                    response = 0
                    if mask and bits in (8,):
                        addr_by_cs[cs] = 0
                    elif mask and bits in (24, 32):
                        addr_by_cs[cs] = data
                    elif not mask and bits == 32:
                        local = addr_by_cs[cs] // 4
                        response = devices[cs]["mem"][local] \
                            if 0 <= local < len(devices[cs]["mem"]) else 0xdeadbeef
                        addr_by_cs[cs] += 4

                    yield
                    yield mmap.sink.data.eq(response)
                    yield mmap.sink.valid.eq(1)
                    for _ in range(16):
                        if (yield mmap.sink.ready):
                            break
                        yield
                    yield
                    yield mmap.sink.valid.eq(0)
                else:
                    yield

        run_simulation(mmap, [wb_gen(), phy_gen()])
        return results, events, cs_errors, cs_at_done

    @staticmethod
    def _memory(base, count, last=None, first=None):
        mem = [base + i for i in range(count)]
        if last is not None:
            mem[-1] = last
        if first is not None:
            mem[0] = first
        return mem

    def test_spi_mmap_adjacent_windows_boundary_and_continuation(self):
        chip_a = self.SmallChip(Codes.READ_1_1_1, [])
        chip_b = self.SmallChip(Codes.READ_1_1_1, [])
        dut = LiteSPIMMAP(flash=[chip_a, chip_b], with_csr=False, cs_width=2)

        mem_a = self._memory(0xA0000000, 16, last=0xA5A5A5A5)
        mem_b = self._memory(0xB0000000, 16, first=0x5A5A5A5A)
        devices = {
            0b01 : {"mem" : mem_a},
            0b10 : {"mem" : mem_b},
        }

        # Start before the last word of A, pause the bus around the boundary, then read into B.
        results, events, cs_errors, cs_at_done = self._simulate_reads(dut, [
            (13, 6),  # A: starts the burst.
            (14, 2),  # A: continues the burst (no opcode/address).
            (15, 8),  # A: last word, then a pause before the other window.
            (16, 3),  # B: first word, new opcode/address on the other CS.
            (17, 0),  # B: continues its own burst.
        ], devices)

        self.assertEqual([r["err"] for r in results], [0]*5)
        self.assertEqual([r["ack"] for r in results], [1]*5)
        self.assertEqual([r["data"] for r in results], [mem_a[13], mem_a[14], mem_a[15], mem_b[0], mem_b[1]])
        self.assertEqual(cs_errors, [])
        self.assertEqual(cs_at_done, [0b01, 0b01, 0b01, 0b10, 0b10])

        self.assertEqual([e["cs"] for e in events],
            [0b01]*5 + [0b10]*4)
        self.assertEqual([(e["len"], e["mask"]) for e in events], [
            (8, 0b0001), (24, 0b0001), (32, 0b0000),
            (32, 0b0000), (32, 0b0000),
            (8, 0b0001), (24, 0b0001), (32, 0b0000), (32, 0b0000),
        ])
        self.assertEqual(events[0]["data"], Codes.READ_1_1_1.code)
        self.assertEqual(events[1]["data"], 13 << 2)
        self.assertEqual(events[5]["data"], Codes.READ_1_1_1.code)
        self.assertEqual(events[6]["data"], 0)

        # Same-window continuations skip opcode/address and keep CS low; the window boundary
        # releases CS for at least one cycle and starts a complete command on the other flash.
        self.assertFalse(events[2]["gap"])
        self.assertFalse(events[3]["gap"])
        self.assertFalse(events[4]["gap"])
        self.assertTrue(events[5]["gap"])
        self.assertFalse(events[7]["gap"])
        self.assertFalse(events[8]["gap"])

    def test_spi_mmap_unmapped_gap_does_not_continue_previous_flash(self):
        chip_a = self.SmallChip(Codes.READ_1_1_1, [])
        chip_b = self.SmallChip(Codes.READ_1_1_1, [])
        dut = LiteSPIMMAP(with_csr=False, cs_width=2, flash=chip_a, windows=[
            {"flash" : chip_a, "base" : 0,   "size" : 64, "cs" : 0b01},
            {"flash" : chip_b, "base" : 128, "size" : 64, "cs" : 0b10},
        ])

        mem_a = self._memory(0xA0000000, 16, last=0xA5A5A5A5)
        mem_b = self._memory(0xB0000000, 16, first=0x5A5A5A5A)
        devices = {
            0b01 : {"mem" : mem_a},
            0b10 : {"mem" : mem_b},
        }

        # Word 15 is the last mapped word of A, words 16..31 are the gap, word 32 is B[0].
        results, events, cs_errors, cs_at_done = self._simulate_reads(dut, [
            (15, 0),
            (16, 0),
            (31, 0),
            (32, 0),
        ], devices)

        self.assertEqual(results[0]["data"], mem_a[15])
        self.assertEqual((results[1]["ack"], results[1]["err"]), (0, 1))
        self.assertEqual((results[2]["ack"], results[2]["err"]), (0, 1))
        self.assertEqual(results[3]["data"], mem_b[0])
        self.assertEqual(cs_at_done[1], 0)
        self.assertEqual(cs_at_done[2], 0)
        self.assertEqual(cs_errors, [])

        # The gap accesses must not turn into data phases of A: only A's read and B's read reach
        # the serial side, each as an opcode/address/data triplet.
        self.assertEqual(len(events), 6)
        self.assertEqual([e["cs"] for e in events], [0b01, 0b01, 0b01, 0b10, 0b10, 0b10])
        self.assertEqual(events[1]["data"], 15 << 2)
        self.assertEqual(events[4]["data"], 0)
        self.assertTrue(events[3]["gap"])

    def test_spi_mmap_leaving_second_window_uses_current_window(self):
        chip_a = self.SmallChip(Codes.READ_1_1_1, [])
        chip_b = self.SmallChip(Codes.READ_1_1_1, [])
        dut = LiteSPIMMAP(flash=[chip_a, chip_b], with_csr=False, cs_width=2)

        mem_a = self._memory(0xA0000000, 16, last=0xA5A5A5A5)
        mem_b = self._memory(0xB0000000, 16, first=0x5A5A5A5A)
        devices = {
            0b01 : {"mem" : mem_a},
            0b10 : {"mem" : mem_b},
        }

        # Leave B towards A, then jump back into the middle of B, then to the start of A.  Every
        # access is non-contiguous, so its CS and local address must follow its own window.
        results, events, cs_errors, cs_at_done = self._simulate_reads(dut, [
            (31, 2),
            (3,  2),
            (20, 2),
            (0,  0),
        ], devices)

        self.assertEqual([r["err"] for r in results], [0]*4)
        self.assertEqual([r["data"] for r in results], [mem_b[15], mem_a[3], mem_b[4], mem_a[0]])
        self.assertEqual(cs_at_done, [0b10, 0b01, 0b10, 0b01])
        self.assertEqual(cs_errors, [])

        self.assertEqual([e["cs"] for e in events],
            [0b10]*3 + [0b01]*3 + [0b10]*3 + [0b01]*3)
        self.assertEqual([events[i]["data"] for i in (1, 4, 7, 10)],
            [15 << 2, 3 << 2, 4 << 2, 0])
        for i in (3, 6, 9):
            self.assertTrue(events[i]["gap"])
