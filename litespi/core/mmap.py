#
# This file is part of LiteSPI
#
# Copyright (c) 2020 Antmicro <www.antmicro.com>
# Copyright (c) 2024 Matthias Breithaupt <m.breithaupt@vogl-electronic.com>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from litex.gen import *

from litex.gen.genlib.misc import WaitTimer

from litex.soc.interconnect import wishbone, stream
from litex.gen.common import reverse_bytes
from litex.soc.interconnect.csr import *

from litespi.common import *
from litespi.opcodes import SpiNorFlashOpCodes
from migen.genlib.cdc import MultiReg

from collections.abc import Mapping

oe_mask  = {
    1: 0b00000001,
    2: 0b00000011,
    4: 0b00001111,
    8: 0b11111111,
}
cmd_oe_mask  = oe_mask
addr_oe_mask = oe_mask

def get_opcode_widths(opcode):
    cfg      = SpiNorFlashOpCodes()
    cfg.name = SpiNorFlashOpCodes.name_from_value(SpiNorFlashOpCodes, opcode)
    return (
        int(cfg.cmd_width),
        int(cfg.addr_width),
        int(cfg.data_width),
        32 if "4B" in cfg.name else 24,
    )


def _normalize_windows(flash, windows, cs_mask, cs_width):
    """Return the window map used by :class:`LiteSPIMMAP`.

    A window is a dictionary with the flash module, its bus byte range and the chip-select mask
    that reaches it.  The historical single-flash instantiation (``flash`` instead of
    ``windows``) stays unbounded: the MMAP keeps its linear address translation for compatibility.
    """
    if windows is None and not isinstance(flash, (list, tuple)):
        return [{
            "flash"      : flash,
            "base"       : 0,
            "size"       : flash.total_size,
            "base_words" : 0,
            "size_words" : (flash.total_size + 3)//4,
            "cs_mask"    : cs_mask,
        }], False

    if windows is None:
        default_flash = None
        entries = [{"flash": f} for f in flash]
    else:
        default_flash = None if isinstance(flash, (list, tuple)) else flash
        entries = list(windows)

    normalized = []
    next_base  = 0
    for i, entry in enumerate(entries):
        if isinstance(entry, Mapping):
            window_flash = entry.get("flash", default_flash)
            if "base_words" in entry:
                base = entry["base_words"]*4
            else:
                base = entry.get("base", next_base)
            if "size_words" in entry:
                size = entry["size_words"]*4
            else:
                size = entry.get("size")
            window_cs    = entry.get("cs", entry.get("cs_mask", 1 << i))
        else:
            # A bare module is the adjacent-window shorthand.
            window_flash = entry
            base         = next_base
            size         = None
            window_cs    = 1 << i

        if window_flash is None:
            raise ValueError(f"MMAP window {i} has no flash module.")
        if size is None:
            size = window_flash.total_size
        if not isinstance(base, int) or not isinstance(size, int):
            raise ValueError(f"MMAP window {i}: base/size must be integers (bytes).")
        if base % 4 or size % 4 or size <= 0:
            raise ValueError(f"MMAP window {i}: base/size must be positive multiples of 4 bytes.")
        if window_cs == 0:
            raise ValueError(f"MMAP window {i}: chip-select mask must be non-zero.")

        normalized.append({
            "flash"      : window_flash,
            "base"       : base,
            "size"       : size,
            "base_words" : base//4,
            "size_words" : size//4,
            "cs_mask"    : window_cs,
        })
        next_base = base + size

    # Independent windows must not overlap in the bus address space, and each must carry a
    # chip-select line of its own: asserting two flashes while one transfer streams is never valid.
    ordered = sorted(normalized, key=lambda w: w["base_words"])
    for previous, current in zip(ordered, ordered[1:]):
        if current["base_words"] < previous["base_words"] + previous["size_words"]:
            raise ValueError("MMAP windows overlap in the bus address space.")
    if len(normalized) > 1:
        seen_cs = set()
        for i, window in enumerate(normalized):
            line = window["cs_mask"]
            if line & (line - 1):
                raise ValueError(f"MMAP window {i}: chip-select mask {line:#x} is not one-hot.")
            if line >= (1 << cs_width):
                raise ValueError(
                    f"MMAP window {i}: chip-select mask {line:#x} does not fit cs_width={cs_width}.")
            if line in seen_cs:
                raise ValueError(f"MMAP window {i}: chip-select mask {line:#x} is used twice.")
            seen_cs.add(line)
    elif normalized[0]["cs_mask"] >= (1 << cs_width):
        raise ValueError(
            f"MMAP chip-select mask {normalized[0]['cs_mask']:#x} does not fit cs_width={cs_width}.")

    return normalized, True

