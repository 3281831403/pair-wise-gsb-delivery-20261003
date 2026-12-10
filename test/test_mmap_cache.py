#
# This file is part of LiteSPI.
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *
from migen.sim import run_simulation

from litespi import LiteSPI
from litespi.core.mmap import LiteSPIMMAP
from litespi.flash_model import LiteSPINORFlashModel
from litespi.ids import SpiNorFlashManufacturerIDs
from litespi.opcodes import SpiNorFlashOpCodes as Codes
from litespi.phy.generic import LiteSPIPHY
from litespi.spi_nor_flash_module import SpiNorFlashModule


class _CacheChip(SpiNorFlashModule):
    manufacturer_id = SpiNorFlashManufacturerIDs.NONJEDEC
    device_id       = 0x0204
    name            = "cache"

    total_size  = 2097152
    page_size   = 256
    total_pages = 8192

    supported_opcodes = [
        Codes.READ_1_1_1,
        Codes.PP_1_1_1,
    ]
    dummy_bits = 8


class _SmallCacheChip(_CacheChip):
    total_size  = 512
    total_pages = 2


class _ModelDUT(Module):
    def __init__(self, cache_depth, cache_block_words):
        self.flash = flash = _SmallCacheChip(Codes.READ_1_1_1, program_cmd=Codes.PP_1_1_1)
        self.pads  = pads  = Record([
            ("clk",  1),
            ("cs_n", 1),
            ("mosi", 1),
            ("miso", 1),
        ])
        self.submodules.phy = LiteSPIPHY(
            pads            = pads,
            flash           = flash,
            device          = "sim",
            default_divisor = 4,
            cs_delay        = 0,
        )
        self.submodules.spi = LiteSPI(
            phy                     = self.phy,
            with_master             = False,
            with_csr                = False,
            with_mmap_write         = "csr",
            with_mmap_cache         = True,
            mmap_cache_depth        = cache_depth,
            mmap_cache_block_words  = cache_block_words,
        )
        self.submodules.flash_model = LiteSPINORFlashModel(
            pads           = pads,
            flash          = flash,
            init           = [0xff]*512,
            with_program   = True,
            program_cycles = 20,
        )


class TestMMAPCache(unittest.TestCase):
    @staticmethod
    def _run_reads(dut, addresses):
        values    = []
        transfers = []

        def wb_generator():
            for address in addresses:
                values.append((yield from dut.bus.read(address)))

        def phy_generator():
            yield dut.sink.valid.eq(0)
            yield dut.source.ready.eq(1)
            for _ in range(1024):
                if (yield dut.source.valid):
                    transfer = {
                        "len"  : (yield dut.source.len),
                        "mask" : (yield dut.source.mask),
                    }
                    transfers.append(transfer)
                    yield
                    if transfer["len"] == 32 and transfer["mask"] == 0:
                        yield dut.sink.data.eq(0x12345678)
                    yield dut.sink.valid.eq(1)
                    yield
                    yield dut.sink.valid.eq(0)
                else:
                    yield

        run_simulation(dut, [wb_generator(), phy_generator()])
        return values, transfers

    def test_two_block_ping_pong_removes_spi_reads(self):
        addresses = [0x10, 0x20]*5

        cold = LiteSPIMMAP(flash=_CacheChip(Codes.READ_1_1_1, []))
        cold_values, cold_transfers = self._run_reads(cold, addresses)
        self.assertEqual(cold_values, [0x12345678]*len(addresses))

        dut = LiteSPIMMAP(
            flash      = _CacheChip(Codes.READ_1_1_1, []),
            with_cache = True,
            cache_depth = 2,
        )
        cached_values, cached_transfers = self._run_reads(dut, addresses)
        self.assertEqual(cached_values, cold_values)
        self.assertLessEqual(len(cached_transfers), len(cold_transfers)//2)

    def test_write_invalidates_word_and_keeps_other_hits(self):
        dut      = _ModelDUT(cache_depth=2, cache_block_words=2)
        mmap     = dut.spi.mmap
        values   = []
        hits     = []

        def wb_generator():
            yield mmap.write_config.fields.write_enable.eq(1)
            yield
            for address in [4, 5, 10, 11, 4, 10]:
                values.append((yield from mmap.bus.read(address)))
            yield from mmap.bus.write(4, 0x11223344)
            values.append((yield from mmap.bus.read(4)))
            values.append((yield from mmap.bus.read(5)))
            values.append((yield from mmap.bus.read(10)))
            yield mmap.write_config.fields.write_enable.eq(0)

        def hit_monitor():
            yield "passive"
            while True:
                if ((yield mmap.bus.cyc) and (yield mmap.bus.stb) and
                    not (yield mmap.bus.we) and (yield mmap.bus.ack)):
                    hits.append((yield mmap.cache_hit))
                yield

        run_simulation(dut, [wb_generator(), hit_monitor()])

        self.assertEqual(values, [0xffffffff]*6 + [0x11223344, 0xffffffff, 0xffffffff])
        # The first six reads warm the cache; after the write only word 5 and line 10 hit.
        self.assertEqual(hits, [0, 0, 0, 0, 1, 1, 0, 1, 1])


if __name__ == "__main__":
    unittest.main()
