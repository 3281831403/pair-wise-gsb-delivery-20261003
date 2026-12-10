import unittest

from migen import *
from migen.sim import run_simulation

from litespi import LiteSPI
from litespi.crossbar import LiteSPICrossbar
from litespi.core.mmap import LiteSPIMMAP
from litespi.flash_model import LiteSPINORFlashModel
from litespi.ids import SpiNorFlashManufacturerIDs
from litespi.opcodes import SpiNorFlashOpCodes as Codes
from litespi.phy.generic import LiteSPIPHY
from litespi.spi_nor_flash_module import SpiNorFlashModule


class _EndianFlash(SpiNorFlashModule):
    manufacturer_id = SpiNorFlashManufacturerIDs.NONJEDEC
    device_id = 0x1234
    name = "endian-mapping"
    total_size = 512
    page_size = 256
    total_pages = 2
    dummy_bits = 8
    supported_opcodes = [Codes.READ_1_1_1, Codes.PP_1_1_1]


class _EndianMMAPDUT(Module):
    def __init__(self, endianness):
        self.flash = _EndianFlash(Codes.READ_1_1_1, program_cmd=Codes.PP_1_1_1)
        self.pads = pads = Record([
            ("clk", 1),
            ("cs_n", 1),
            ("mosi", 1),
            ("miso", 1),
        ])
        self.submodules.phy = LiteSPIPHY(
            pads=pads,
            flash=self.flash,
            device="sim",
            default_divisor=4,
            cs_delay=0,
        )
        self.submodules.spi = LiteSPI(
            phy=self.phy,
            with_master=False,
            with_csr=False,
            with_mmap_write="csr",
            mmap_endianness=endianness,
        )
        self.submodules.flash_model = LiteSPINORFlashModel(
            pads=pads,
            flash=self.flash,
            init=[],
            with_program=True,
            program_cycles=8,
        )


class _DualEndianDUT(Module):
    def __init__(self):
        self.flash = _EndianFlash(Codes.READ_1_1_1, [])
        self.pads = pads = Record([
            ("clk", 1),
            ("cs_n", 1),
            ("mosi", 1),
            ("miso", 1),
        ])
        self.submodules.phy = LiteSPIPHY(
            pads=pads,
            flash=self.flash,
            device="sim",
            default_divisor=4,
            cs_delay=0,
        )
        self.submodules.crossbar = LiteSPICrossbar("sys", 1)
        self.submodules.map_big = LiteSPIMMAP(
            flash=self.flash,
            endianness="big",
            with_csr=False,
            with_write=False,
        )
        self.submodules.map_little = LiteSPIMMAP(
            flash=self.flash,
            endianness="little",
            with_csr=False,
            with_write=False,
        )
        port_big = self.crossbar.get_port(self.map_big.cs, self.map_big.request)
        port_little = self.crossbar.get_port(self.map_little.cs, self.map_little.request)
        self.comb += [
            port_big.source.connect(self.map_big.sink),
            self.map_big.source.connect(port_big.sink),
            port_little.source.connect(self.map_little.sink),
            self.map_little.source.connect(port_little.sink),
            self.crossbar.master.source.connect(self.phy.sink),
            self.phy.source.connect(self.crossbar.master.sink),
            self.phy.cs.eq(self.crossbar.cs),
        ]
        self.submodules.flash_model = LiteSPINORFlashModel(
            pads=pads,
            flash=self.flash,
            init=list(range(128)),
        )


def _bus_lane_expectation(data, sel):
    expected = 0
    for lane in range(4):
        if (sel >> lane) & 1:
            byte = (data >> (8 * lane)) & 0xff
        else:
            byte = 0xff
        expected |= byte << (8 * lane)
    return expected


class TestMMAPEndianMapping(unittest.TestCase):
    def test_partial_masks_preserve_lanes_and_zero_state(self):
        cases = [
            (0x10, 0x11223344, 0b0001),
            (0x11, 0x11223344, 0b0110),
            (0x12, 0x55667788, 0b1001),
            (0x13, 0x99aabbcc, 0b1010),
            (0x14, 0x11223344, 0b1101),
        ]
        zero_address = 0x20
        empty_address = 0x21

        for endianness in ("big", "little"):
            with self.subTest(endianness=endianness):
                dut = _EndianMMAPDUT(endianness)
                observed = {}
                physical = {}

                def generator():
                    mmap = dut.spi.mmap
                    yield mmap.write_config.fields.write_enable.eq(1)
                    yield
                    for address, data, sel in cases:
                        yield from mmap.bus.write(address, data, sel=sel)
                    yield from mmap.bus.write(zero_address, 0x00000000, sel=0b1111)
                    yield mmap.write_config.fields.write_enable.eq(0)
                    yield

                    for address, _, _ in cases:
                        observed[address] = yield from mmap.bus.read(address)
                    observed[zero_address] = yield from mmap.bus.read(zero_address)
                    observed[empty_address] = yield from mmap.bus.read(empty_address)

                    memory = dut.flash_model.mem
                    for address in (cases[0][0], zero_address, empty_address):
                        base = address * 4
                        bytes_ = []
                        for lane in range(4):
                            bytes_.append((yield memory[base + lane]))
                        physical[address] = bytes_

                run_simulation(dut, [generator()])

                for address, data, sel in cases:
                    self.assertEqual(
                        observed[address],
                        _bus_lane_expectation(data, sel),
                        msg=f"{endianness} address=0x{address:02x} sel=0b{sel:04b}",
                    )

                self.assertEqual(observed[zero_address], 0)
                self.assertEqual(physical[zero_address], [0, 0, 0, 0])
                self.assertEqual(observed[empty_address], 0xffffffff)
                self.assertEqual(physical[empty_address], [0xff, 0xff, 0xff, 0xff])

                if endianness == "big":
                    self.assertEqual(physical[cases[0][0]], [0xff, 0xff, 0xff, 0x44])
                else:
                    self.assertEqual(physical[cases[0][0]], [0x44, 0xff, 0xff, 0xff])

    def test_concurrent_opposite_endian_endpoints_keep_attribution(self):
        dut = _DualEndianDUT()
        results = {}

        def read_big():
            results["big"] = yield from dut.map_big.bus.read(0)

        def read_little():
            results["little"] = yield from dut.map_little.bus.read(0)

        run_simulation(dut, [read_big(), read_little()])

        self.assertEqual(results, {"big": 0x00010203, "little": 0x03020100})


if __name__ == "__main__":
    unittest.main()
