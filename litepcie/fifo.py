#
# This file is part of LitePCIe.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

"""Simulator-safe stream FIFOs.

The Migen simulator's MemoryToArray only models memory ports with a read data
signal: a write-only port (read_capable=False, dat_r=None) crashes it. The
upstream SyncFIFO/AsyncFIFO build such ports, so the FIFOs here give every
memory port a read data signal (the read result is simply left unused). Their
stream interface and timing match litex.soc.interconnect.stream's FIFOs, so
they are drop-in replacements in the soft PHY.
"""

from migen import *
from migen.genlib.cdc import AsyncResetSynchronizer, MultiReg, GrayCounter

from litex.gen import *

from litex.soc.interconnect import stream

# Helpers ------------------------------------------------------------------------------------------

def _inc(signal, modulo):
    if modulo == 2**len(signal):
        return signal.eq(signal + 1)
    return If(signal == (modulo - 1),
        signal.eq(0)
    ).Else(
        signal.eq(signal + 1)
    )

# Synchronous FIFO ---------------------------------------------------------------------------------

class _SyncFIFO(Module):
    """FWFT synchronous FIFO on a dual-port memory, both ports read capable (simulator safe)."""
    def __init__(self, width, depth):
        self.we       = Signal()
        self.writable = Signal()
        self.re       = Signal()
        self.readable = Signal()
        self.din      = Signal(width, reset_less=True)
        self.dout     = Signal(width, reset_less=True)
        self.level    = Signal(max=depth + 1)
        self.depth    = depth

        # # #

        produce = Signal(max=depth)
        consume = Signal(max=depth)
        storage = Memory(width, depth)
        # Read-capable write port: the simulator needs a dat_r on every port.
        wrport  = storage.get_port(write_capable=True, mode=READ_FIRST)
        rdport  = storage.get_port(async_read=True, mode=READ_FIRST)
        self.specials += storage, wrport, rdport

        do_write = Signal()
        do_read  = Signal()
        self.comb += [
            do_write.eq(self.we & self.writable),
            do_read.eq(self.re & self.readable),
            self.writable.eq(self.level != depth),
            self.readable.eq(self.level != 0),
            wrport.adr.eq(produce),
            wrport.dat_w.eq(self.din),
            wrport.we.eq(do_write),
            rdport.adr.eq(consume),
            self.dout.eq(rdport.dat_r),
        ]
        self.sync += [
            If(do_write, _inc(produce, depth)),
            If(do_read,  _inc(consume, depth)),
            If(do_write & ~do_read,
                self.level.eq(self.level + 1)
            ).Elif(do_read & ~do_write,
                self.level.eq(self.level - 1)
            )
        ]


class _SyncFIFOBuffered(Module):
    """FWFT FIFO with a registered output, matching migen.genlib.fifo.SyncFIFOBuffered timing."""
    def __init__(self, width, depth):
        self.we       = Signal()
        self.writable = Signal()
        self.re       = Signal()
        self.readable = Signal()
        self.din      = Signal(width, reset_less=True)
        self.dout     = Signal(width, reset_less=True)
        self.level    = Signal(max=depth + 2)
        self.depth    = depth

        # # #

        self.submodules.fifo = fifo = _SyncFIFO(width, depth)
        self.comb += [
            fifo.din.eq(self.din),
            fifo.we.eq(self.we),
            self.writable.eq(fifo.writable),
            fifo.re.eq(fifo.readable & (~self.readable | self.re)),
            self.level.eq(fifo.level + self.readable),
        ]
        self.sync += [
            If(fifo.re,
                self.readable.eq(1),
                self.dout.eq(fifo.dout),
            ).Elif(self.re,
                self.readable.eq(0)
            )
        ]


class SyncFIFO(LiteXModule):
    """stream.SyncFIFO-compatible FIFO (depth 1 falls back to a stream Buffer)."""
    def __init__(self, layout, depth, buffered=False):
        assert depth >= 0
        if depth == 1:
            self.buffer = stream.Buffer(layout)
            self.sink   = self.buffer.sink
            self.source = self.buffer.source
            self.depth  = 1
            self.level  = Signal(2)
            self.comb += self.level.eq(self.source.valid)
            return
        description  = stream.Endpoint(layout)
        fifo_layout  = [
            ("payload", description.description.payload_layout),
            ("param",   description.description.param_layout),
            ("first",   1),
            ("last",    1),
        ]
        self.sink   = stream.Endpoint(layout)
        self.source = stream.Endpoint(layout)
        fifo_cls    = _SyncFIFOBuffered if buffered else _SyncFIFO
        self.fifo   = fifo = fifo_cls(stream.layout_len(fifo_layout), depth)
        self.depth  = depth
        self.level  = fifo.level
        fifo_in  = Record(fifo_layout)
        fifo_out = Record(fifo_layout)
        self.comb += [
            fifo.din.eq(fifo_in.raw_bits()),
            fifo_out.raw_bits().eq(fifo.dout),
            self.sink.ready.eq(fifo.writable),
            fifo.we.eq(self.sink.valid),
            fifo_in.first.eq(self.sink.first),
            fifo_in.last.eq(self.sink.last),
            fifo_in.payload.eq(self.sink.payload),
            fifo_in.param.eq(self.sink.param),
            self.source.valid.eq(fifo.readable),
            self.source.first.eq(fifo_out.first),
            self.source.last.eq(fifo_out.last),
            self.source.payload.eq(fifo_out.payload),
            self.source.param.eq(fifo_out.param),
            fifo.re.eq(self.source.ready),
        ]

