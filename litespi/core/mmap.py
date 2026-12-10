#
# This file is part of LiteSPI
#
# Copyright (c) 2020 Antmicro <www.antmicro.com>
# Copyright (c) 2024 Matthias Breithaupt <m.breithaupt@vogl-electronic.com>
# SPDX-License-Identifier: BSD-2-Clause

from collections import namedtuple

from migen import *

from litex.gen import *

from litex.gen.genlib.misc import WaitTimer

from litex.soc.interconnect import wishbone, stream
from litex.gen.common import reverse_bytes
from litex.soc.interconnect.csr import *

from litespi.common import *
from litespi.opcodes import SpiNorFlashOpCodes
from migen.genlib.cdc import MultiReg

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


AddressMode = namedtuple("AddressMode", [
    "name",
    "addr_bits",
    "read_opcode",
    "cmd_width",
    "addr_width",
    "data_width",
    "start_address",
    "end_address",
    "switch_opcode",
    "switch_width",
])


def _address_mode_mapping(raw):
    if isinstance(raw, AddressMode):
        return raw._asdict()
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, (tuple, list)):
        if len(raw) == 2 and isinstance(raw[0], int) and hasattr(raw[1], "code"):
            return {"addr_bits": raw[0], "read_opcode": raw[1]}
        if len(raw) == 2 and hasattr(raw[0], "code") and isinstance(raw[1], int):
            return {"read_opcode": raw[0], "addr_bits": raw[1]}
        if len(raw) == 3 and isinstance(raw[0], int) and isinstance(raw[1], int) and hasattr(raw[2], "code"):
            return {"start_address": raw[0], "addr_bits": raw[1], "read_opcode": raw[2]}
        if len(raw) == 3 and isinstance(raw[0], int) and hasattr(raw[1], "code") and isinstance(raw[2], int):
            return {"addr_bits": raw[0], "read_opcode": raw[1], "end_address": raw[2]}
        return {}
    return {
        name: getattr(raw, name)
        for name in (
            "name", "addr_bits", "address_bits", "read_opcode", "opcode",
            "cmd_width", "addr_width", "data_width", "start_address", "start",
            "end_address", "end", "limit", "max_address", "boundary",
            "switch_opcode", "mode_switch_opcode", "switch_width",
        )
        if hasattr(raw, name)
    }


def normalize_address_modes(flash, address_modes=None, address_boundary=None):
    """Normalize the legal read address modes of a flash module.

    A single mode is derived from ``flash.read_opcode`` and preserves the historical
    LiteSPI behavior.  A device with two explicit address modes can provide a sequence
    of :class:`AddressMode` or mapping descriptors, ordered from the low address region
    to the high address region.
    """
    raw_modes = address_modes
    if raw_modes is None:
        for attribute in ("address_modes", "read_address_modes", "address_mode_configs"):
            raw_modes = getattr(flash, attribute, None)
            if raw_modes is not None:
                break

    if raw_modes is None:
        widths = getattr(flash, "address_widths", None) or getattr(flash, "address_mode_widths", None)
        if widths is not None:
            opcodes = (
                getattr(flash, "address_read_opcodes", None)
                or getattr(flash, "read_address_opcodes", None)
            )
            raw_modes = [
                {
                    "addr_bits": width,
                    "read_opcode": opcodes[index] if opcodes is not None else flash.read_opcode,
                }
                for index, width in enumerate(widths)
            ]

    if raw_modes is None:
        opcode = flash.read_opcode
        cmd_width, addr_width, data_width, addr_bits = get_opcode_widths(opcode)
        return (AddressMode(
            name="default",
            addr_bits=addr_bits,
            read_opcode=opcode,
            cmd_width=cmd_width,
            addr_width=addr_width,
            data_width=data_width,
            start_address=0,
            end_address=1 << addr_bits,
            switch_opcode=None,
            switch_width=1,
        ),)

    if isinstance(raw_modes, (AddressMode, dict)) or hasattr(raw_modes, "code"):
        raw_modes = [raw_modes]
    elif isinstance(raw_modes, (tuple, list)) and raw_modes and isinstance(raw_modes[0], int):
        raw_modes = [{"addr_bits": width, "read_opcode": flash.read_opcode} for width in raw_modes]

    boundary = address_boundary
    if boundary is None:
        boundary = getattr(flash, "address_mode_boundary", None)

    modes = []
    for index, raw_mode in enumerate(raw_modes):
        data = _address_mode_mapping(raw_mode)
        opcode = data.get("read_opcode", data.get("opcode", flash.read_opcode))
        cmd_width, addr_width, data_width, opcode_addr_bits = get_opcode_widths(opcode)

        addr_bits = int(data.get("addr_bits", data.get("address_bits", opcode_addr_bits)))
        cmd_width = int(data.get("cmd_width", cmd_width))
        addr_width = int(data.get("addr_width", addr_width))
        data_width = int(data.get("data_width", data_width))
        switch_opcode = data.get("switch_opcode", data.get("mode_switch_opcode"))
        switch_width = int(data.get("switch_width", data.get("switch_cmd_width", 1)))

        start_address = data.get("start_address", data.get("start"))
        if start_address is None and "boundary" in data:
            start_address = data["boundary"]
        end_address = data.get(
            "end_address",
            data.get("end", data.get("limit", data.get("max_address"))),
        )

        if addr_bits not in (24, 32) or addr_bits % addr_width != 0:
            raise ValueError(f"Invalid address mode {index}: {addr_bits} bits at {addr_width} lines")
        if cmd_width not in (1, 2, 4, 8) or addr_width not in (1, 2, 4, 8) or data_width not in (1, 2, 4, 8):
            raise ValueError(f"Invalid phase width in address mode {index}")
        if switch_width not in (1, 2, 4, 8):
            raise ValueError(f"Invalid address-mode switch width in mode {index}")

        modes.append(AddressMode(
            name=str(data.get("name", f"mode{index}")),
            addr_bits=addr_bits,
            read_opcode=opcode,
            cmd_width=cmd_width,
            addr_width=addr_width,
            data_width=data_width,
            start_address=None if start_address is None else int(start_address),
            end_address=None if end_address is None else int(end_address),
            switch_opcode=switch_opcode,
            switch_width=switch_width,
        ))

    if boundary is not None and len(modes) == 2:
        low_mode, high_mode = modes
        if low_mode.end_address is None:
            low_mode = low_mode._replace(end_address=int(boundary))
        if high_mode.start_address is None:
            high_mode = high_mode._replace(start_address=int(boundary))
        modes = [low_mode, high_mode]

    return tuple(modes)

