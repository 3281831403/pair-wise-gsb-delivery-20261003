"""Synchronous FIFO with same-cycle full-queue exchange."""

from .. import Elaboratable, Module, Signal
from .fifo import FIFOInterface, _incr
from .memory import Memory


__all__ = ["FullExchangeSyncFIFO"]


class FullExchangeSyncFIFO(Elaboratable, FIFOInterface):
    """Synchronous FIFO that accepts a push and pop in the same full cycle.

    The interface is the same as :class:`amaranth.lib.fifo.SyncFIFO`.  The
    difference is the ready condition at capacity: when ``level == depth``,
    ``w_rdy`` is also asserted in a cycle where ``r_rdy & r_en`` acknowledges
    the oldest entry.  The write then uses the slot released by that read at
    the same clock edge, so a back-to-back full-queue exchange has one word
    per cycle throughput and does not wait for an additional cycle.

    The read port is combinational and addresses the oldest unread word.
    During a full exchange, ``r_data`` therefore presents the old head before
    the active clock edge while the write replaces the same circular slot.
    Only one :class:`Memory` bank is instantiated.
    """

    def __init__(self, *, width, depth):
        super().__init__(width=width, depth=depth)

        self.level = Signal(range(depth + 1))
        self.full = Signal()
        self.empty = Signal()
        self.w_accept = Signal()
        self.r_accept = Signal()

    def elaborate(self, platform):
        m = Module()

        m.d.comb += [
            self.w_level.eq(self.level),
            self.r_level.eq(self.level),
            self.empty.eq(self.level == 0),
            self.full.eq(self.level == self.depth),
        ]

        if self.depth == 0:
            m.d.comb += [
                self.w_rdy.eq(0),
                self.r_rdy.eq(0),
                self.w_accept.eq(0),
                self.r_accept.eq(0),
            ]
            return m

        do_read = self.level != 0
        do_read = do_read & self.r_en

        space_before_edge = self.level != self.depth
        exchange_at_full = self.full & do_read
        m.d.comb += [
            self.r_rdy.eq(self.level != 0),
            self.w_rdy.eq(space_before_edge | exchange_at_full),
        ]

        do_write = self.w_rdy & self.w_en
        m.d.comb += [
            self.w_accept.eq(do_write),
            self.r_accept.eq(do_read),
        ]

        storage = m.submodules.storage = Memory(
            shape=self.width, depth=self.depth, init=[])
        write_port = storage.write_port()
        read_port = storage.read_port(domain="comb")

        produce = Signal(range(self.depth))
        consume = Signal(range(self.depth))

        m.d.comb += [
            write_port.addr.eq(produce),
            write_port.data.eq(self.w_data),
            write_port.en.eq(do_write),
            read_port.addr.eq(consume),
            self.r_data.eq(read_port.data),
        ]

        with m.If(do_write):
            m.d.sync += produce.eq(_incr(produce, self.depth))
        with m.If(do_read):
            m.d.sync += consume.eq(_incr(consume, self.depth))

        with m.If(do_write & ~do_read):
            m.d.sync += self.level.eq(self.level + 1)
        with m.Elif(do_read & ~do_write):
            m.d.sync += self.level.eq(self.level - 1)

        return m
