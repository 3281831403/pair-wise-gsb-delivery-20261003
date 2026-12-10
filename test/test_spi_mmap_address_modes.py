#
# This file is part of LiteSPI
#
# Copyright (c) 2026 LiteSPI contributors
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *
from migen.sim import run_simulation

from litespi.core.mmap import AddressMode, LiteSPIMMAP, normalize_address_modes
from litespi.ids import SpiNorFlashManufacturerIDs
from litespi.opcodes import SpiNorFlashOpCodes as Codes
from litespi.spi_nor_flash_module import SpiNorFlashModule


class DualModeChip(SpiNorFlashModule):
    manufacturer_id = SpiNorFlashManufacturerIDs.NONJEDEC
    device_id        = 0xDA1A
    name             = "dual-address-mode-chip"

    total_size  = 32 * 1024 * 1024
    page_size   = 256
    total_pages = 128 * 1024

    supported_opcodes = [
        Codes.READ_1_1_1,
        Codes.READ_1_1_1_4B,
        Codes.EN4B,
        Codes.EX4B,
        Codes.PP_1_1_1,
    ]
    dummy_bits = 0


def _simple_modes():
    return (
        AddressMode(
            name="low-24", addr_bits=24, read_opcode=Codes.READ_1_1_1,
            cmd_width=1, addr_width=1, data_width=1,
            start_address=0, end_address=1 << 24,
            switch_opcode=None, switch_width=1,
        ),
        AddressMode(
            name="high-32", addr_bits=32, read_opcode=Codes.READ_1_1_1_4B,
            cmd_width=1, addr_width=1, data_width=1,
            start_address=1 << 24, end_address=1 << 32,
            switch_opcode=None, switch_width=1,
        ),
    )


def _stateful_modes():
    return (
        AddressMode(
            name="low-24", addr_bits=24, read_opcode=Codes.READ_1_1_1,
            cmd_width=1, addr_width=1, data_width=1,
            start_address=0, end_address=1 << 24,
            switch_opcode=Codes.EX4B, switch_width=1,
        ),
        AddressMode(
            name="high-32", addr_bits=32, read_opcode=Codes.READ_1_1_1,
            cmd_width=1, addr_width=1, data_width=1,
            start_address=1 << 24, end_address=1 << 32,
            switch_opcode=Codes.EN4B, switch_width=1,
        ),
    )


def _spi_responder(dut, transfers, expected_transfers, data_by_word=None, cycles=None):
    yield dut.source.ready.eq(1)
    next_word = None
    cycle = 0

    for _ in range(4096):
        if (yield dut.source.valid):
            transfer = {
                "cycle": cycle,
                "data":  (yield dut.source.data),
                "len":   (yield dut.source.len),
                "width": (yield dut.source.width),
                "mask":  (yield dut.source.mask),
            }
            transfers.append(transfer)
            if cycles is not None:
                cycles.append(cycle)

            if transfer["len"] in (24, 32) and transfer["mask"] != 0:
                next_word = transfer["data"] >> 2

            yield
            if transfer["len"] == 32 and transfer["mask"] == 0:
                word = next_word if next_word is not None else 0
                value = data_by_word.get(word, 0xFFFFFFFF) if data_by_word else 0
                yield dut.sink.data.eq(value)
                if next_word is not None:
                    next_word += 1

            yield dut.sink.valid.eq(1)
            yield
            yield dut.sink.valid.eq(0)

            if len(transfers) >= expected_transfers:
                return
        else:
            yield
        cycle += 1


def _read_sequence(dut, addresses, results):
    for address in addresses:
        results.append((yield from dut.bus.read(address)))


def _stalling_spi_responder(dut, transfers, expected_transfers, data_by_word, stall_cycles=8):
    yield dut.source.ready.eq(0)
    next_word = None
    stall_left = None
    cycle = 0

    for _ in range(4096):
        source_valid = (yield dut.source.valid)
        if source_valid and stall_left is None:
            stall_left = stall_cycles

        if stall_left is not None and stall_left > 0:
            stall_left -= 1
            yield
            cycle += 1
            if stall_left == 0:
                yield dut.source.ready.eq(1)
            continue

        if source_valid:
            transfer = {
                "cycle": cycle,
                "data":  (yield dut.source.data),
                "len":   (yield dut.source.len),
                "width": (yield dut.source.width),
                "mask":  (yield dut.source.mask),
            }
            transfers.append(transfer)

            if transfer["len"] in (24, 32) and transfer["mask"] != 0:
                next_word = transfer["data"] >> 2

            yield
            if transfer["len"] == 32 and transfer["mask"] == 0:
                word = next_word if next_word is not None else 0
                value = data_by_word.get(word, 0xFFFFFFFF) if data_by_word else 0
                yield dut.sink.data.eq(value)
                if next_word is not None:
                    next_word += 1

            yield dut.sink.valid.eq(1)
            yield
            yield dut.sink.valid.eq(0)

            if len(transfers) >= expected_transfers:
                return
        else:
            yield
        cycle += 1


