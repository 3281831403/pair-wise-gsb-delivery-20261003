#
# This file is part of LiteSPI
#
# Copyright (c) 2020 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from litex.gen import *

from litex.soc.interconnect import stream

from litespi.common import *
from litespi.crossbar import LiteSPICrossbar
from litespi.core.master import LiteSPIMaster
from litespi.core.mmap import LiteSPIMMAP
from litespi.flash_model import LiteSPINORFlashModel
from litespi.phy.generic import LiteSPIPHY

class LiteSPICore(Module):
    def __init__(self):
        self.source = stream.Endpoint(spi_core2phy_layout)
        self.sink   = stream.Endpoint(spi_phy2core_layout)
        self.cs     = Signal()


class LiteSPI(LiteXModule):
    """SPI Controller wrapper.

    The ``LiteSPI`` class provides a wrapper that can instantiate both ``LiteSPIMMAP`` and ``LiteSPIMaster`` and connect them to the PHY.

    Both can be used at the same time: the crossbar arbitrates the PHY between them.

    Parameters
    ----------
    phy : Module
        Module or object that contains PHY stream interfaces and a cs signal to connect the ``LiteSPICore`` to.

    clock_domain : str
        Name of LiteSPI clock domain.

    with_mmap : bool
        Enables memory-mapped SPI flash controller.

    with_master : bool
        Enables register-operated SPI master controller.

    mmap_endianness : string
        If endianness is set to ``little`` then byte order of each 32-bit word coming from the MMAP core will be reversed.

    with_csr : bool
        The number of dummy bits can be configured when set to True.

    with_mmap_write : bool or string
        MMAP writes are supported when set to True or "csr". When set to "csr", they are disabled by default but
        can be enabled on demand using a CSR.

        Please note that only False and "csr" should be used with flash chips! True is only meant for RAM.

        When using "csr" with a flash chip, make sure to erase the corresponding pages of the flash beforehand
        using the LiteSPI master. It is also recommended to disable mmap writing once it is not required anymore.

    with_mmap_cache : bool
        Retain a small number of MMAP read words in the core. Disabled by default.

    mmap_cache_depth : int
        Number of cache entries when ``with_mmap_cache`` is enabled.

    Attributes
    ----------
    bus : Interface(), out
        Wishbone interface for memory-mapped flash access.
    """
    autocsr_exclude = {"ev"}

    def __init__(self, phy, clock_domain="sys",
        with_mmap=True, mmap_endianness="big",
        with_master=True, master_tx_fifo_depth=1, master_rx_fifo_depth=1, master_with_irq=False,
        with_csr=True, with_mmap_write=False, mmap_cs_mask=1,
        with_mmap_cache=False, with_mmap_read_cache=False,
        mmap_cache_depth=None, mmap_cache_entries=None, mmap_cache_size=None,
        mmap_cache_block_words=None, mmap_cache_line_words=None, mmap_cache_words=None,
        mmap_cache_line_size=None, mmap_cache_block_size=None,
        **kwargs):

        cs_width=len(phy.cs)

        # Accept the MMAP cache options without the mmap_ prefix as well.
        with_mmap_cache     = with_mmap_cache or with_mmap_read_cache or kwargs.pop("with_cache", False)
        mmap_cache_depth    = mmap_cache_depth or mmap_cache_entries or kwargs.pop("cache_depth", None) or kwargs.pop("cache_entries", None)
        mmap_cache_size     = mmap_cache_size or kwargs.pop("cache_size", None)
        mmap_cache_block_words = mmap_cache_block_words or mmap_cache_line_words or mmap_cache_words or \
                                 kwargs.pop("cache_block_words", None) or kwargs.pop("cache_line_words", None)
        mmap_cache_line_size  = mmap_cache_line_size  or kwargs.pop("cache_line_size", None)
        mmap_cache_block_size = mmap_cache_block_size or kwargs.pop("cache_block_size", None)

        self.crossbar = crossbar = LiteSPICrossbar(clock_domain, cs_width)
        if clock_domain != "sys":
            # CS crosses to the PHY clock domain with the transfers (TX AsyncFIFO).
            self.comb += phy.cs.eq(crossbar.phy_cs)
        else:
            self.comb += phy.cs.eq(crossbar.cs)

        if with_mmap and phy.flash:
            self.mmap = mmap = LiteSPIMMAP(flash=phy.flash,
                                                      endianness=mmap_endianness,
                                                      with_csr=with_csr,
                                                      with_write=with_mmap_write,
                                                      cs_width=cs_width,
                                                      cs_mask=mmap_cs_mask,
                                                      with_cache=with_mmap_cache,
                                                      cache_depth=mmap_cache_depth,
                                                      cache_entries=mmap_cache_entries,
                                                      cache_size=mmap_cache_size,
                                                      cache_block_words=mmap_cache_block_words,
                                                      cache_line_size=mmap_cache_line_size,
                                                      cache_block_size=mmap_cache_block_size)
            port_mmap = crossbar.get_port(mmap.cs, mmap.request)
            self.bus = mmap.bus
            self.comb += [
                port_mmap.source.connect(mmap.sink),
                mmap.source.connect(port_mmap.sink),
            ]
            if hasattr(phy, "dummy_bits"):
                self.comb += phy.dummy_bits.eq(mmap._spi_dummy_bits)
        if with_master:
            self.master = master = LiteSPIMaster(
                tx_fifo_depth = master_tx_fifo_depth,
                rx_fifo_depth = master_rx_fifo_depth,
                with_irq = master_with_irq,
                cs_width = cs_width)
            port_master = crossbar.get_port(master.cs)
            self.comb += [
                port_master.source.connect(master.sink),
                master.source.connect(port_master.sink),
            ]
            if hasattr(master, "ev"):
                self.ev = master.ev

        if clock_domain != "sys":
            self.comb += [
                crossbar.phy_source.connect(phy.sink),
                phy.source.connect(crossbar.rx_cdc.sink),
            ]
        else:
            self.comb += [
                crossbar.master.source.connect(phy.sink),
                phy.source.connect(crossbar.master.sink),
            ]
