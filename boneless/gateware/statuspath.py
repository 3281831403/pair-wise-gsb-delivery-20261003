from amaranth import *
from amaranth.lib import fifo, wiring
from amaranth.lib.wiring import In, Out


__all__ = [
    "ArithmeticStatusPath",
    "StatusPath",
    "STATUS_HIGH_CHANGE",
    "STATUS_RISING_EDGE",
    "STATUS_FALLING_EDGE",
    "STATUS_CONTROL_ONLY",
    "STATUS_WIDTH",
]


STATUS_WIDTH = 4
STATUS_HIGH_CHANGE = 0
STATUS_RISING_EDGE = 1
STATUS_FALLING_EDGE = 2
STATUS_CONTROL_ONLY = 3


class ArithmeticStatusPath(wiring.Component):
    """Order-preserving path for a result and its arithmetic status.

    Every accepted transaction stores its complete value and sideband status in
    a bounded FIFO. In particular, equal result bitmaps with different statuses
    remain separate entries and are replayed in acceptance order.

    The one-stage execution register allows a transaction to be cancelled while
    it is pending. A record written into the FIFO is committed and remains at
    the output until the downstream handshake consumes it.
    """

    def __init__(self, width=16, depth=8):
        if not isinstance(width, int) or width < 1:
            raise ValueError(f"width must be a positive integer, not {width!r}")
        if not isinstance(depth, int) or depth < 1:
            raise ValueError(f"depth must be a positive integer, not {depth!r}")

        self.width = width
        self.depth = depth
        self.record_width = width + STATUS_WIDTH

        super().__init__({
            "i_value":          In(width),
            "i_high_change":    In(1),
            "i_control_only":   In(1),
            "i_valid":          In(1),
            "o_ready":          Out(1),
            "i_cancel":         In(1),

            "o_value":          Out(width),
            "o_status":         Out(STATUS_WIDTH),
            "o_high_change":    Out(1),
            "o_rising_edge":    Out(1),
            "o_falling_edge":   Out(1),
            "o_control_only":   Out(1),

            "o_valid":           Out(1),
            "i_ready":           In(1),

            "o_accepted":       Out(1),
            "o_stalled":        Out(1),
            "o_canceled":       Out(1),
            "o_pending":        Out(1),
            "o_level":          Out(range(depth + 1)),
            "o_full":           Out(1),
            "o_empty":           Out(1),
        })

    def elaborate(self, platform):
        m = Module()

        queue = fifo.SyncFIFO(width=self.record_width, depth=self.depth)
        m.submodules.status_queue = queue

        r_pending = Signal(name="r_pending")
        r_value = Signal(self.width, name="r_value")
        r_high_change = Signal(name="r_high_change")
        r_control_only = Signal(name="r_control_only")
        r_last_high = Signal(name="r_last_high", init=0)

        cancel_pending = r_pending & self.i_cancel
        commit_pending = r_pending & queue.w_rdy & ~self.i_cancel
        accept_input = self.i_valid & self.o_ready
        slot_available = ~r_pending | commit_pending | cancel_pending

        m.d.comb += [
            self.o_ready.eq(slot_available),
            self.o_accepted.eq(accept_input),
            self.o_stalled.eq(self.i_valid & ~self.o_ready),
            self.o_canceled.eq(cancel_pending),
            self.o_pending.eq(r_pending),
            self.o_level.eq(queue.r_level),
            self.o_full.eq(queue.w_level == self.depth),
            self.o_empty.eq(~queue.r_rdy),

            queue.w_data.eq(Cat(
                r_value,
                Cat(
                    r_high_change,
                    r_high_change & ~r_last_high,
                    ~r_high_change & r_last_high,
                    r_control_only,
                ),
            )),
            queue.w_en.eq(commit_pending),

            queue.r_en.eq(self.i_ready & queue.r_rdy),
            self.o_valid.eq(queue.r_rdy),
        ]

        record = queue.r_data
        status = record[self.width:self.width + STATUS_WIDTH]
        with m.If(queue.r_rdy):
            m.d.comb += [
                self.o_value.eq(record[0:self.width]),
                self.o_status.eq(status),
                self.o_high_change.eq(status[STATUS_HIGH_CHANGE]),
                self.o_rising_edge.eq(status[STATUS_RISING_EDGE]),
                self.o_falling_edge.eq(status[STATUS_FALLING_EDGE]),
                self.o_control_only.eq(status[STATUS_CONTROL_ONLY]),
            ]
        with m.Else():
            m.d.comb += [
                self.o_value.eq(0),
                self.o_status.eq(0),
                self.o_high_change.eq(0),
                self.o_rising_edge.eq(0),
                self.o_falling_edge.eq(0),
                self.o_control_only.eq(0),
            ]

        with m.If(accept_input):
            m.d.sync += [
                r_pending.eq(1),
                r_value.eq(self.i_value),
                r_high_change.eq(self.i_high_change),
                r_control_only.eq(self.i_control_only),
            ]
        with m.Elif(commit_pending | cancel_pending):
            m.d.sync += r_pending.eq(0)

        with m.If(commit_pending):
            m.d.sync += r_last_high.eq(r_high_change)

        return m


StatusPath = ArithmeticStatusPath