def _fields(transfers):
    return [
        {key: transfer[key] for key in ("data", "len", "width", "mask")}
        for transfer in transfers
    ]


class TestSPIMMAPAddressModes(unittest.TestCase):
    def test_normalizes_attribute_and_dictionary_modes(self):
        class AttributeChip(DualModeChip):
            address_mode_boundary = 1 << 24
            address_modes = [
                {"name": "low", "addr_bits": 24, "read_opcode": Codes.READ_1_1_1},
                {"name": "high", "addr_bits": 32, "read_opcode": Codes.READ_1_1_1_4B},
            ]

        modes = normalize_address_modes(AttributeChip(Codes.READ_1_1_1, []))
        self.assertEqual([mode.addr_bits for mode in modes], [24, 32])
        self.assertEqual(modes[0].end_address, 1 << 24)
        self.assertEqual(modes[1].start_address, 1 << 24)

        dut = LiteSPIMMAP(flash=AttributeChip(Codes.READ_1_1_1, []))
        transfers = []
        results = []
        addresses = [0x400000]
        data = {0x400000: 0x87654321}

        run_simulation(dut, [
            _read_sequence(dut, addresses, results),
            _spi_responder(dut, transfers, expected_transfers=3, data_by_word=data),
        ])

        self.assertEqual(results, [0x87654321])
        self.assertEqual(_fields(transfers), [
            {"data": Codes.READ_1_1_1_4B.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x01000000,               "len": 32, "width": 1, "mask": 0b0001},
            {"data": 0,                         "len": 32, "width": 1, "mask": 0b0000},
        ])

    def test_crossing_boundary_uses_real_high_address_and_keeps_order(self):
        dut = LiteSPIMMAP(
            flash=DualModeChip(Codes.READ_1_1_1, []),
            address_modes=_simple_modes(),
        )
        addresses = [0x3FFFFE, 0x3FFFFF, 0x400000, 0x400001, 0x10]
        data_by_word = {
            0x3FFFFE: 0x11111111,
            0x3FFFFF: 0x22222222,
            0x400000: 0x33333333,
            0x400001: 0x44444444,
            0x10:     0x55555555,
        }
        transfers = []
        cycles = []
        results = []

        run_simulation(dut, [
            _read_sequence(dut, addresses, results),
            _spi_responder(
                dut, transfers, expected_transfers=11,
                data_by_word=data_by_word, cycles=cycles,
            ),
        ])

        self.assertEqual(results, [
            0x11111111, 0x22222222, 0x33333333, 0x44444444, 0x55555555,
        ])
        self.assertEqual(_fields(transfers), [
            # Last two words of the 24-bit region: first command, then one data-only word.
            {"data": Codes.READ_1_1_1.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x00FFFFF8,            "len": 24, "width": 1, "mask": 0b0001},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
            # First two words of the 32-bit region: a new command with the actual high byte.
            {"data": Codes.READ_1_1_1_4B.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x01000000,               "len": 32, "width": 1, "mask": 0b0001},
            {"data": 0,                         "len": 32, "width": 1, "mask": 0b0000},
            {"data": 0,                         "len": 32, "width": 1, "mask": 0b0000},
            # Return to the low region: short command and 24-bit address.
            {"data": Codes.READ_1_1_1.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x00000040,            "len": 24, "width": 1, "mask": 0b0001},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
        ])

        data_indices = [index for index, transfer in enumerate(transfers)
                        if transfer["len"] == 32 and transfer["mask"] == 0]
        self.assertEqual(data_indices, [2, 3, 6, 7, 10])
        # The consecutive low and high words each use one data phase; no command/address is
        # inserted between the paired data transfers.
        self.assertEqual([transfers[index + 1]["len"] for index in data_indices[:-1]
                          if index + 1 < len(transfers)],
                         [32, 8, 32, 8])
        self.assertLess(cycles[3] - cycles[2], 16)
        self.assertLess(cycles[7] - cycles[6], 16)

    def test_single_24bit_device_rejects_high_request_without_spi(self):
        dut = LiteSPIMMAP(flash=DualModeChip(Codes.READ_1_1_1, []))
        transfers = []
        result = {}

        def wb_generator():
            # Byte address 0x1000000 is outside a 24-bit address phase.  The standard
            # Wishbone read helper must receive the error termination instead of hanging.
            try:
                result["high_data"] = yield from dut.bus.read(0x400000)
            except ValueError:
                result["rejected"] = True
            result["low_data"] = yield from dut.bus.read(0x10)

        run_simulation(dut, [
            wb_generator(),
            _spi_responder(
                dut, transfers, expected_transfers=3,
                data_by_word={0x10: 0x01020304},
            ),
        ])

        self.assertEqual(result, {"rejected": True, "low_data": 0x01020304})
        self.assertEqual(_fields(transfers), [
            {"data": Codes.READ_1_1_1.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x00000040,            "len": 24, "width": 1, "mask": 0b0001},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
        ])

    def test_stateful_modes_switch_only_on_region_change(self):
        dut = LiteSPIMMAP(
            flash=DualModeChip(Codes.READ_1_1_1, []),
            address_modes=_stateful_modes(),
        )
        addresses = [0x3FFFFF, 0x400000, 0x400001, 0x10]
        data_by_word = {
            0x3FFFFF: 0xA0A0A0A0,
            0x400000: 0xB0B0B0B0,
            0x400001: 0xC0C0C0C0,
            0x10:     0xD0D0D0D0,
        }
        transfers = []
        results = []

        run_simulation(dut, [
            _read_sequence(dut, addresses, results),
            _spi_responder(dut, transfers, expected_transfers=12, data_by_word=data_by_word),
        ])

        self.assertEqual(results, [0xA0A0A0A0, 0xB0B0B0B0, 0xC0C0C0C0, 0xD0D0D0D0])
        self.assertEqual(_fields(transfers), [
            {"data": Codes.READ_1_1_1.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x00FFFFFC,            "len": 24, "width": 1, "mask": 0b0001},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
            {"data": Codes.EN4B.code,        "len": 8,  "width": 1, "mask": 0b0001},
            {"data": Codes.READ_1_1_1.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x01000000,             "len": 32, "width": 1, "mask": 0b0001},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
            {"data": Codes.EX4B.code,        "len": 8,  "width": 1, "mask": 0b0001},
            {"data": Codes.READ_1_1_1.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x00000040,            "len": 24, "width": 1, "mask": 0b0001},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
        ])

    def test_canceled_request_and_phy_backpressure_then_low_region(self):
        dut = LiteSPIMMAP(
            flash=DualModeChip(Codes.READ_1_1_1, []),
            address_modes=_simple_modes(),
        )
        transfers = []
        result = {}
        data_by_word = {
            0x400000: 0xCAFE0001,
            0x10:     0x01020304,
        }

        def bus_generator():
            # Start a high-region read while the PHY accepts no transfer.
            yield dut.bus.adr.eq(0x400000)
            yield dut.bus.we.eq(0)
            yield dut.bus.cyc.eq(1)
            yield dut.bus.stb.eq(1)
            yield

            for _ in range(64):
                if (yield dut.source.valid):
                    break
                yield

            # The bus master cancels the request before the stalled command is accepted.
            yield dut.bus.cyc.eq(0)
            yield dut.bus.stb.eq(0)
            yield

            # Let the already-started serial transaction drain and return the FSM to IDLE.
            for _ in range(160):
                yield

            result["low_data"] = yield from dut.bus.read(0x10)

        run_simulation(dut, [
            bus_generator(),
            _stalling_spi_responder(
                dut, transfers, expected_transfers=6,
                data_by_word=data_by_word, stall_cycles=8,
            ),
        ])

        self.assertEqual(result, {"low_data": 0x01020304})
        self.assertEqual(_fields(transfers), [
            # The canceled high request still completes its atomic SPI command sequence.
            {"data": Codes.READ_1_1_1_4B.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x01000000,               "len": 32, "width": 1, "mask": 0b0001},
            {"data": 0,                         "len": 32, "width": 1, "mask": 0b0000},
            # The next valid low-region request is accepted with the short mode.
            {"data": Codes.READ_1_1_1.code, "len": 8,  "width": 1, "mask": 0b0001},
            {"data": 0x00000040,            "len": 24, "width": 1, "mask": 0b0001},
            {"data": 0,                      "len": 32, "width": 1, "mask": 0b0000},
        ])


if __name__ == "__main__":
    unittest.main()
