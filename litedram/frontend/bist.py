#
# This file is part of LiteDRAM.
#
# Copyright (c) 2016-2019 Florent Kermarrec <florent@enjoy-digital.fr>
# Copyright (c) 2016 Tim 'mithro' Ansell <mithro@mithis.com>
# SPDX-License-Identifier: BSD-2-Clause

"""Built In Self Test (BIST) modules for testing LiteDRAM functionality."""

from functools import reduce
from math import ceil
from operator import xor

from migen import *

from litex.soc.interconnect import stream
from litex.soc.interconnect.csr import *

from litedram.common import LiteDRAMNativePort
from litedram.frontend.axi import LiteDRAMAXIPort
from litedram.frontend.dma import LiteDRAMDMAWriter, LiteDRAMDMAReader

# LFSR ---------------------------------------------------------------------------------------------

class LFSR(Module):
    """Linear-Feedback Shift Register to generate a pseudo-random sequence.

    Parameters
    ----------
    n_out : int
        Width of the output data signal.
    n_state : int
        LFSR internal state
    taps : list of int
        LFSR taps (from polynom)

    Attributes
    ----------
    o : out
        Output data
    """
    def __init__(self, n_out, n_state, taps):
        self.o = Signal(n_out)

        # # #

        state  = Signal(n_state)
        curval = [state[i] for i in range(n_state)]
        curval += [0]*(n_out - n_state)
        for i in range(n_out):
            nv = ~reduce(xor, [curval[tap] for tap in taps])
            curval.insert(0, nv)
            curval.pop()

        self.sync += state.eq(Cat(*curval[:n_state]))
        self.comb += self.o.eq(Cat(*curval))

# Counter ------------------------------------------------------------------------------------------

class Counter(Module):
    """Simple incremental counter.

    Parameters
    ----------
    n_out : int
        Width of the output data signal.

    Attributes
    ----------
    o : out
        Output data
    """
    def __init__(self, n_out):
        self.o = Signal(n_out)

        # # #

        self.sync += self.o.eq(self.o + 1)

# Generator ----------------------------------------------------------------------------------------

@CEInserter()
class Generator(Module):
    """Address/Data Generator.

    Parameters
    ----------
    n_out : int
        Width of the output data signal.

    Attributes
    ----------
    random_enable : in
        Enable Random (LFSR)

    o : out
        Output data
    """
    def __init__(self, n_out, n_state, taps):
        self.random_enable = Signal()
        self.o = Signal(n_out)

        # # #

        lfsr  = LFSR(n_out, n_state, taps)
        count = Counter(n_out)
        self.submodules += lfsr, count

        self.comb += \
            If(self.random_enable,
                self.o.eq(lfsr.o)
            ).Else(
                self.o.eq(count.o)
            )


