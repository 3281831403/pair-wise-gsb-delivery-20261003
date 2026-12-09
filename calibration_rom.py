"""Atomic, double-buffered calibration ROM.

The calibration table is presented to readers as one immutable, complete
table at every read cycle.  A controller can stage a replacement table into a
shadow buffer one word at a time; the shadow buffer only becomes the visible
table through an explicit, validated commit.  An aborted or incomplete load
can never contaminate the table that is currently visible.

The implementation keeps two equal-sized storage banks (the front bank that
serves reads and the shadow bank that receives load writes), plus a small
amount of control state.  At the 256-entry specification point this needs at
most twice the storage of the original single-bank ROM and contains only
synchronous (edge-triggered) state, no latches.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out
from amaranth.lib.memory import Memory


__all__ = ["CalibrationROM"]


class CalibrationROM(wiring.Component):
    """Calibration table with shadowed, atomic updates.

    Parameters
    ----------
    width : int
        Bit width of one coefficient.
    depth : int
        Number of coefficients in a table.  Must be a power of two.
    init : list[int]
        Power-on default table, exactly ``depth`` coefficients.  Both storage
        banks power up containing this table, so the front bank presents the
        default data immediately and the shadow bank is a clean scratch area.

    Read interface
    --------------
    addr : In(addr_width)
        Coefficient address.
    data : Out(width)
        Coefficient sampled from the table, available with fixed one-cycle
        (registered read) latency.  Reads never stall, including while a load
        is in progress.
    version : Out
        Generation number of the table from which ``data`` was sampled.  It is
        aligned to ``data`` (registered together with it), so two tables that
        happen to hold identical coefficients remain observationally
        distinguishable.

    Load interface
    --------------
    start : In(1)
        Pulsed to begin a load session.  Clears the write tracking state and
        arms the shadow bank for writes without disturbing the visible table.
    write_en : In(1)
        Write strobe; writes ``write_data`` to ``write_addr`` in the shadow
        bank.  Writes are only accepted while a session is active.
    write_addr : In(addr_width)
        Shadow-bank address for a write.
    write_data : In(width)
        Coefficient for a write.
    commit : In(1)
        Requests activation of the shadow table.  The swap only happens if
        every position was written exactly once during the session; otherwise
        the request is rejected and the previously visible table stays in
        place.  A successful commit ends the session.
    cancel : In(1)
        Explicitly aborts the current session, discarding the shadow contents
        and leaving the visible table untouched.
    loading : Out(1)
        Asserted while a load session is open.
    commit_ack : Out(1)
        Pulses high for one cycle when a commit is accepted.
    commit_err : Out(1)
        Pulses high for one cycle when a commit is rejected because the
        staged table is incomplete or contains a multiply-written position.
    active_version : Out
        Generation number of the table currently serving reads.
    """

    def __init__(self, *, width, depth, init):
        if not isinstance(depth, int) or depth <= 0 or (depth & (depth - 1)):
            raise ValueError(f"depth must be a positive power of two, not {depth!r}")
        if not isinstance(width, int) or width <= 0:
            raise ValueError(f"width must be a positive integer, not {width!r}")
        if len(init) != depth:
            raise ValueError(f"init must have exactly {depth} entries, got {len(init)}")

        addr_width = Shape.cast(range(depth)).width
        super().__init__({
            # Read interface
            "addr": In(addr_width),
            "data": Out(width),
            "version": Out(8),
            # Load interface
            "start": In(1),
            "write_en": In(1),
            "write_addr": In(addr_width),
            "write_data": In(width),
            "commit": In(1),
            "cancel": In(1),
            "loading": Out(1),
            "commit_ack": Out(1),
            "commit_err": Out(1),
            "active_version": Out(8),
        })

        self._width = width
        self._depth = depth
        self._init = list(init)

        self.front_mem = Memory(shape=width, depth=depth, init=list(init))
        self.shadow_mem = Memory(shape=width, depth=depth, init=list(init))

    @property
    def depth(self):
        return self._depth

    @property
    def width(self):
        return self._width

    def elaborate(self, platform):
        m = Module()
        m.submodules.front_mem = self.front_mem
        m.submodules.shadow_mem = self.shadow_mem

        front_rd = self.front_mem.read_port()
        shadow_rd = self.shadow_mem.read_port()
        front_wr = self.front_mem.write_port()
        shadow_wr = self.shadow_mem.write_port()

        # One bit per table position: set on the first (and only legal) write
        # to that position during the current session.
        written = Signal(self._depth)

        loading = Signal()
        active_bank = Signal()  # 0: front_mem is visible, 1: shadow_mem is visible
        active_version = Signal(8)
        commit_ack = Signal()
        commit_err = Signal()

        m.d.comb += [
            self.loading.eq(loading),
            self.active_version.eq(active_version),
            self.commit_ack.eq(commit_ack),
            self.commit_err.eq(commit_err),
        ]

        # A session is complete exactly when every distinct position has been
        # written once.  A second write to a position never clears its tracking
        # bit nor advances the counter, so an incomplete session can never be
        # completed by repeating an address, and a complete session followed
        # by an extra (duplicated) write is rejected as well.
        write_count = Signal(range(self._depth + 1))
        slot_already_written = Signal()
        m.d.comb += slot_already_written.eq(written.bit_select(self.write_addr, 1))

        valid_write = Signal()
        m.d.comb += valid_write.eq(loading & self.write_en)

        # Only genuinely new positions are recorded in the tracking state.
        fresh_write = Signal()
        m.d.comb += fresh_write.eq(valid_write & ~slot_already_written)

        # Latched for the whole session once a write targets an already
        # covered position.  A session carrying this flag can never commit.
        duplicate_error = Signal()
        duplicate_now = Signal()
        m.d.comb += duplicate_now.eq(valid_write & slot_already_written)

        # Read path.  Both banks track the same address; the bank select and
        # generation number are registered alongside the memory output so a
        # bank swap can never split a table across two read cycles.
        m.d.comb += [
            front_rd.addr.eq(self.addr),
            shadow_rd.addr.eq(self.addr),
        ]
        read_bank = Signal()
        read_version = Signal(8)
        m.d.sync += [
            read_bank.eq(active_bank),
            read_version.eq(active_version),
        ]
        m.d.comb += [
            self.data.eq(Mux(read_bank, shadow_rd.data, front_rd.data)),
            self.version.eq(read_version),
        ]

        # Write path.  Load writes always target the bank that is not visible.
        m.d.comb += [
            shadow_wr.addr.eq(self.write_addr),
            shadow_wr.data.eq(self.write_data),
            front_wr.addr.eq(self.write_addr),
            front_wr.data.eq(self.write_data),
        ]

        commit_accepted = Signal()
        commit_rejected = Signal()
        m.d.comb += [
            commit_accepted.eq(self.commit & loading & ~self.start
                                & (write_count == self._depth)
                                & ~duplicate_error & ~duplicate_now),
            commit_rejected.eq(self.commit & ~commit_accepted),
        ]

        # Ping-pong storage: load writes always land in the inactive bank, so
        # the bank currently serving reads is never mutated.  A valid commit
        # simply flips which bank is active; no data copy or read stall is
        # needed.
        m.d.comb += [
            front_wr.en.eq(valid_write & active_bank),
            shadow_wr.en.eq(valid_write & ~active_bank),
        ]

        # Session control and bookkeeping.
        with m.If(self.start):
            m.d.sync += [
                loading.eq(1),
                written.eq(0),
                write_count.eq(0),
                duplicate_error.eq(0),
            ]
        with m.Elif(commit_accepted):
            m.d.sync += [
                loading.eq(0),
                written.eq(0),
                write_count.eq(0),
                duplicate_error.eq(0),
                active_bank.eq(~active_bank),
                active_version.eq(active_version + 1),
            ]
        with m.Elif(self.cancel):
            m.d.sync += [
                loading.eq(0),
                written.eq(0),
                write_count.eq(0),
                duplicate_error.eq(0),
            ]
        with m.Elif(fresh_write):
            m.d.sync += [
                written.bit_select(self.write_addr, 1).eq(1),
                write_count.eq(write_count + 1),
            ]
        with m.Elif(valid_write & slot_already_written):
            m.d.sync += duplicate_error.eq(1)

        m.d.sync += [
            commit_ack.eq(commit_accepted),
            commit_err.eq(commit_rejected),
        ]

        return m