class LiteSPIMMAP(LiteXModule):
    """Memory-mapped SPI Flash controller.

    The ``LiteSPIMMAP`` class provides a Wishbone slave that must be connected to a LiteSPI PHY.

    It supports sequential accesses so that command and address is only sent when necessary.

    Parameters
    ----------
    endianness : string
        If endianness is set to ``little`` then byte order of each 32-bit word coming from flash will be reversed.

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

    address_modes : sequence of AddressMode or mappings, optional
        Explicit legal read address modes of a device with distinct low- and high-address
        regions. Modes are ordered from the low region to the high region and may select
        different read opcodes/phase widths or a stateful switch opcode. When omitted, the
        single mode derived from ``flash.read_opcode`` is used and requests beyond its address
        width receive a Wishbone error instead of wrapping to a low address.

    address_boundary : int, optional
        Byte address where the second of two descriptor modes starts when their ranges are not
        given explicitly.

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
    def __init__(self, flash, clock_domain="sys", endianness="big", with_csr=True, with_write=False, cs_width=1, cs_mask=1,
                 address_modes=None, address_boundary=None):
        self.source = source = stream.Endpoint(spi_core2phy_layout)
        self.sink   = sink   = stream.Endpoint(spi_phy2core_layout)
        self.bus    = bus    = wishbone.Interface(mode="rw" if with_write else "r")
        self.cs              = Signal(cs_width)
        self.request = cs    = Signal()

        # Explicit low/high address modes.  The default is the single mode derived from
        # ``flash.read_opcode``, so existing single-mode modules keep their exact behavior.
        self.address_modes = address_modes = normalize_address_modes(
            flash, address_modes=address_modes, address_boundary=address_boundary)
        address_mode_count = len(address_modes)

        # The request mode is latched for one complete read; burst_mode records the mode of
        # the CS-borne continuous read.  chip_mode tracks a stateful device mode selected by
        # an optional switch command.  All three are O(log(number of modes)) bits, independent
        # of the flash capacity.
        address_mode_bits = max(1, (address_mode_count - 1).bit_length())
        self.read_mode = read_mode = Signal(address_mode_bits, reset=0)
        self.burst_address_mode = burst_mode = Signal(address_mode_bits, reset=0)
        self.chip_address_mode = chip_mode = Signal(address_mode_bits, reset=0)

        request_byte_address = Cat(Constant(0, 2), bus.adr)
        mode_matches = []
        for mode in address_modes:
            mode_match = Constant(1)
            if mode.start_address is not None:
                mode_match = mode_match & (request_byte_address >= mode.start_address)
            if mode.end_address is not None and mode.end_address < (1 << len(request_byte_address)):
                mode_match = mode_match & (request_byte_address < mode.end_address)
            if mode.addr_bits < len(request_byte_address):
                mode_match = mode_match & (request_byte_address < (1 << mode.addr_bits))
            mode_matches.append(mode_match)

        selected_mode_expr = Constant(0)
        for mode_index in range(address_mode_count - 1, -1, -1):
            selected_mode_expr = Mux(mode_matches[mode_index], mode_index, selected_mode_expr)
        self.selected_address_mode = selected_mode = Signal.like(read_mode)
        self.read_address_supported = read_supported = Signal()
        supported_expression = mode_matches[0]
        for mode_match in mode_matches[1:]:
            supported_expression = supported_expression | mode_match
        self.comb += [
            selected_mode.eq(selected_mode_expr),
            read_supported.eq(supported_expression),
        ]

        read_cmd_code   = Signal(8)
        read_cmd_width  = Signal(4)
        read_cmd_mask   = Signal(8)
        read_addr_bits  = Signal(len(source.len))
        read_addr_width = Signal(4)
        read_addr_mask  = Signal(8)
        read_data_width = Signal(4)
        mode_switch_code    = Signal(8)
        mode_switch_width   = Signal(4)
        mode_switch_mask    = Signal(8)
        target_switch_required = Signal()
        self.comb += Case(read_mode, {
            mode_index: [
                read_cmd_code.eq(mode.read_opcode.code),
                read_cmd_width.eq(mode.cmd_width),
                read_cmd_mask.eq(cmd_oe_mask[mode.cmd_width]),
                read_addr_bits.eq(mode.addr_bits),
                read_addr_width.eq(mode.addr_width),
                read_addr_mask.eq(addr_oe_mask[mode.addr_width]),
                read_data_width.eq(mode.data_width),
                mode_switch_code.eq(mode.switch_opcode.code if mode.switch_opcode is not None else 0),
                mode_switch_width.eq(mode.switch_width),
                mode_switch_mask.eq(cmd_oe_mask[mode.switch_width]),
            ]
            for mode_index, mode in enumerate(address_modes)
        }).makedefault(0)
        self.comb += Case(selected_mode, {
            mode_index: target_switch_required.eq(mode.switch_opcode is not None)
            for mode_index, mode in enumerate(address_modes)
        }).makedefault(0)

        # Burst Control.
        burst_cs      = Signal()
        burst_adr     = Signal(len(bus.adr), reset_less=True)
        self.burst_timeout = burst_timeout = WaitTimer(MMAP_DEFAULT_TIMEOUT)

        write_mask = Signal(len(bus.sel))

        cmd_bits  = 8
        data_bits = 32

        self.clk_divisor = clk_divisor = CSRStorage(len(source.clk_div))

        self._default_dummy_bits = flash.dummy_cycles * flash.addr_width if flash.fast_mode else 0

        self._spi_dummy_bits = spi_dummy_bits = Signal(8)

        # The dummy phase is one transfer, whose length field is narrower than the register: limit
        # it to the largest whole number of dummy cycles that fits (instead of a silent modulo).
        max_dummy_bits  = ((2**len(source.len) - 1)//flash.addr_width)*flash.addr_width
        spi_dummy_len   = Signal(len(source.len))
        if self._default_dummy_bits > max_dummy_bits:
            raise ValueError(f"MMAP dummy bits ({self._default_dummy_bits}) above the transfer length limit ({max_dummy_bits}).")
        # Clamp against the address width of the mode currently being read.  The length field
        # itself is only six bits, while the CSR can hold eight.
        dummy_max_bits = [
            ((2**len(source.len) - 1)//mode.addr_width)*mode.addr_width
            for mode in address_modes
        ]
        self.comb += Case(read_mode, {
            mode_index: If(spi_dummy_bits > dummy_max,
                spi_dummy_len.eq(dummy_max),
            ).Else(
                spi_dummy_len.eq(spi_dummy_bits),
            )
            for mode_index, dummy_max in enumerate(dummy_max_bits)
        }).makedefault(0)

        if with_csr:
            self.dummy_bits = dummy_bits = CSRStorage(8, reset=self._default_dummy_bits)
            if clock_domain != "sys":
                self.specials += MultiReg(dummy_bits.storage, spi_dummy_bits, clock_domain)
            else:
                self.comb += spi_dummy_bits.eq(dummy_bits.storage)
        else:
            self.comb += spi_dummy_bits.eq(self._default_dummy_bits)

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
            program_cmd_width, program_addr_width, program_data_width, program_addr_bits = get_opcode_widths(flash.program_opcode)
            page_words = flash.page_size // (data_bits//8)
            if flash.page_size % (data_bits//8) == 0 and page_words & (page_words - 1) == 0:
                write_page_boundary = Signal()
                if page_words == 1:
                    self.comb += write_page_boundary.eq(1)
                else:
                    self.comb += write_page_boundary.eq(bus.adr[:log2_int(page_words)] == 0)
            else:
                write_page_boundary = Constant(0)
        else:
            write = Constant(0)

        # Flash writes: WREN before each program command, WIP polling after it.
        flash_write = (with_write == "csr")
        if flash_write:
            wip_poll        = Signal() # A program command was sent: poll WIP before the next command.
            wip_poll_return = Signal() # Continue with a program command after the poll.

        self.byte_count = byte_count = Signal(2, reset_less=True)

        self.comb += If(self.request, self.cs.eq(cs_mask))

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
                    If(read_supported,
                        NextValue(read_mode, selected_mode),
                        # A data-only continuation is legal only for the same address mode and the
                        # exact next word. A mode boundary starts a new command so the real high
                        # address and mode width are sent on the wire.
                        If(burst_cs & (bus.adr == burst_adr) &
                           (burst_mode == selected_mode) & ~write,
                            NextState("BURST-REQ")
                        # Otherwise initialize a new Burst, optionally after selecting the mode.
                        ).Else(
                            cs.eq(0),
                            If(target_switch_required & (chip_mode != selected_mode),
                                NextState("MODE-CMD")
                            ).Else(
                                NextState("BURST-CMD")
                            ),
                        ),
                    ).Else(
                        NextState("READ-ERROR"),
                    ),
                )
            )
        )

        # A read outside every declared address mode is rejected at the request boundary.  It
        # never starts SPI traffic and therefore cannot return an aliased low-address word.
        fsm.act("READ-ERROR",
            cs.eq(0),
            bus.ack.eq(1),
            bus.err.eq(1),
            NextState("IDLE"),
        )

        # Optional stateful address-mode selection.  This sequence is run only when the selected
        # region differs from the mode already known to be active on the chip; consecutive reads
        # in one region use the ordinary command/data burst path.
        fsm.act("MODE-CMD",
            cs.eq(1),
            source.valid.eq(1),
            source.data.eq(mode_switch_code),
            source.len.eq(cmd_bits),
            source.width.eq(mode_switch_width),
            source.mask.eq(mode_switch_mask),
            If(source.ready,
                NextState("MODE-RET"),
            )
        )
        fsm.act("MODE-RET",
            cs.eq(1),
            sink.ready.eq(1),
            If(sink.valid,
                NextState("MODE-END"),
            )
        )
        fsm.act("MODE-END",
            # Release CS for the PHY/chip minimum separation before the read command.
            cs.eq(0),
            NextValue(chip_mode, read_mode),
            NextState("BURST-CMD"),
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
                        # If CS is still active, Bus address matches previous Burst address and previous access was writing:
                        # Just continue the current Burst.
                        NextValue(write_mask, write_sel),
                        NextValue(self.data_write, write_dat),
                        If(burst_cs & (bus.adr == burst_adr) & write_sel[0] & write & ~write_page_boundary,
                            NextState("WRITE")
                        # Otherwise initialize a new Burst.
                        ).Else(
                            cs.eq(0),
                            NextState("PRE-BURST-CMD-WRITE"),
                        ),
                        NextValue(write, 1)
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
            source.data.eq(read_cmd_code), # send command.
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
                    source.data.eq(flash.program_opcode.code), # send command.
                    source.width.eq(program_cmd_width),
                    source.mask.eq(cmd_oe_mask[program_cmd_width]),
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
            source.data.eq(Cat(byte_count, bus.adr)), # send address.
            source.len.eq(read_addr_bits),
            NextValue(burst_cs, 1),
            NextValue(burst_adr, bus.adr),
            NextValue(burst_mode, read_mode),
            If(source.ready,
                NextState("ADDR-RET"),
            )
        )

        if with_write:
            fsm.act("BURST-ADDR",
                If(write_enabled & write,
                    source.width.eq(program_addr_width),
                    source.mask.eq(addr_oe_mask[program_addr_width]),
                    source.len.eq(program_addr_bits),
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
            source.width.eq(read_data_width),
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
                source.width.eq(program_data_width),
                source.mask.eq(oe_mask[program_data_width]),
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
                    source.width.eq(program_cmd_width),
                    source.mask.eq(cmd_oe_mask[program_cmd_width]),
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
                    source.width.eq(program_cmd_width),
                    source.mask.eq(cmd_oe_mask[program_cmd_width]),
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
                    source.width.eq(program_cmd_width),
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
