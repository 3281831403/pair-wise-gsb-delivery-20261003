#
# This file is part of LiteSPI
#
# Copyright (c) 2020 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: BSD-2-Clause

from collections import namedtuple

from migen import *
from migen.genlib.cdc import MultiReg

# Core <-> PHY Layouts -----------------------------------------------------------------------------

"""
Stream layout for LiteSPICore->PHY connection:
data - flash byte address when cmd=1, data to transmit when cmd=2, unused in cmd=0
len - xfer length (in bits)
width - xfer width (1/2/4/8)
mask - dq output enable control (1 enables a output on a particular pin)
"""
spi_core2phy_layout = [
    ("data", 32),
    ("len",   6),
    ("width", 4),
    ("mask",  8),
    ("clk_div", 10),
]
"""
Stream layout for PHY->LiteSPICore connection
data - 32-bits of data from flash
"""
spi_phy2core_layout = [
    ("data", 32),
]

MMAP_DEFAULT_TIMEOUT = 256


# Helpers ------------------------------------------------------------------------------------------

SpiReadMode = namedtuple("SpiReadMode", "opcode cmd_width addr_width data_width addr_bits")

def _spi_read_opcode_name(opcode):
    from litespi.opcodes import SpiNorFlashOpCodes
    return SpiNorFlashOpCodes.name_from_value(SpiNorFlashOpCodes, opcode)

def spi_read_mode(opcode):
    """Return the phase widths and address length of a read opcode."""
    from litespi.opcodes import SpiNorFlashOpCodes

    name = _spi_read_opcode_name(opcode)
    cfg  = SpiNorFlashOpCodes()
    cfg.name = name
    return SpiReadMode(
        opcode     = opcode,
        cmd_width  = int(cfg.cmd_width),
        addr_width = int(cfg.addr_width),
        data_width = int(cfg.data_width),
        addr_bits  = 32 if name.endswith("_4B") else 24,
    )

def _spi_read_mode_base(name):
    return name[:-3] if name.endswith("_4B") else name

def spi_find_alternate_read_mode(primary_mode, candidates):
    """Find the explicit 24/32-bit counterpart of a read opcode.

    The counterpart must use the same command, address and data line widths. Only the address
    length differs, so the MMAP can select it per request without changing the other phases.
    """
    primary_name = _spi_read_opcode_name(primary_mode.opcode)
    primary_base = _spi_read_mode_base(primary_name)
    for candidate in candidates:
        if getattr(candidate, "code", None) == primary_mode.opcode.code:
            continue
        mode = spi_read_mode(candidate)
        name = _spi_read_opcode_name(candidate)
        if _spi_read_mode_base(name) != primary_base:
            continue
        if mode.addr_bits == primary_mode.addr_bits:
            continue
        if (mode.cmd_width, mode.addr_width, mode.data_width) != \
           (primary_mode.cmd_width, primary_mode.addr_width, primary_mode.data_width):
            continue
        return mode
    return None

def spi_read_opcode_pair(flash, alternate_opcode=None):
    """Return the primary read mode and, when explicitly available, its address-length
    counterpart. A single-mode module returns ``None`` as the second mode."""
    primary = spi_read_mode(flash.read_opcode)

    explicit = alternate_opcode
    if explicit is None:
        for name in ["alternate_read_opcode", "read_opcode_4b"]:
            explicit = getattr(flash, name, None)
            if explicit is not None:
                break

    if explicit is not None:
        alternate = spi_read_mode(explicit)
        if alternate.addr_bits == primary.addr_bits:
            return primary, None
        if (alternate.cmd_width, alternate.addr_width, alternate.data_width) != \
           (primary.cmd_width, primary.addr_width, primary.data_width):
            raise ValueError("Alternate read opcode phases must match the primary read opcode")
        if _spi_read_mode_base(_spi_read_opcode_name(alternate.opcode)) != \
           _spi_read_mode_base(_spi_read_opcode_name(primary.opcode)):
            raise ValueError("Alternate read opcode must be the 24/32-bit counterpart of the primary")
        return primary, alternate

    candidates = []
    read_cmds = getattr(flash, "read_cmds", None)
    supported = getattr(flash, "supported_opcodes", None)
    if read_cmds:
        candidates.extend(read_cmds)
    if supported:
        candidates.extend(supported)
    alternate = spi_find_alternate_read_mode(primary, candidates)
    return primary, alternate

class ResyncReg(Module):
    def __init__(self, src, dst, clock_domain):
        if clock_domain == "sys":
            self.comb += dst.eq(src)
        else:
            self.specials += MultiReg(src, dst, clock_domain)


# WP#/HOLD# ----------------------------------------------------------------------------------------

def _opcode_widths(opcode):
    from litespi.opcodes import SpiNorFlashOpCodes
    cfg      = SpiNorFlashOpCodes()
    cfg.name = SpiNorFlashOpCodes.name_from_value(SpiNorFlashOpCodes, opcode)
    return [int(cfg.cmd_width), int(cfg.addr_width), int(cfg.data_width)]

def spi_wp_hold_x1(pads):
    """Hold the WP#/HOLD# pads of x1 pads high (write protect and hold released): x1 transfers never
    use them."""
    return [getattr(pads, name).eq(1) for name in ["wp", "hold"] if hasattr(pads, name)]

def spi_wp_hold_x4_mask(bus_width, flash):
    """Mask of the DQ lines to hold high on x4 pads: DQ2/DQ3 are WP#/HOLD# when the read and program
    commands of the module use 1 or 2 lines only (quad enable never set). 0 when the module is
    unknown or uses DQ2/DQ3 for data."""
    if (bus_width != 4) or (flash is None):
        return 0
    widths = _opcode_widths(flash.read_opcode)
    if getattr(flash, "program_opcode", None) is not None:
        widths += _opcode_widths(flash.program_opcode)
    return 0b1100 if max(widths) <= 2 else 0