def get_ashift_awidth(dram_port):
    if isinstance(dram_port, LiteDRAMNativePort):
        ashift = log2_int(dram_port.data_width//8)
        awidth = dram_port.address_width + ashift
    elif isinstance(dram_port, LiteDRAMAXIPort):
        ashift = log2_int(dram_port.data_width//8)
        awidth = dram_port.address_width
    else:
        raise NotImplementedError
    return ashift, awidth

# _LiteDRAMBISTGenerator ---------------------------------------------------------------------------

@ResetInserter()
class _LiteDRAMBISTGenerator(Module):
    def __init__(self, dram_port):
        ashift, awidth = get_ashift_awidth(dram_port)
        self.start       = Signal()
        self.done        = Signal()
        self.base        = Signal(awidth)
        self.end         = Signal(awidth)
        self.length      = Signal(awidth)
        self.random_data = Signal()
        self.random_addr = Signal()
        self.ticks       = Signal(32)

        self.run_cascade_in  = Signal(reset=1)
        self.run_cascade_out = Signal()

        # # #

        # Data / Address generators ----------------------------------------------------------------
        data_gen = Generator(31, n_state=31, taps=[27, 30]) # PRBS31
        addr_gen = Generator(31, n_state=31, taps=[27, 30])
        self.submodules += data_gen, addr_gen
        self.comb += data_gen.random_enable.eq(self.random_data)
        self.comb += addr_gen.random_enable.eq(self.random_addr)

        # mask random address to the range <base, end), range size must be power of 2. base/end are
        # in bytes and the random address is a port word offset: mask with the range size in words.
        addr_mask = Signal(awidth)
        self.comb += addr_mask.eq(((self.end - self.base) >> ashift) - 1)

        # DMA --------------------------------------------------------------------------------------
        dma = LiteDRAMDMAWriter(dram_port)
        self.submodules += dma

        cmd_counter = Signal(dram_port.address_width, reset_less=True)

        # Data / Address FSM -----------------------------------------------------------------------
        fsm = FSM(reset_state="IDLE")
        self.submodules += fsm
        fsm.act("IDLE",
            If(self.start,
                NextValue(cmd_counter, 0),
                NextState("RUN")
            ),
            NextValue(self.ticks, 0)
        )
        fsm.act("WAIT",
            If(self.run_cascade_in,
                NextState("RUN")
            )
        )
        fsm.act("RUN",
            dma.sink.valid.eq(1),
            If(dma.sink.ready,
                self.run_cascade_out.eq(1),
                data_gen.ce.eq(1),
                addr_gen.ce.eq(1),
                NextValue(cmd_counter, cmd_counter + 1),
                If(cmd_counter == (self.length[ashift:] - 1),
                    NextState("AWAIT_FIFO_EMPTY")
                ).Elif(~self.run_cascade_in,
                    NextState("WAIT")
                )
            ),
            NextValue(self.ticks, self.ticks + 1)
        )
        fsm.act("AWAIT_FIFO_EMPTY",
            If(~dma.fifo.source.valid,
                NextState("DONE"),
            ),
        )
        fsm.act("DONE",
            self.run_cascade_out.eq(1),
            self.done.eq(1)
        )

        if isinstance(dram_port, LiteDRAMNativePort): # addressing in dwords
            dma_sink_addr = dma.sink.address
        elif isinstance(dram_port, LiteDRAMAXIPort):  # addressing in bytes
            dma_sink_addr = dma.sink.address[ashift:]
        else:
            raise NotImplementedError

        self.comb += dma_sink_addr.eq(self.base[ashift:] + (addr_gen.o & addr_mask))
        self.comb += dma.sink.data.eq(
            Replicate(
                data_gen.o,
                ceil(dram_port.data_width / len(data_gen.o)),
            )[:dram_port.data_width],
        )


@ResetInserter()
class _LiteDRAMPatternGenerator(Module):
    """Write a fixed pattern to DRAM.

    `init` is a list of `(address, data)`, one per write, in this order. Unlike the BIST
    `base`/`end`/`length` (in bytes), the address is in `dram_port` words (`dram_port.data_width`
    bits each) and the data is a full port word.
    """
    def __init__(self, dram_port, init=[]):
        ashift, awidth = get_ashift_awidth(dram_port)
        self.start  = Signal()
        self.done   = Signal()
        self.ticks  = Signal(32)

        self.run_cascade_in  = Signal(reset=1)
        self.run_cascade_out = Signal()

        # # #

        # Data / Address pattern -------------------------------------------------------------------
        addr_init, data_init = zip(*init)
        addr_mem = Memory(dram_port.address_width, len(addr_init), init=addr_init)
        data_mem = Memory(dram_port.data_width,    len(data_init), init=data_init)
        addr_port = addr_mem.get_port(async_read=True)
        data_port = data_mem.get_port(async_read=True)
        self.specials += addr_mem, data_mem, addr_port, data_port

        # DMA --------------------------------------------------------------------------------------
        dma = LiteDRAMDMAWriter(dram_port)
        self.submodules += dma

        cmd_counter = Signal(dram_port.address_width, reset_less=True)

        # Data / Address FSM -----------------------------------------------------------------------
        fsm = FSM(reset_state="IDLE")
        self.submodules += fsm
        fsm.act("IDLE",
            If(self.start,
                NextValue(cmd_counter, 0),
                NextState("RUN")
            ),
            NextValue(self.ticks, 0)
        )
        fsm.act("WAIT",
            If(self.run_cascade_in,
                NextState("RUN")
            )
        )
        fsm.act("RUN",
            dma.sink.valid.eq(1),
            If(dma.sink.ready,
                self.run_cascade_out.eq(1),
                NextValue(cmd_counter, cmd_counter + 1),
                If(cmd_counter == (len(init) - 1),
                    NextState("DONE")
                ).Elif(~self.run_cascade_in,
                    NextState("WAIT")
                )
            ),
            NextValue(self.ticks, self.ticks + 1)
        )
        fsm.act("DONE",
            self.run_cascade_out.eq(1),
            self.done.eq(1)
        )

        if isinstance(dram_port, LiteDRAMNativePort): # addressing in dwords
            dma_sink_addr = dma.sink.address
        elif isinstance(dram_port, LiteDRAMAXIPort):  # addressing in bytes
            dma_sink_addr = dma.sink.address[ashift:]
        else:
            raise NotImplementedError

        self.comb += [
            addr_port.adr.eq(cmd_counter),
            dma_sink_addr.eq(addr_port.dat_r),
            data_port.adr.eq(cmd_counter),
            dma.sink.data.eq(data_port.dat_r),
        ]

# LiteDRAMBISTGenerator ----------------------------------------------------------------------------

class LiteDRAMBISTGenerator(Module, AutoCSR):
    """DRAM memory pattern generator.

    Attributes
    ----------
    reset : in
        Reset the module.

    start : in
        Start the generation.

    done : out
        The module has completed writing the pattern.

    base : in
        DRAM byte address to start from (aligned to the port data width).

    end : in
        Max DRAM byte address.

    length : in
        Number of bytes to write (a multiple of the port data width in bytes).

    random_data : in
        Enable random data (LFSR)

    random_addr : in
        Enable random address (LFSR). Wrapped to (end - base), so may not be unique.

    ticks : out
        Duration of the generation.
    """
    def __init__(self, dram_port):
        ashift, awidth = get_ashift_awidth(dram_port)
        self.reset       = CSR()
        self.start       = CSR()
        self.done        = CSRStatus()
        self.base        = CSRStorage(awidth)
        self.end         = CSRStorage(awidth)
        self.length      = CSRStorage(awidth)
        self.random      = CSRStorage(fields=[
            CSRField("data", size=1),
            CSRField("addr", size=1),
        ])
        self.ticks       = CSRStatus(32)

        # # #

        clock_domain = dram_port.clock_domain

        core = _LiteDRAMBISTGenerator(dram_port)
        core = ClockDomainsRenamer(clock_domain)(core)
        self.submodules.core = core

        if clock_domain != "sys":
            control_layout = [
                ("reset", 1),
                ("start", 1),
                ("base",   awidth),
                ("end",    awidth),
                ("length", awidth),
                ("random_data", 1),
                ("random_addr", 1),
            ]
            status_layout = [
                ("done",  1),
                ("ticks", 32),
            ]
            control_cdc = stream.AsyncFIFO(control_layout)
            control_cdc = ClockDomainsRenamer({"write" : "sys", "read": clock_domain})(control_cdc)
            status_cdc  = stream.AsyncFIFO(status_layout)
            status_cdc  = ClockDomainsRenamer({"write" : clock_domain, "read": "sys"})(status_cdc)
            self.submodules += control_cdc, status_cdc
            # Control CDC In
            self.comb += [
                control_cdc.sink.valid.eq(self.reset.wr_stb | self.start.wr_stb),
                control_cdc.sink.reset.eq(self.reset.wr_stb),
                control_cdc.sink.start.eq(self.start.wr_stb),
                control_cdc.sink.base.eq(self.base.storage),
                control_cdc.sink.end.eq(self.end.storage),
                control_cdc.sink.length.eq(self.length.storage),
                control_cdc.sink.random_data.eq(self.random.fields.data),
                control_cdc.sink.random_addr.eq(self.random.fields.addr),
            ]
            # Control CDC Out
            self.comb += [
                control_cdc.source.ready.eq(1),
                core.reset.eq(control_cdc.source.valid & control_cdc.source.reset),
                core.start.eq(control_cdc.source.valid & control_cdc.source.start),
            ]
            sync = getattr(self.sync, clock_domain)
            sync += [
                If(control_cdc.source.valid,
                    core.base.eq(control_cdc.source.base),
                    core.end.eq(control_cdc.source.end),
                    core.length.eq(control_cdc.source.length),
                    core.random_data.eq(control_cdc.source.random_data),
                    core.random_addr.eq(control_cdc.source.random_addr),
                )
            ]
            # Status CDC In
            self.comb += [
                status_cdc.sink.valid.eq(1),
                status_cdc.sink.done.eq(core.done),
                status_cdc.sink.ticks.eq(core.ticks),
            ]
            # Status CDC Out
            self.comb += status_cdc.source.ready.eq(1)
            self.sync += [
                If(status_cdc.source.valid,
                    self.done.status.eq(status_cdc.source.done),
                    self.ticks.status.eq(status_cdc.source.ticks),
                )
            ]
        else:
            self.comb += [
                core.reset.eq(self.reset.wr_stb),
                core.start.eq(self.start.wr_stb),
                self.done.status.eq(core.done),
                core.base.eq(self.base.storage),
                core.end.eq(self.end.storage),
                core.length.eq(self.length.storage),
                core.random_data.eq(self.random.fields.data),
                core.random_addr.eq(self.random.fields.addr),
                self.ticks.status.eq(core.ticks)
            ]

# BISTErrorRecorder --------------------------------------------------------------------------------

def bist_error_layout(addr_width, data_width, seq_width=32, round_width=8):
    """Layout of one recorded comparison failure.

    Every effective (real) comparison that fails is captured with the exact information the
    checker had at that moment, in real access order:

    is_first : 1 only for the first failure ever retained (the earliest documented fault), so a
               caller draining the FIFO can tell which record is the oldest surviving one.
    sequence : index of the effective comparison within its round (0-based), i.e. the real access
               order; repeated accesses to the same address get distinct, increasing sequences.
    round    : round identifier in which the failure happened, so records from two successive
               runs stay distinguishable even when the previous round has not been drained yet.
    address  : word address that was read.
    expected : value the checker expected.
    actual   : raw value read back. A later, recovered access never overwrites this: the record
               keeps the value that actually failed.
    """
    return [
        ("is_first", 1),
        ("sequence", seq_width),
        ("round",    round_width),
        ("address",  addr_width),
        ("expected", data_width),
        ("actual",   data_width),
    ]


class BISTErrorRecorder(Module):
    """Order-preserving record of BIST comparison failures.

    The checker reports every mismatch through ``record`` (a stream endpoint whose payload carries
    the address, expected and actual values), pulsed for exactly one clock cycle per failure. The
    recorder stores it.

    The recorder keeps:

    * The full, exact number of failures observed (``total_errors``) even when the bounded detail
      buffer is full, plus the number of failures for the current round (``round_errors``).
    * A bounded, first-in-first-out detail buffer. When it fills, the newest failures are dropped
      while the oldest records (and the very first fault) are preserved; ``overflow`` and
      ``dropped`` let the caller tell which part of the detail data is missing.
    * The earliest documented fault, also exposed directly through ``first_*`` so it can be
      reviewed with a single read without draining the FIFO.
    * A round identifier stamped into every record, so failures from successive runs remain
      distinguishable while unconsumed records of the previous round are still present.

    Parameters
    ----------
    addr_width : int
        Width, in bits, of the recorded word address.
    data_width : int
        Width, in bits, of the expected/actual data words.
    depth : int
        Number of detail records that can be retained.
    seq_width : int
        Width of the per-round effective-comparison sequence counter.
    round_width : int
        Width of the round identifier (wraps modulo 2**round_width).

    Attributes
    ----------
    clear : in
        Synchronously flush every retained record and reset the totals, round counter, overflow
        state and first-fault snapshot. ``clear`` takes precedence over ``start`` and ``record``
        in the same cycle, so the relative ordering of clear and starting another round is exact.
    start : in
        Begin a new round: the round identifier advances and the per-round sequence/error counters
        reset. It never touches retained records, totals or the first-fault snapshot; an
        unconsumed failure is not changed by the same address being read again in the new round.
    record : sink
        One payload per failure. Drive ``record.valid`` for one cycle on a mismatch and provide
        ``address``/``expected``/``actual``. A recovered (matching) access is simply not reported
        and never replaces a previously stored value.
    source : source
        First-in-first-out retained records. Pulse ``source.ready`` to consume the oldest record.
        Records stay available until consumed or cleared.
    total_errors : out
        Number of failures observed since the last clear, including failures whose detail record
        had to be dropped. Always exact regardless of the buffer capacity.
    round_errors : out
        Number of failures observed in the current round (reset by ``start``).
    round_id : out
        Identifier of the current round, also stamped into every retained record.
    comparisons : out
        Number of effective comparisons observed in the current round (real access order).
    stored : out
        Number of detail records currently held in the buffer.
    overflow : out
        Sticky: set to 1 as soon as a failure could not be stored because the buffer was full,
        cleared only by ``clear``.
    dropped : out
        Number of failures since the last clear whose detail record was lost to a full buffer.
    has_first : out
        1 when a first (earliest) fault snapshot is available.
    first_sequence / first_round / first_address / first_expected / first_actual : out
        Snapshot of the earliest documented fault, preserved across rounds and overflow and reset
        only by ``clear``.
    """
    def __init__(self, addr_width, data_width, depth=16, seq_width=32, round_width=8):
        assert depth >= 1
        layout      = bist_error_layout(addr_width, data_width, seq_width, round_width)
        self.layout = layout

        # Control / data interfaces ----------------------------------------------------------------
        self.clear  = Signal()
        self.start  = Signal()
        # Pulse ``compare`` for one cycle on every effective comparison (matching or not), so the
        # recorded ``sequence`` follows the real access order including successful accesses.
        self.compare = Signal()
        self.record = stream.Endpoint([
            ("address",  addr_width),
            ("expected", data_width),
            ("actual",   data_width),
        ])
        self.source = stream.Endpoint(layout)

        # Status -----------------------------------------------------------------------------------
        self.total_errors   = Signal(32)
        self.round_errors   = Signal(32)
        self.round_id       = Signal(round_width)
        self.comparisons    = Signal(seq_width)
        self.stored         = Signal(max=depth + 1)
        self.overflow       = Signal()
        self.dropped        = Signal(32)
        self.has_first      = Signal()
        self.first_sequence = Signal(seq_width)
        self.first_round    = Signal(round_width)
        self.first_address  = Signal(addr_width)
        self.first_expected = Signal(data_width)
        self.first_actual   = Signal(data_width)

        # # #

        # Bounded first-in-first-out detail buffer implemented as a register ring so it has true
        # first-word-fall-through behavior with no RAM read latency. Writes are accepted only while
        # there is room: on overflow the newest failure is dropped (and counted) while the oldest
        # records, hence the earliest fault, are preserved. Clear resets the pointers, which empties
        # the ring without having to explicitly drain every slot.
        entries = {name: Array(Signal(width, name=f"err_{name}") for _ in range(depth))
                   for name, width in layout}
        produce    = Signal(max=depth)
        consume    = Signal(max=depth)
        level      = Signal(max=depth + 1)
        full       = Signal()
        empty      = Signal()
        head_valid = Signal()
        self.comb += [
            full.eq(level == depth),
            empty.eq(level == 0),
            self.stored.eq(level),
        ]

        # A mismatch is presented for a single cycle. It is stored only while the ring has room.
        firing      = Signal()
        store_event = Signal()
        drop_event  = Signal()
        drain_event = Signal()
        self.comb += [
            firing.eq(self.record.valid),
            store_event.eq(firing & ~full),
            drop_event.eq(firing & full),
            drain_event.eq(head_valid & self.source.ready),
            self.record.ready.eq(1),
        ]

        # "first" marker, captured before has_first is updated this cycle.
        is_first = Signal()
        self.comb += is_first.eq(~self.has_first)

        # Head (oldest entry) is driven combinationally from the read pointer.
        self.comb += [
            self.source.valid.eq(head_valid),
            self.source.is_first.eq(entries["is_first"][consume]),
            self.source.sequence.eq(entries["sequence"][consume]),
            self.source.round.eq(entries["round"][consume]),
            self.source.address.eq(entries["address"][consume]),
            self.source.expected.eq(entries["expected"][consume]),
            self.source.actual.eq(entries["actual"][consume]),
        ]

        # Values written into the slot at ``produce`` on an accepted store.
        slot_values = {
            "is_first": is_first,
            "sequence": self.comparisons,
            "round":    self.round_id,
            "address":  self.record.address,
            "expected": self.record.expected,
            "actual":   self.record.actual,
        }

        self.sync += [
            # Clear has the highest priority: empty the ring and reset all accounting. It takes
            # precedence over ``start``/``record`` asserted in the same cycle.
            If(self.clear,
                produce.eq(0),
                consume.eq(0),
                level.eq(0),
                head_valid.eq(0),
                self.total_errors.eq(0),
                self.round_errors.eq(0),
                self.round_id.eq(0),
                self.comparisons.eq(0),
                self.overflow.eq(0),
                self.dropped.eq(0),
                self.has_first.eq(0),
            ).Else(
                # Starting a new round only refreshes round-scoped state; retained history and the
                # first-fault snapshot are preserved.
                If(self.start,
                    self.round_id.eq(self.round_id + 1),
                    self.round_errors.eq(0),
                    self.comparisons.eq(0),
                ),
                # Store the failure into the ring when there is room.
                If(store_event,
                    produce.eq(produce + 1),
                    level.eq(level + 1),
                    head_valid.eq(1),
                    [entries[name][produce].eq(value) for name, value in slot_values.items()],
                ),
                # Pop the oldest entry when the caller drains it.
                If(drain_event,
                    consume.eq(consume + 1),
                    If(store_event,
                        level.eq(level)
                    ).Else(
                        level.eq(level - 1),
                        If(level == 1, head_valid.eq(0)),
                    ),
                ),
                # Every effective comparison (matching or not) advances the real access-order
                # sequence, so a failure is stamped with its position among all accesses.
                If(self.compare,
                    self.comparisons.eq(self.comparisons + 1),
                ),
                # A mismatch additionally advances the exact error totals, regardless of whether
                # the detail record fits in the bounded ring.
                If(firing,
                    self.total_errors.eq(self.total_errors + 1),
                    If(self.start,
                        self.round_errors.eq(1)
                    ).Else(
                        self.round_errors.eq(self.round_errors + 1)
                    ),
                    # First-fault snapshot is kept forever (until clear).
                    If(~self.has_first,
                        self.has_first.eq(1),
                        self.first_sequence.eq(self.comparisons),
                        self.first_round.eq(self.round_id),
                        self.first_address.eq(self.record.address),
                        self.first_expected.eq(self.record.expected),
                        self.first_actual.eq(self.record.actual),
                    ),
                    If(drop_event,
                        self.overflow.eq(1),
                        self.dropped.eq(self.dropped + 1),
                    ),
                ),
            )
        ]

# _LiteDRAMBISTChecker -----------------------------------------------------------------------------

@ResetInserter()
class _LiteDRAMBISTChecker(Module, AutoCSR):
    def __init__(self, dram_port, fifo_depth=16, recorder_depth=16):
        ashift, awidth = get_ashift_awidth(dram_port)
        self.start       = Signal()
        self.done        = Signal()
        self.base        = Signal(awidth)
        self.end         = Signal(awidth)
        self.length      = Signal(awidth)
        self.random_data = Signal()
        self.random_addr = Signal()
        self.ticks       = Signal(32)
        self.errors      = Signal(32)

        self.run_cascade_in  = Signal(reset=1)
        self.run_cascade_out = Signal()

        # # #

        # Data / Address generators ----------------------------------------------------------------
        data_gen = Generator(31, n_state=31, taps=[27, 30]) # PRBS31
        addr_gen = Generator(31, n_state=31, taps=[27, 30])
        self.submodules += data_gen, addr_gen
        self.comb += data_gen.random_enable.eq(self.random_data)
        self.comb += addr_gen.random_enable.eq(self.random_addr)

        # mask random address to the range <base, end), range size must be power of 2. base/end are
        # in bytes and the random address is a port word offset: mask with the range size in words.
        addr_mask = Signal(awidth)
        self.comb += addr_mask.eq(((self.end - self.base) >> ashift) - 1)

        # DMA --------------------------------------------------------------------------------------
        dma = LiteDRAMDMAReader(dram_port, fifo_depth=fifo_depth)
        self.submodules += dma

        # Address FSM ------------------------------------------------------------------------------
        cmd_counter = Signal(dram_port.address_width, reset_less=True)

        cmd_fsm = FSM(reset_state="IDLE")
        self.submodules += cmd_fsm
        cmd_fsm.act("IDLE",
            If(self.start,
                NextValue(cmd_counter, 0),
                NextState("WAIT")
            )
        )
        cmd_fsm.act("WAIT",
            If(self.run_cascade_in,
                NextState("RUN")
            )
        )
        cmd_fsm.act("RUN",
            dma.sink.valid.eq(1),
            If(dma.sink.ready,
                self.run_cascade_out.eq(1),
                addr_gen.ce.eq(1),
                NextValue(cmd_counter, cmd_counter + 1),
                If(cmd_counter == (self.length[ashift:] - 1),
                    NextState("DONE")
                ).Elif(~self.run_cascade_in,
                    NextState("WAIT")
                )
            )
        )
        cmd_fsm.act("DONE")

        if isinstance(dram_port, LiteDRAMNativePort): # addressing in dwords
            dma_sink_addr = dma.sink.address
        elif isinstance(dram_port, LiteDRAMAXIPort):  # addressing in bytes
            dma_sink_addr = dma.sink.address[ashift:]
        else:
            raise NotImplementedError

        self.comb += dma_sink_addr.eq(self.base[ashift:] + (addr_gen.o & addr_mask))

        # Order-preserving address path. The DMA reader only returns data, so shadow every accepted
        # read request in a FIFO of the same depth. The address at its head is the one that produced
        # the word at the head of the DMA result FIFO, giving each effective comparison its real
        # access order and address.
        addr_fifo = stream.SyncFIFO([("address", dram_port.address_width)], fifo_depth)
        self.submodules += addr_fifo
        self.comb += [
            addr_fifo.sink.valid.eq(dma.sink.valid & dma.sink.ready),
            addr_fifo.sink.address.eq(dma_sink_addr),
        ]

        # Error recorder: full per-failure detail (order, address, expected, raw read-back), exact
        # totals, overflow accounting and round tagging. A new run starts a fresh round.
        recorder = BISTErrorRecorder(
            addr_width = dram_port.address_width,
            data_width = dram_port.data_width,
            depth      = recorder_depth,
        )
        self.submodules.recorder = recorder
        self.comb += recorder.start.eq(self.start)

        # Data FSM ---------------------------------------------------------------------------------
        data_counter = Signal(dram_port.address_width, reset_less=True)

        expected_data = Signal(dram_port.data_width)
        self.comb += expected_data.eq(Replicate(
            data_gen.o,
            ceil(dram_port.data_width / len(data_gen.o)),
        )[:dram_port.data_width])
        mismatch = Signal()
        self.comb += mismatch.eq(dma.source.valid & (dma.source.data != expected_data))

        data_fsm = FSM(reset_state="IDLE")
        self.submodules += data_fsm
        data_fsm.act("IDLE",
            If(self.start,
                NextValue(data_counter, 0),
                NextValue(self.errors, 0),
                NextState("RUN")
            ),
            NextValue(self.ticks, 0)
        )

        data_fsm.act("RUN",
            dma.source.ready.eq(1),
            addr_fifo.source.ready.eq(dma.source.valid),
            If(dma.source.valid,
                data_gen.ce.eq(1),
                NextValue(data_counter, data_counter + 1),
                If(mismatch,
                    NextValue(self.errors, self.errors + 1)
                ),
                If(data_counter == (self.length[ashift:] - 1),
                    NextState("DONE")
                )
            ),
            NextValue(self.ticks, self.ticks + 1)
        )
        data_fsm.act("DONE",
            self.done.eq(1)
        )

        # Capture every mismatch with the real address and the raw value that failed. A recovered
        # (matching) access is not reported and never replaces a previously stored record.
        self.comb += [
            recorder.compare.eq(dma.source.valid),
            recorder.record.valid.eq(mismatch),
            recorder.record.address.eq(addr_fifo.source.address),
            recorder.record.expected.eq(expected_data),
            recorder.record.actual.eq(dma.source.data),
        ]

@ResetInserter()
class _LiteDRAMPatternChecker(Module, AutoCSR):
    """Read a fixed pattern from DRAM and count the mismatches.

    `init` is a list of `(address, data)`, one per read, in this order. Unlike the BIST
    `base`/`end`/`length` (in bytes), the address is in `dram_port` words (`dram_port.data_width`
    bits each) and the data is the expected full port word.
    """
    def __init__(self, dram_port, init=[], recorder_depth=16):
        ashift, awidth = get_ashift_awidth(dram_port)
        self.start  = Signal()
        self.done   = Signal()
        self.ticks  = Signal(32)
        self.errors = Signal(32)

        self.run_cascade_in  = Signal(reset=1)
        self.run_cascade_out = Signal()

        # # #

        # Data / Address pattern -------------------------------------------------------------------
        addr_init, data_init = zip(*init)
        addr_mem = Memory(dram_port.address_width, len(addr_init), init=addr_init)
        data_mem = Memory(dram_port.data_width,    len(data_init), init=data_init)
        addr_port = addr_mem.get_port(async_read=True)
        data_port = data_mem.get_port(async_read=True)
        self.specials += addr_mem, data_mem, addr_port, data_port

        # DMA --------------------------------------------------------------------------------------
        dma = LiteDRAMDMAReader(dram_port)
        self.submodules += dma

        # Address FSM ------------------------------------------------------------------------------
        cmd_counter = Signal(dram_port.address_width, reset_less=True)

        cmd_fsm = FSM(reset_state="IDLE")
        self.submodules += cmd_fsm
        cmd_fsm.act("IDLE",
            If(self.start,
                NextValue(cmd_counter, 0),
                If(self.run_cascade_in,
                    NextState("RUN")
                ).Else(
                    NextState("WAIT")
                )
            )
        )
        cmd_fsm.act("WAIT",
            If(self.run_cascade_in,
                NextState("RUN")
            ),
            NextValue(self.ticks, self.ticks + 1)
        )
        cmd_fsm.act("RUN",
            dma.sink.valid.eq(1),
            If(dma.sink.ready,
                self.run_cascade_out.eq(1),
                NextValue(cmd_counter, cmd_counter + 1),
                If(cmd_counter == (len(init) - 1),
                    NextState("DONE")
                ).Elif(~self.run_cascade_in,
                    NextState("WAIT")
                )
            )
        )
        cmd_fsm.act("DONE")

        if isinstance(dram_port, LiteDRAMNativePort): # addressing in dwords
            dma_sink_addr = dma.sink.address
        elif isinstance(dram_port, LiteDRAMAXIPort):  # addressing in bytes
            dma_sink_addr = dma.sink.address[ashift:]
        else:
            raise NotImplementedError

        self.comb += [
            addr_port.adr.eq(cmd_counter),
            dma_sink_addr.eq(addr_port.dat_r),
        ]

        # Order-preserving address path: shadow each accepted read request so the returned word can
        # be paired with its real address, independent of the outstanding-request latency.
        addr_fifo = stream.SyncFIFO([("address", dram_port.address_width)], len(init) or 1)
        self.submodules += addr_fifo
        self.comb += [
            addr_fifo.sink.valid.eq(dma.sink.valid & dma.sink.ready),
            addr_fifo.sink.address.eq(dma_sink_addr),
        ]

        # Error recorder with full per-failure detail, exact totals, overflow accounting and rounds.
        recorder = BISTErrorRecorder(
            addr_width = dram_port.address_width,
            data_width = dram_port.data_width,
            depth      = recorder_depth,
        )
        self.submodules.recorder = recorder
        self.comb += recorder.start.eq(self.start)

        # Data FSM ---------------------------------------------------------------------------------
        data_counter = Signal(dram_port.address_width, reset_less=True)

        expected_data = Signal.like(dma.source.data)
        mismatch = Signal()
        self.comb += mismatch.eq(dma.source.valid & (dma.source.data != expected_data))
        self.comb += [
            data_port.adr.eq(data_counter),
            expected_data.eq(data_port.dat_r),
        ]

        data_fsm = FSM(reset_state="IDLE")
        self.submodules += data_fsm
        data_fsm.act("IDLE",
            If(self.start,
                NextValue(data_counter, 0),
                NextValue(self.errors, 0),
                NextState("RUN")
            ),
            NextValue(self.ticks, 0)
        )

        data_fsm.act("RUN",
            dma.source.ready.eq(1),
            addr_fifo.source.ready.eq(dma.source.valid),
            If(dma.source.valid,
                NextValue(data_counter, data_counter + 1),
                If(mismatch,
                    NextValue(self.errors, self.errors + 1)
                ),
                If(data_counter == (len(init) - 1),
                    NextState("DONE")
                )
            ),
            NextValue(self.ticks, self.ticks + 1)
        )
        data_fsm.act("DONE",
            self.done.eq(1)
        )

        # Capture every mismatch with its real address and the raw value that failed.
        self.comb += [
            recorder.compare.eq(dma.source.valid),
            recorder.record.valid.eq(mismatch),
            recorder.record.address.eq(addr_fifo.source.address),
            recorder.record.expected.eq(expected_data),
            recorder.record.actual.eq(dma.source.data),
        ]

# LiteDRAMBISTChecker ------------------------------------------------------------------------------

class LiteDRAMBISTChecker(Module, AutoCSR):
    """DRAM memory pattern checker.

    Parameters
    ----------
    dram_port : port
        Port on the DRAM memory controller to read from (Native or AXI).

    fifo_depth : int
        How many read requests can be outstanding at once (depth of the DMA reader FIFOs).

    Attributes
    ----------
    reset : in
        Reset the module
    start : in
        Start the checking

    done : out
        The module has completed checking

    base : in
        DRAM byte address to start from (aligned to the port data width).
    end : in
        Max DRAM byte address.
    length : in
        Number of bytes to check (a multiple of the port data width in bytes).

    random_data : in
        Enable random data (LFSR)
    random_addr : in
        Enable random address (LFSR). Wrapped to (end - base), so may not be unique.

    ticks: out
        Duration of the check.

    errors : out
        Number of DRAM words which don't match.
    """
    def __init__(self, dram_port, fifo_depth=16):
        ashift, awidth = get_ashift_awidth(dram_port)
        self.reset       = CSR()
        self.start       = CSR()
        self.done        = CSRStatus()
        self.base        = CSRStorage(awidth)
        self.end         = CSRStorage(awidth)
        self.length      = CSRStorage(awidth)
        self.random      = CSRStorage(fields=[
            CSRField("data", size=1),
            CSRField("addr", size=1),
        ])
        self.ticks       = CSRStatus(32)
        self.errors      = CSRStatus(32)

        # # #

        clock_domain = dram_port.clock_domain

        core = _LiteDRAMBISTChecker(dram_port, fifo_depth=fifo_depth)
        core = ClockDomainsRenamer(clock_domain)(core)
        self.submodules.core = core

        if clock_domain != "sys":
            control_layout = [
                ("reset", 1),
                ("start", 1),
                ("base",   awidth),
                ("end",    awidth),
                ("length", awidth),
                ("random_data", 1),
                ("random_addr", 1),
            ]
            status_layout = [
                ("done",    1),
                ("ticks",  32),
                ("errors", 32),
            ]
            control_cdc = stream.AsyncFIFO(control_layout)
            control_cdc = ClockDomainsRenamer({"write" : "sys", "read": clock_domain})(control_cdc)
            status_cdc  = stream.AsyncFIFO(status_layout)
            status_cdc  = ClockDomainsRenamer({"write" : clock_domain, "read": "sys"})(status_cdc)
            self.submodules += control_cdc, status_cdc
            # Control CDC In
            self.comb += [
                control_cdc.sink.valid.eq(self.reset.wr_stb | self.start.wr_stb),
                control_cdc.sink.reset.eq(self.reset.wr_stb),
                control_cdc.sink.start.eq(self.start.wr_stb),
                control_cdc.sink.base.eq(self.base.storage),
                control_cdc.sink.end.eq(self.end.storage),
                control_cdc.sink.length.eq(self.length.storage),
                control_cdc.sink.random_data.eq(self.random.fields.data),
                control_cdc.sink.random_addr.eq(self.random.fields.addr),
            ]
            # Control CDC Out
            self.comb += [
                control_cdc.source.ready.eq(1),
                core.reset.eq(control_cdc.source.valid & control_cdc.source.reset),
                core.start.eq(control_cdc.source.valid & control_cdc.source.start),
            ]
            sync = getattr(self.sync, clock_domain)
            sync += [
                If(control_cdc.source.valid,
                    core.base.eq(control_cdc.source.base),
                    core.end.eq(control_cdc.source.end),
                    core.length.eq(control_cdc.source.length),
                    core.random_data.eq(control_cdc.source.random_data),
                    core.random_addr.eq(control_cdc.source.random_addr),
                )
            ]
            # Status CDC In
            self.comb += [
                status_cdc.sink.valid.eq(1),
                status_cdc.sink.done.eq(core.done),
                status_cdc.sink.ticks.eq(core.ticks),
                status_cdc.sink.errors.eq(core.errors),
            ]
            # Status CDC Out
            self.comb += status_cdc.source.ready.eq(1)
            self.sync += [
                If(status_cdc.source.valid,
                    self.done.status.eq(status_cdc.source.done),
                    self.ticks.status.eq(status_cdc.source.ticks),
                    self.errors.status.eq(status_cdc.source.errors),
                )
            ]
        else:
            self.comb += [
                core.reset.eq(self.reset.wr_stb),
                core.start.eq(self.start.wr_stb),
                self.done.status.eq(core.done),
                core.base.eq(self.base.storage),
                core.end.eq(self.end.storage),
                core.length.eq(self.length.storage),
                core.random_data.eq(self.random.fields.data),
                core.random_addr.eq(self.random.fields.addr),
                self.ticks.status.eq(core.ticks),
                self.errors.status.eq(core.errors),
            ]