class LiteSPIMMAP(LiteXModule):
    """Memory-mapped SPI Flash controller.

    The ``LiteSPIMMAP`` class provides a Wishbone slave that must be connected to a LiteSPI PHY.

    It supports sequential accesses so that command and address is only sent when necessary.

    Parameters
    ----------
    endianness : string
        If endianness is set to ``little`` then byte order of each 32-bit word coming from flash will be reversed.

    windows : list of dict, optional
        Address map of several flashes sharing the PHY.  Each entry gives ``flash`` (a module),
        ``base`` and ``size`` in bytes, and ``cs``/``cs_mask`` (one-hot).  Adjacent windows can be
        described with only ``flash`` entries: they start at the end of the previous one and use
        ``1 << index``.  Without ``windows`` the MMAP reads ``flash`` linearly, as before.

    with_csr : bool
        The number of dummy bits can be configure when set to True.

    with_write : bool or string "csr"
        MMAP writes are supported when set to True or "csr". When set to "csr", they are disabled by default but
        can be enabled on demand using a CSR.

        Please note that only False and "csr" should be used with flash chips! True is only meant for RAM.

        When using "csr" with a flash chip, make sure to erase the corresponding pages of the flash beforehand
        using the LiteSPI master. It is also recommended to disable mmap writing once it is not required anymore.

        With "csr" (flash), each program command is preceded by a write enable command (WREN, 0x06),
        and the status register is polled (RDSR, 0x05, until WIP reads 0) after it, before the next
        MMAP command and when the write burst ends. True (RAM) sends the program commands alone.

    Attributes
    ----------
    source : Endpoint(spi_core2phy_layout), out
        PHY control interface.

    sink : Endpoint(spi_phy2core_layout), in
        PHY data interface.

    bus : Interface(), out
        Wishbone interface for memory-mapped flash access.

    cs : Signal(), out
        CS signal for the flash chip, should be connected to cs signal of the PHY.

    dummy_bits : CSRStorage
        Register which holds the number of dummy bits to send during transmission.

    write_config : CSRStorage
        Optional register holding configuration bits for the write mode.
    """
    def __init__(self, flash, clock_domain="sys", endianness="big", with_csr=True, with_write=False,
                 cs_width=1, cs_mask=1, windows=None):
        self.source = source = stream.Endpoint(spi_core2phy_layout)
        self.sink   = sink   = stream.Endpoint(spi_phy2core_layout)
        self.bus    = bus    = wishbone.Interface(mode="rw" if with_write else "r")
        self.cs              = Signal(cs_width)
        self.request = cs    = Signal()

        # Address map ---------------------------------------------------------------------------
        self.windows, self._bounded_windows = _normalize_windows(flash, windows, cs_mask, cs_width)

        read_cfgs  = []
        write_cfgs = []
        for window in self.windows:
            window_flash = window["flash"]
            read_cfgs.append({
                "opcode"      : int(window_flash.read_opcode.code),
                "cmd_width"   : int(window_flash.cmd_width),
                "addr_width"  : int(window_flash.addr_width),
                "addr_bits"   : int(window_flash.addr_bits),
                "bus_width"   : int(window_flash.bus_width),
            })
            if with_write:
                program_cmd_width, program_addr_width, program_data_width, program_addr_bits = \
                    get_opcode_widths(window_flash.program_opcode)
                write_cfgs.append({
                    "opcode"     : int(window_flash.program_opcode.code),
                    "cmd_width"  : program_cmd_width,
                    "addr_width" : program_addr_width,
                    "data_width" : program_data_width,
                    "addr_bits"  : program_addr_bits,
                    "page_size"  : int(window_flash.page_size),
                })

        # Burst Control.
        burst_cs      = Signal()
        burst_adr     = Signal(len(bus.adr), reset_less=True)
        burst_local   = Signal(len(bus.adr), reset_less=True)
        self.burst_timeout = burst_timeout = WaitTimer(MMAP_DEFAULT_TIMEOUT)

        # Window currently driving the PHY.  It stays stable for the whole command: the bus
        # address may change before the next request, but the serial phases still belong to the
        # flash selected when the command started.
        burst_window = Constant(0) if len(self.windows) == 1 else Signal(max=len(self.windows))
        active_cs    = Signal(cs_width, reset_less=True)

        # Window decoded from the current Wishbone address.  This is the only source for CS
        # selection and local flash addressing, so every access follows its own window.
        win_hit   = Signal()
        win_index = Constant(0) if len(self.windows) == 1 else Signal(max=len(self.windows))
        win_local = Signal(len(bus.adr))
        win_cs    = Signal(cs_width)
        self.comb += [
            win_hit.eq(0),
            win_local.eq(bus.adr),
            win_cs.eq(self.windows[0]["cs_mask"]),
        ]
        if len(self.windows) > 1:
            self.comb += win_index.eq(0)
        if self._bounded_windows:
            for i, window in enumerate(self.windows):
                base = window["base_words"]
                end  = base + window["size_words"]
                self.comb += If((bus.adr >= base) & (bus.adr < end),
                    win_hit.eq(1),
                    win_index.eq(i),
                    win_local.eq(bus.adr - base),
                    win_cs.eq(window["cs_mask"]),
                )
        else:
            self.comb += win_hit.eq(1)

        write_mask = Signal(len(bus.sel))

        cmd_bits  = 8
        data_bits = 32

        self.clk_divisor = clk_divisor = CSRStorage(len(source.clk_div))

        dummy_defaults = [
            (w["flash"].dummy_cycles * w["flash"].addr_width if w["flash"].fast_mode else 0)
            for w in self.windows
        ]
        dummy_maxes = [
            ((2**len(source.len) - 1)//w["flash"].addr_width)*w["flash"].addr_width
            for w in self.windows
        ]
        for i, (default, limit) in enumerate(zip(dummy_defaults, dummy_maxes)):
            if default > limit:
                raise ValueError(
                    f"MMAP window {i} dummy bits ({default}) above the transfer length limit ({limit}).")
        self._default_dummy_bits = dummy_defaults[0]

        self._spi_dummy_bits = spi_dummy_bits = Signal(8)

        # The dummy phase is one transfer, whose length field is narrower than the register: limit
        # it to the largest whole number of dummy cycles that fits (instead of a silent modulo).
        spi_dummy_len = Signal(len(source.len))
        dummy_max     = Signal(len(source.len))
        if len(self.windows) == 1:
            self.comb += dummy_max.eq(dummy_maxes[0])
        else:
            self.comb += Case(burst_window, {
                **{i: dummy_max.eq(limit) for i, limit in enumerate(dummy_maxes)},
                "default": dummy_max.eq(dummy_maxes[0]),
            })
        self.comb += If(spi_dummy_bits > dummy_max,
            spi_dummy_len.eq(dummy_max),
        ).Else(
            spi_dummy_len.eq(spi_dummy_bits),
        )

        dummy_sources = []
        if with_csr:
            for i, default in enumerate(dummy_defaults):
                name  = "dummy_bits" if i == 0 else f"dummy_bits_{i}"
                dummy = CSRStorage(8, reset=default, name=name)
                setattr(self, name, dummy)
                dummy_source = Signal(8)
                if clock_domain != "sys":
                    self.specials += MultiReg(dummy.storage, dummy_source, clock_domain)
                else:
                    self.comb += dummy_source.eq(dummy.storage)
                dummy_sources.append(dummy_source)
        else:
            dummy_sources = [Constant(default, 8) for default in dummy_defaults]
        if len(self.windows) == 1:
            self.comb += spi_dummy_bits.eq(dummy_sources[0])
        else:
            self.comb += Case(burst_window, {
                **{i: spi_dummy_bits.eq(dummy_source) for i, dummy_source in enumerate(dummy_sources)},
                "default": spi_dummy_bits.eq(dummy_sources[0]),
            })

        dummy = Signal(data_bits, reset=0xdead)

        if with_write and with_write == "csr":
            write_enabled = Signal()
            self.write_config = write_config = CSRStorage(fields=[
                CSRField("write_enable", size=1, reset=0, description="MMAP write enable"),
            ])
            if clock_domain != "sys":
                self.specials += MultiReg(write_config.fields.write_enable, write_enabled, clock_domain)
            else:
                self.comb += write_enabled.eq(write_config.fields.write_enable)
        else:
            write_enabled = Constant(with_write == True)
        
        if with_write:
            write = Signal()
            self.data_write = Signal(32)
            page_boundaries = []
            for window in self.windows:
                page_size  = window["flash"].page_size
                page_words = page_size // (data_bits//8)
                if page_size % (data_bits//8) == 0 and page_words & (page_words - 1) == 0:
                    if page_words == 1:
                        page_boundaries.append(Constant(1))
                    else:
                        page_boundaries.append(win_local[:log2_int(page_words)] == 0)
                else:
                    page_boundaries.append(Constant(0))
            write_page_boundary = Signal()
            if len(self.windows) == 1:
                self.comb += write_page_boundary.eq(page_boundaries[0])
            else:
                self.comb += Case(win_index, {
                    **{i: write_page_boundary.eq(boundary)
                       for i, boundary in enumerate(page_boundaries)},
                    "default": write_page_boundary.eq(0),
                })
        else:
            write = Constant(0)

        # Per-window read configuration selected by the window of the active command.  Keeping the
        # modules in constants here means the hardware carries a few small muxes, not a copy of any
        # flash contents.
        def _select(values, selector, width, name):
            selected = Signal(width, name=name)
            if len(values) == 1:
                self.comb += selected.eq(values[0])
            else:
                self.comb += Case(selector, {
                    **{i: selected.eq(value) for i, value in enumerate(values)},
                    "default": selected.eq(0),
                })
            return selected

        read_opcode     = _select([c["opcode"]     for c in read_cfgs], burst_window, 8, "read_opcode")
        read_cmd_width  = _select([c["cmd_width"]  for c in read_cfgs], burst_window, 4, "read_cmd_width")
        read_addr_width = _select([c["addr_width"] for c in read_cfgs], burst_window, 4, "read_addr_width")
        read_addr_bits  = _select([c["addr_bits"]  for c in read_cfgs], burst_window, 6, "read_addr_bits")
        read_bus_width  = _select([c["bus_width"]  for c in read_cfgs], burst_window, 4, "read_bus_width")
        read_cmd_mask   = _select([cmd_oe_mask[c["cmd_width"]]   for c in read_cfgs], burst_window, 8, "read_cmd_mask")
        read_addr_mask  = _select([addr_oe_mask[c["addr_width"]] for c in read_cfgs], burst_window, 8, "read_addr_mask")

        if with_write:
            write_opcode     = _select([c["opcode"]     for c in write_cfgs], burst_window, 8, "write_opcode")
            write_cmd_width  = _select([c["cmd_width"]  for c in write_cfgs], burst_window, 4, "write_cmd_width")
            write_addr_width = _select([c["addr_width"] for c in write_cfgs], burst_window, 4, "write_addr_width")
            write_addr_bits  = _select([c["addr_bits"]  for c in write_cfgs], burst_window, 6, "write_addr_bits")
            write_data_width = _select([c["data_width"] for c in write_cfgs], burst_window, 4, "write_data_width")
            write_cmd_mask   = _select([cmd_oe_mask[c["cmd_width"]]   for c in write_cfgs], burst_window, 8, "write_cmd_mask")
            write_addr_mask  = _select([addr_oe_mask[c["addr_width"]] for c in write_cfgs], burst_window, 8, "write_addr_mask")
            write_data_mask  = _select([oe_mask[c["data_width"]]      for c in write_cfgs], burst_window, 8, "write_data_mask")

        # Latched when a new command starts, before the PHY is requested.  With one unbounded
        # window (the historical instantiation) the window is a constant.
        latch_access = [
            NextValue(burst_local, win_local),
            NextValue(active_cs, win_cs),
        ]
        if len(self.windows) > 1:
            latch_access.append(NextValue(burst_window, win_index))

        # Flash writes: WREN before each program command, WIP polling after it.
        flash_write = (with_write == "csr")
        if flash_write:
            wip_poll        = Signal() # A program command was sent: poll WIP before the next command.
            wip_poll_return = Signal() # Continue with a program command after the poll.

        self.byte_count = byte_count = Signal(2, reset_less=True)

        if len(self.windows) == 1 and not self._bounded_windows:
            self.comb += If(self.request, self.cs.eq(cs_mask))
        else:
            self.comb += If(self.request, self.cs.eq(active_cs))

        # FSM.
        self.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            # Keep CS active after Burst for Timeout.
            burst_timeout.wait.eq(1),
            NextValue(source.clk_div, clk_divisor.storage),
            NextValue(burst_cs, burst_cs & ~burst_timeout.done),
            cs.eq(burst_cs),
            If(bus.cyc & bus.stb,
                NextValue(byte_count, 0),
                # On Bus Read access...
                If(~bus.we,
                    If(win_hit,
                        # Continue only the same window: at a window boundary the next bus word
                        # belongs to another flash and must start its own serial command.
                        If(burst_cs & (bus.adr == burst_adr) & (win_index == burst_window) & ~write,
                            NextState("BURST-REQ")
                        # Otherwise initialize a new Burst, releasing CS first for the protocol gap.
                        ).Else(
                            cs.eq(0),
                            *latch_access,
                            NextState("BURST-CMD")
                        ),
                    ).Else(
                        # An unmapped gap must not be mistaken for the previous burst's next word.
                        cs.eq(0),
                        bus.err.eq(1),
                        NextValue(burst_cs, 0),
                    )
                )
            )
        )

        if flash_write:
            # Poll WIP once the write burst ends (timeout) or before a read; a write that starts a
            # new program command polls from PRE-BURST-CMD-WRITE.
            fsm.act("IDLE",
                If(wip_poll & (~burst_cs | (bus.cyc & bus.stb & ~bus.we)),
                    cs.eq(0),
                    NextValue(wip_poll_return, 0),
                    NextState("WIP-CMD"),
                )
            )

        if not with_write:
            # Read-only: end bus writes at once with an error (instead of a bus timeout).
            fsm.act("IDLE",
                If(bus.cyc & bus.stb & bus.we,
                    bus.err.eq(1),
                )
            )

        if with_write:
            # Bytes are programmed from the lowest flash address up: with big endianness the lowest
            # address is the MSB of the bus word (as on reads), so reverse the data and select bytes.
            write_dat = {"big": reverse_bytes(bus.dat_w), "little": bus.dat_w}[endianness]
            write_sel = {"big": Cat(*reversed(list(bus.sel))), "little": bus.sel}[endianness]
            fsm.act("IDLE",
                If(bus.cyc & bus.stb,
                    # On Bus Read access...
                    If(~bus.we,
                        NextValue(write, 0)
                    # On Bus Write access (if enabled)...
                    ).Elif(write_enabled,
                        If(win_hit,
                            # If CS is still active, Bus address matches previous Burst address and
                            # the access is in the same window, just continue the current Burst.
                            NextValue(write_mask, write_sel),
                            NextValue(self.data_write, write_dat),
                            If(burst_cs & (bus.adr == burst_adr) & (win_index == burst_window) &
                                    write_sel[0] & write & ~write_page_boundary,
                                NextState("WRITE")
                            # Otherwise initialize a new Burst.
                            ).Else(
                                cs.eq(0),
                                *latch_access,
                                NextState("PRE-BURST-CMD-WRITE"),
                            ),
                            NextValue(write, 1)
                        ).Else(
                            cs.eq(0),
                            bus.err.eq(1),
                            NextValue(burst_cs, 0),
                            NextValue(write, 0),
                        )
                    ).Else(
                        bus.ack.eq(1),
                        NextValue(write, 0),
                    )
                )
            )

            if flash_write:
                write_cmd = If(wip_poll,
                    NextValue(wip_poll_return, 1),
                    NextState("WIP-CMD"),
                ).Else(
                    NextState("WREN"),
                )
            else:
                write_cmd = NextState("BURST-CMD")
            fsm.act("PRE-BURST-CMD-WRITE",
                cs.eq(0),
                If(write_mask[0],
                    write_cmd,
                    NextValue(write, 1)
                ).Elif(byte_count == 3,
                    bus.ack.eq(1),
                    NextValue(burst_adr, burst_adr + 1),
                    NextState("IDLE"),
                    NextValue(write, 0)
                ).Else(
                    NextValue(byte_count, byte_count + 1),
                    NextValue(write_mask, Cat(write_mask[1:len(bus.sel)], Signal(1))),
                    NextValue(self.data_write, self.data_write >> 8),
                )
            )

        fsm.act("BURST-CMD",
            cs.eq(1),
            source.valid.eq(1),
            source.data.eq(read_opcode), # send command.
            source.len.eq(cmd_bits),
            source.width.eq(read_cmd_width),
            source.mask.eq(read_cmd_mask),
            NextValue(burst_adr, bus.adr),
            If(source.ready,
                NextState("CMD-RET"),
            )
        )

        if with_write:
            fsm.act("BURST-CMD",
                If(write_enabled & write,
                    source.data.eq(write_opcode), # send command.
                    source.width.eq(write_cmd_width),
                    source.mask.eq(write_cmd_mask),
                )
            )

        fsm.act("CMD-RET",
            cs.eq(1),
            sink.ready.eq(1),
            If(sink.valid,
                NextState("BURST-ADDR"),
            )
        )

        fsm.act("BURST-ADDR",
            cs.eq(1),
            source.valid.eq(1),
            source.width.eq(read_addr_width),
            source.mask.eq(read_addr_mask),
            source.data.eq(Cat(byte_count, burst_local)), # send local flash address.
            source.len.eq(read_addr_bits),
            NextValue(burst_cs, 1),
            NextValue(burst_adr, bus.adr),
            If(source.ready,
                NextState("ADDR-RET"),
            )
        )

        if with_write:
            fsm.act("BURST-ADDR",
                If(write_enabled & write,
                    source.width.eq(write_addr_width),
                    source.mask.eq(write_addr_mask),
                    source.len.eq(write_addr_bits),
                )
            )

        fsm.act("ADDR-RET",
            cs.eq(1),
            sink.ready.eq(1),
            If(sink.valid,
                If(spi_dummy_bits == 0,
                    NextState("BURST-REQ"),
                ).Else(
                    NextState("DUMMY"),
                )
            )
        )

        if with_write:
            fsm.act("ADDR-RET",
                If(sink.valid & write_enabled & write,
                    NextState("WRITE"),
                )
            )

        fsm.act("DUMMY",
            cs.eq(1),
            source.valid.eq(1),
            source.width.eq(read_addr_width),
            source.mask.eq(0),
            source.data.eq(dummy),
            source.len.eq(spi_dummy_len),
            If(source.ready,
                NextState("DUMMY-RET"),
            )
        )

        fsm.act("DUMMY-RET",
            cs.eq(1),
            sink.ready.eq(1),
            If(sink.valid,
                NextState("BURST-REQ"),
            )
        )

        fsm.act("BURST-REQ",
            cs.eq(1),
            source.valid.eq(1),
            source.width.eq(read_bus_width),
            source.len.eq(data_bits),
            source.mask.eq(0),
            If(source.ready,
                NextState("BURST-DAT"),
            )
        )

        fsm.act("BURST-DAT",
            cs.eq(1),
            sink.ready.eq(1),
            bus.dat_r.eq({"big": sink.data, "little": reverse_bytes(sink.data)}[endianness]),
            If(sink.valid,
                bus.ack.eq(1),
                NextValue(burst_adr, burst_adr + 1),
                NextState("IDLE"),
            )
        )

        if with_write:
            fsm.act("WRITE",
                cs.eq(1),
                source.valid.eq(1),
                source.width.eq(write_data_width),
                source.mask.eq(write_data_mask),
                source.data.eq(self.data_write),
                source.len.eq(8),
                If(source.ready,
                    NextState("WRITE-RET"),
                )
            )

            if flash_write:
                # Write Enable (WREN): own command, before each program command.
                fsm.act("WREN",
                    cs.eq(1),
                    source.valid.eq(1),
                    source.data.eq(SpiNorFlashOpCodes.WREN.code),
                    source.len.eq(cmd_bits),
                    source.width.eq(write_cmd_width),
                    source.mask.eq(write_cmd_mask),
                    If(source.ready,
                        NextState("WREN-RET"),
                    )
                )
                fsm.act("WREN-RET",
                    cs.eq(1),
                    sink.ready.eq(1),
                    If(sink.valid,
                        NextState("WREN-END"),
                    )
                )
                fsm.act("WREN-END",
                    cs.eq(0),
                    NextValue(wip_poll, 1),
                    NextState("BURST-CMD"),
                )

                # WIP Polling (RDSR): read the status register until WIP (bit 0) reads 0, CS low.
                fsm.act("WIP-CMD",
                    cs.eq(1),
                    NextValue(burst_cs, 0),
                    source.valid.eq(1),
                    source.data.eq(SpiNorFlashOpCodes.RDSR.code),
                    source.len.eq(cmd_bits),
                    source.width.eq(write_cmd_width),
                    source.mask.eq(write_cmd_mask),
                    If(source.ready,
                        NextState("WIP-CMD-RET"),
                    )
                )
                fsm.act("WIP-CMD-RET",
                    cs.eq(1),
                    sink.ready.eq(1),
                    If(sink.valid,
                        NextState("WIP-REQ"),
                    )
                )
                fsm.act("WIP-REQ",
                    cs.eq(1),
                    source.valid.eq(1),
                    source.len.eq(8),
                    source.width.eq(write_cmd_width),
                    source.mask.eq(0),
                    If(source.ready,
                        NextState("WIP-DAT"),
                    )
                )
                fsm.act("WIP-DAT",
                    cs.eq(1),
                    sink.ready.eq(1),
                    If(sink.valid,
                        If(sink.data[0],
                            NextState("WIP-REQ"),
                        ).Else(
                            NextValue(wip_poll, 0),
                            NextState("WIP-END"),
                        )
                    )
                )
                fsm.act("WIP-END",
                    cs.eq(0),
                    If(wip_poll_return,
                        NextState("WREN"),
                    ).Else(
                        NextState("IDLE"),
                    )
                )

            fsm.act("WRITE-RET",
                cs.eq(1),
                sink.ready.eq(1),
                If(sink.valid,
                    If(byte_count != 3,
                        NextValue(write_mask, Cat(write_mask[1:len(bus.sel)], Signal(1))),
                        NextValue(byte_count, byte_count + 1),
                        NextValue(self.data_write, self.data_write >> 8),
                        If(write_mask[1],
                            NextState("WRITE"),
                        ).Else(
                            cs.eq(0),
                            NextValue(write, 0),
                            NextState("PRE-BURST-CMD-WRITE"),
                        ),

                    ).Else(
                        bus.ack.eq(1),
                        NextValue(burst_adr, burst_adr + 1),
                        NextState("IDLE"),
                    ),
                )
            )