# Asynchronous FIFO --------------------------------------------------------------------------------

class _AsyncFIFO(Module):
    """Gray-pointer asynchronous FIFO; both memory ports are read capable (simulator safe)."""
    def __init__(self, width, depth):
        self.we       = Signal()
        self.writable = Signal()
        self.re       = Signal()
        self.readable = Signal()
        self.din      = Signal(width, reset_less=True)
        self.dout     = Signal(width, reset_less=True)
        self.depth    = depth

        # # #

        depth_bits = log2_int(depth, True)
        produce = ClockDomainsRenamer("write")(GrayCounter(depth_bits + 1))
        consume = ClockDomainsRenamer("read")(GrayCounter(depth_bits + 1))
        self.submodules += produce, consume
        self.comb += [
            produce.ce.eq(self.writable & self.we),
            consume.ce.eq(self.readable & self.re),
        ]

        produce_rdomain = Signal(depth_bits + 1)
        consume_wdomain = Signal(depth_bits + 1)
        produce.q.attr.add("no_retiming")
        consume.q.attr.add("no_retiming")
        self.specials += MultiReg(produce.q, produce_rdomain, "read")
        self.specials += MultiReg(consume.q, consume_wdomain, "write")
        if depth_bits == 1:
            self.comb += self.writable.eq(
                (produce.q[-1] == consume_wdomain[-1]) |
                (produce.q[-2] == consume_wdomain[-2]))
        else:
            self.comb += [
                self.writable.eq(
                    (produce.q[-1] == consume_wdomain[-1]) |
                    (produce.q[-2] == consume_wdomain[-2]) |
                    (produce.q[:-2] != consume_wdomain[:-2]))
            ]
        self.comb += self.readable.eq(consume.q != produce_rdomain)

        storage = Memory(width, depth)
        wrport  = storage.get_port(write_capable=True, clock_domain="write")
        rdport  = storage.get_port(clock_domain="read")
        self.specials += storage, wrport, rdport
        self.comb += [
            wrport.adr.eq(produce.q_binary[:-1]),
            wrport.dat_w.eq(self.din),
            wrport.we.eq(produce.ce),
            rdport.adr.eq(consume.q_next_binary[:-1]),
            self.dout.eq(rdport.dat_r),
        ]


class _AsyncFIFOBuffered(Module):
    """Registered output on the read side, matching migen.genlib.fifo.AsyncFIFOBuffered."""
    def __init__(self, width, depth):
        self.we       = Signal()
        self.writable = Signal()
        self.re       = Signal()
        self.readable = Signal()
        self.din      = Signal(width, reset_less=True)
        self.dout     = Signal(width, reset_less=True)
        self.depth    = depth

        # # #

        self.submodules.fifo = fifo = _AsyncFIFO(width, depth)
        self.comb += [
            fifo.din.eq(self.din),
            fifo.we.eq(self.we),
            self.writable.eq(fifo.writable),
            fifo.re.eq(self.re | ~self.readable),
        ]
        self.sync.read += [
            If(self.re | ~self.readable,
                self.dout.eq(fifo.dout),
                self.readable.eq(fifo.readable)
            )
        ]


class AsyncFIFO(LiteXModule):
    """stream.AsyncFIFO-compatible FIFO across the ``write`` and ``read`` clock domains."""
    def __init__(self, layout, depth=4, buffered=False):
        assert depth >= 4
        description  = stream.Endpoint(layout)
        fifo_layout  = [
            ("payload", description.description.payload_layout),
            ("param",   description.description.param_layout),
            ("first",   1),
            ("last",    1),
        ]
        self.sink   = stream.Endpoint(layout)
        self.source = stream.Endpoint(layout)
        fifo_cls    = _AsyncFIFOBuffered if buffered else _AsyncFIFO
        self.fifo   = fifo = fifo_cls(stream.layout_len(fifo_layout), depth)
        self.depth  = depth
        fifo_in  = Record(fifo_layout)
        fifo_out = Record(fifo_layout)
        self.comb += [
            fifo.din.eq(fifo_in.raw_bits()),
            fifo_out.raw_bits().eq(fifo.dout),
            self.sink.ready.eq(fifo.writable),
            fifo.we.eq(self.sink.valid),
            fifo_in.first.eq(self.sink.first),
            fifo_in.last.eq(self.sink.last),
            fifo_in.payload.eq(self.sink.payload),
            fifo_in.param.eq(self.sink.param),
            self.source.valid.eq(fifo.readable),
            self.source.first.eq(fifo_out.first),
            self.source.last.eq(fifo_out.last),
            self.source.payload.eq(fifo_out.payload),
            self.source.param.eq(fifo_out.param),
            fifo.re.eq(self.source.ready),
        ]

# Clock Domain Crossing ----------------------------------------------------------------------------

class ClockDomainCrossing(stream.ClockDomainCrossing):
    """stream.ClockDomainCrossing-compatible crossing, backed by the simulator-safe AsyncFIFO."""
    def __init__(self, layout, cd_from="sys", cd_to="sys", depth=None, buffered=False,
        with_common_rst=False, with_rst_gating=False):
        DUID.__init__(self)
        self.sink   = stream.Endpoint(layout)
        self.source = stream.Endpoint(layout)

        # # #

        if cd_from == cd_to:
            if buffered:
                self.buffer = ClockDomainsRenamer(cd_from)(stream.Buffer(layout))
                self.comb += [
                    self.sink.connect(self.buffer.sink),
                    self.buffer.source.connect(self.source),
                ]
            else:
                self.comb += self.sink.connect(self.source)
            return

        depth = 4 if depth is None else depth
        if with_common_rst:
            _cd_id   = self.duid
            _cd_rst  = Signal()
            _cd_from = ClockDomain(f"from{_cd_id}")
            _cd_to   = ClockDomain(f"to{_cd_id}")
            self.clock_domains += _cd_from, _cd_to
            self.comb += [
                _cd_from.clk.eq(ClockSignal(cd_from)),
                _cd_to.clk.eq(ClockSignal(cd_to)),
                _cd_rst.eq(ResetSignal(cd_from) | ResetSignal(cd_to)),
            ]
            cd_from = _cd_from.name
            cd_to   = _cd_to.name
            self.specials += [
                AsyncResetSynchronizer(_cd_from, _cd_rst),
                AsyncResetSynchronizer(_cd_to,   _cd_rst),
            ]

        cdc = ClockDomainsRenamer({"write": cd_from, "read": cd_to})(
            AsyncFIFO(layout, depth, buffered=buffered))
        self.submodules += cdc
        if with_rst_gating:
            self.comb += [
                self.sink.connect(cdc.sink,     omit={"ready", "valid"}),
                cdc.source.connect(self.source, omit={"ready", "valid"}),
                cdc.sink.valid.eq(  self.sink.valid   & ~ResetSignal(cd_from)),
                self.sink.ready.eq( cdc.sink.ready    & ~ResetSignal(cd_from)),
                self.source.valid.eq(cdc.source.valid & ~ResetSignal(cd_to)),
                cdc.source.ready.eq(self.source.ready & ~ResetSignal(cd_to)),
            ]
        else:
            self.comb += [
                self.sink.connect(cdc.sink),
                cdc.source.connect(self.source),
            ]

# Packet FIFO --------------------------------------------------------------------------------------

class PacketFIFO(LiteXModule):
    """stream.packet.PacketFIFO-compatible store-and-forward FIFO, simulator safe."""
    def __init__(self, layout, payload_depth, param_depth=None, buffered=False):
        self.sink   = sink   = stream.Endpoint(layout)
        self.source = source = stream.Endpoint(layout)

        # # #

        param_layout   = sink.description.param_layout
        payload_layout = sink.description.payload_layout
        if param_layout == []:
            param_layout = [("dummy", 1)]
        if param_depth is None:
            param_depth = payload_depth

        payload_description = stream.EndpointDescription(payload_layout=payload_layout)
        param_description   = stream.EndpointDescription(param_layout=param_layout)
        # Allow param dequeue/enqueue overlap on packet boundaries.
        param_depth         = param_depth + 1
        self.payload_fifo = payload_fifo = SyncFIFO(payload_description, payload_depth, buffered)
        self.param_fifo   = param_fifo   = SyncFIFO(param_description,   param_depth,   buffered)

        self.comb += [
            sink.connect(param_fifo.sink,   keep=set(e[0] for e in param_layout)),
            sink.connect(payload_fifo.sink, keep=set(e[0] for e in payload_layout) | {"first", "last"}),
            # Qualify with payload_fifo.sink.ready: with the last beat stalled on a full payload
            # FIFO, the params would otherwise be (re-)enqueued every cycle, later replaying as
            # phantom packets with stale payload.
            param_fifo.sink.valid.eq(sink.valid & sink.last & payload_fifo.sink.ready),
            payload_fifo.sink.valid.eq(sink.valid & param_fifo.sink.ready),
            sink.ready.eq(param_fifo.sink.ready & payload_fifo.sink.ready),
        ]
        self.comb += [
            param_fifo.source.connect(source,   omit={"last", "ready", "dummy"}),
            payload_fifo.source.connect(source, omit={"valid", "ready"}),
            param_fifo.source.ready.eq(source.valid & source.last & source.ready),
            payload_fifo.source.ready.eq(source.valid & source.ready),
        ]
