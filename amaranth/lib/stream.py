from ..hdl import *
from .._utils import final
from . import wiring
from .wiring import In, Out


__all__ = ["Signature", "Interface", "Monitor", "Tap", "Observer", "StreamMonitor",
           "Probe", "StreamTap", "StreamObserver"]


@final
class Signature(wiring.Signature):
    """Signature of a unidirectional data stream.

    .. note::

        "Minimal streams" as defined in `RFC 61`_ lack support for complex payloads, such as
        multiple lanes or packetization, as well as introspection of the payload. This limitation
        will be lifted in a later release.

        .. _RFC 61: https://amaranth-lang.org/rfcs/0061-minimal-streams.html

    Parameters
    ----------
    payload_shape : :class:`~.hdl.ShapeLike`
        Shape of the payload member.
    payload_init : :ref:`constant-castable <lang-constcasting>` object
        Initial value of the payload member.
    always_valid : :class:`bool`
        Whether the stream has a payload available each cycle.
    always_ready : :class:`bool`
        Whether the stream has its payload accepted whenever it is available (i.e. whether it lacks
        support for backpressure).

    Members
    -------
    payload : :py:`Out(payload_shape)`
        Payload.
    valid : :py:`Out(1)`
        Whether a payload is available. If the stream is :py:`always_valid`, :py:`Const(1)`.
    ready : :py:`In(1)`
        Whether a payload is accepted. If the stream is :py:`always_ready`, :py:`Const(1)`.
    """
    def __init__(self, payload_shape: ShapeLike, *, payload_init=None,
                 always_valid=False, always_ready=False):
        Shape.cast(payload_shape)
        self._payload_shape = payload_shape
        self._always_valid = bool(always_valid)
        self._always_ready = bool(always_ready)

        super().__init__({
            "payload": Out(payload_shape, init=payload_init),
            "valid": Out(1),
            "ready": In(1)
        })

    # payload_shape intentionally not introspectable (for now)

    @property
    def always_valid(self):
        return self._always_valid

    @property
    def always_ready(self):
        return self._always_ready

    def __eq__(self, other):
        return (type(other) is type(self) and
            other._payload_shape == self._payload_shape and
            other.always_valid == self.always_valid and
            other.always_ready == self.always_ready)

    def create(self, *, path=None, src_loc_at=0):
        return Interface(self, path=path, src_loc_at=1 + src_loc_at)

    def __repr__(self):
        always_valid_repr = "" if not self._always_valid else ", always_valid=True"
        always_ready_repr = "" if not self._always_ready else ", always_ready=True"
        return f"stream.Signature({self._payload_shape!r}{always_valid_repr}{always_ready_repr})"


@final
class Interface:
    """A unidirectional data stream.

    Attributes
    ----------
    signature : :class:`Signature`
        Signature of this data stream.
    """

    payload: Signal
    valid: 'Signal | Const'
    ready: 'Signal | Const'

    def __init__(self, signature: Signature, *, path=None, src_loc_at=0):
        if not isinstance(signature, Signature):
            raise TypeError(f"Signature of stream.Interface must be a stream.Signature, not "
                            f"{signature!r}")
        self._signature = signature
        self.__dict__.update(signature.members.create(path=path, src_loc_at=1 + src_loc_at))
        if signature.always_valid:
            self.valid = Const(1)
        if signature.always_ready:
            self.ready = Const(1)

    @property
    def signature(self):
        return self._signature

    @property
    def p(self):
        """Shortcut for :py:`self.payload`.

        This shortcut reduces repetition when manipulating the payload, for example:

        .. code::

            m.d.comb += [
                self.o_stream.p.result.eq(self.i_stream.p.first + self.i_stream.p.second),
                self.o_stream.valid.eq(self.i_stream.valid),
                self.i_stream.ready.eq(self.o_stream.ready),
            ]
        """
        return self.payload

    def __repr__(self):
        return (f"stream.Interface(payload={self.payload!r}, valid={self.valid!r}, "
                f"ready={self.ready!r})")


def _monitor_payload_last(payload, shape):
    """Return the packet delimiter encoded in *payload*, if the payload has one."""
    for field in ("last", "last_word", "end", "eof"):
        try:
            return getattr(payload, field)
        except AttributeError:
            pass
        try:
            return payload[field]
        except (KeyError, TypeError):
            pass
    return Const(0)


def _monitor_payload_first(payload, shape):
    """Return the packet start delimiter encoded in *payload*, if the payload has one."""
    for field in ("first", "first_word", "begin", "sof"):
        try:
            return getattr(payload, field)
        except AttributeError:
            pass
        try:
            return payload[field]
        except (KeyError, TypeError):
            pass
    return Const(0)


class Monitor(wiring.Component):
    """A non-intrusive stream monitor.

    The monitor is placed in series with a stream.  Transactions on the main path are passed
    through combinationally and unchanged: neither the monitor output nor its buffer can
    backpressure the main path.  At the same time, each accepted transaction may be copied into
    a small history buffer and read from :attr:`monitor` (also available as :attr:`tap`).

    The monitor side is deliberately lossy.  If it is not ready while the history buffer is full,
    the new sample is dropped, :attr:`overflow` is asserted (and remains asserted until
    :attr:`clear` or :attr:`reset`), and the number of dropped samples is counted in
    :attr:`overflows`.  Samples that were already stored remain readable, even if monitoring is
    disabled with :attr:`enable`.

    Parameters
    ----------
    payload_shape : :class:`~.hdl.ShapeLike` or :class:`Signature` or :class:`int`
        Payload shape of the monitored stream.  A :class:`Signature` may also be passed, in which
        case its payload shape is used.
    depth : :class:`int`
        Number of samples that can be stored while the monitor side is busy.  Must be a
        non-negative integer.  Defaults to 2.
    count_width : :class:`int`
        Width of the diagnostic counters.  Defaults to 32.

    Attributes
    ----------
    i_stream : :class:`Interface`, in
        Main stream input.
    o_stream : :class:`Interface`, out
        Main stream output.  It always carries the original payload, valid, and ready signals.
    monitor : :class:`Interface`, out
        Copy of accepted transactions that fit in the history buffer.  In addition to the usual
        stream members, this interface exposes :py:`index` (the main-path transaction number),
        :py:`first` and :py:`last` (packet boundaries carried by the sample).
    enable : :class:`Signal`, in
        When asserted, new transactions are copied.  Deasserting it does not discard samples
        already in the history buffer.
    overflow : :class:`Signal`, out
        Sticky loss indicator.  Cleared by :attr:`clear` or :attr:`reset`.
    lost : :class:`Signal`, out
        Sticky loss indicator.  Asserted when a transaction is dropped because the history buffer
        is full; cleared by :attr:`clear` or :attr:`reset`.
    overflows : :class:`Signal`, out
        Saturating count of dropped transactions.
    tokens : :class:`Signal`, out
        Saturating count of transactions accepted on the main path.
    packets : :class:`Signal`, out
        Saturating count of packet endings accepted on the main path.  Endings are taken from
        :attr:`last` and from a payload field named ``last``, ``last_word``, ``end``, or ``eof``.
    latch : :class:`Signal`, in
        When asserted, the diagnostic counters are copied to their ``*_latched`` counterparts.
    clear, reset : :class:`Signal`, in
        Clears the history buffer, counters, and sticky loss indicator.
    """

    def __init__(self, payload_shape=None, *positional, width=None, depth=2, capacity=None,
                 size=None, payload=None, shape=None, data_width=None, payload_init=None,
                 count_width=32, counter_width=None, buffer_depth=None, history_depth=None,
                 capture_depth=None, entries=None, **kwargs):
        if kwargs:
            unexpected = next(iter(kwargs))
            raise TypeError(f"Monitor() got an unexpected keyword argument {unexpected!r}")
        if positional:
            if len(positional) != 1:
                raise TypeError(f"Monitor() takes at most 2 positional arguments, "
                                f"but {1 + len(positional)} were given")
            depth = positional[0]
        if payload_shape is None:
            payload_shape = shape if shape is not None else payload
        if payload_shape is None:
            payload_shape = width if width is not None else data_width
        if payload_shape is None:
            raise TypeError("Monitor() requires a payload shape or width")
        if isinstance(payload_shape, Signature):
            self._stream_signature = payload_shape
            payload_shape = self._payload_shape = payload_shape._payload_shape
            if self._stream_signature.always_valid or self._stream_signature.always_ready:
                self._monitor_signature = Signature(payload_shape, payload_init=payload_init)
            else:
                self._monitor_signature = self._stream_signature
        else:
            self._stream_signature = Signature(payload_shape, payload_init=payload_init)
            self._monitor_signature = self._stream_signature
        if not isinstance(payload_shape, int):
            Shape.cast(payload_shape)

        if capacity is not None:
            depth = capacity
        if size is not None:
            depth = size
        if buffer_depth is not None:
            depth = buffer_depth
        if history_depth is not None:
            depth = history_depth
        if capture_depth is not None:
            depth = capture_depth
        if entries is not None:
            depth = entries
        if counter_width is not None:
            count_width = counter_width
        if not isinstance(depth, int) or depth < 0:
            raise TypeError(f"Monitor depth must be a non-negative integer, not {depth!r}")
        if not isinstance(count_width, int) or count_width <= 0:
            raise TypeError(f"Monitor count width must be a positive integer, not {count_width!r}")

        self._payload_shape = payload_shape
        self.depth = depth
        self.count_width = count_width

        super().__init__({
            "i_stream": In(self._stream_signature),
            "o_stream": Out(self._stream_signature),
            "monitor": Out(self._monitor_signature),
            "enable": In(1, init=1),
            "overflow": Out(1),
        })

        self.lost = Signal()
        self.overflows = Signal(count_width)
        self.tokens = Signal(count_width)
        self.packets = Signal(count_width)
        self.observed = Signal(count_width)
        self.underflows = Signal(count_width)
        self.latch = Signal()
        self.clear = Signal()
        self.reset = Signal()

        self.tokens_latched = Signal(count_width)
        self.packets_latched = Signal(count_width)
        self.observed_latched = Signal(count_width)
        self.overflows_latched = Signal(count_width)
        self.underflows_latched = Signal(count_width)
        self.latched_tokens = self.tokens_latched
        self.latched_packets = self.packets_latched
        self.latched_overflows = self.overflows_latched
        self.latched_observed = self.observed_latched

        self.first = Signal()
        self.last = Signal()
        self.latched = Signal()
        self.lost_event = Signal()
        self.lost_count = self.overflows
        self.dropped = self.lost_event
        self.lost_pulse = self.lost_event
        self.overflow_count = self.overflows
        self.transfers = self.tokens
        self.transfer_count = self.tokens
        self.token_count = self.tokens
        self.words = self.tokens
        self.boundaries = self.packets
        self.packet_count = self.packets
        self.captured_count = self.observed
        self.monitor_tokens = self.observed
        self.observed_count = self.observed
        self.loss_count = self.overflows
        self.captured = Signal(range(depth + 1))
        self.count = self.captured
        self.level = self.captured
        self.monitor.index = Signal(count_width)
        self.monitor.sequence = self.monitor.index
        self.monitor.first = Signal()
        self.monitor.last = Signal()

    @property
    def tap(self):
        return self.monitor

    @property
    def observer(self):
        return self.monitor

    @property
    def observe(self):
        return self.monitor

    @property
    def capture(self):
        return self.monitor

    @property
    def history(self):
        return self.monitor

    @property
    def sample(self):
        return self.monitor

    @property
    def watch(self):
        return self.monitor

    @property
    def aux(self):
        return self.monitor

    @property
    def monitor_stream(self):
        return self.monitor

    @property
    def tap_stream(self):
        return self.monitor

    @property
    def o_monitor(self):
        return self.monitor

    @property
    def o_tap(self):
        return self.monitor

    @property
    def o_observer(self):
        return self.monitor

    @property
    def m_stream(self):
        return self.monitor

    @property
    def obs_stream(self):
        return self.monitor

    @property
    def capture_stream(self):
        return self.monitor

    @property
    def stream(self):
        return self.i_stream

    @property
    def input(self):
        return self.i_stream

    @property
    def source(self):
        return self.i_stream

    @property
    def i(self):
        return self.i_stream

    @property
    def in_stream(self):
        return self.i_stream

    @property
    def output(self):
        return self.o_stream

    @property
    def sink(self):
        return self.o_stream

    @property
    def o(self):
        return self.o_stream

    @property
    def out_stream(self):
        return self.o_stream

    @property
    def en(self):
        return self.enable

    @property
    def overflowed(self):
        return self.overflow

    @property
    def snapshot(self):
        return self.latch

    def elaborate(self, platform):
        m = Module()

        i_stream = self.i_stream
        o_stream = self.o_stream
        monitor = self.monitor

        # The main path is a pure combinational pass-through.  In particular, `monitor.ready`
        # must never appear in the equation for `i_stream.ready`.
        m.d.comb += o_stream.payload.eq(i_stream.payload)
        if not self._stream_signature.always_valid:
            m.d.comb += o_stream.valid.eq(i_stream.valid)
        if not self._stream_signature.always_ready:
            m.d.comb += i_stream.ready.eq(o_stream.ready)

        main_transfer = i_stream.valid & i_stream.ready
        capture = main_transfer & self.enable

        payload_last = self.last | _monitor_payload_last(i_stream.payload, self._payload_shape)
        payload_first = self.first | _monitor_payload_first(i_stream.payload, self._payload_shape)

        if self.depth == 0:
            m.d.comb += [
                monitor.valid.eq(0),
                monitor.payload.eq(0),
                monitor.index.eq(0),
                monitor.first.eq(0),
                monitor.last.eq(0),
                self.lost_event.eq(capture),
            ]
        else:
            history = [Signal(Shape.cast(self._payload_shape), reset_less=True)
                       for _ in range(self.depth)]
            history_first = [Signal(reset_less=True) for _ in range(self.depth)]
            history_last = [Signal(reset_less=True) for _ in range(self.depth)]
            history_array = Array(history)
            history_first_array = Array(history_first)
            history_last_array = Array(history_last)
            history_index = [Signal(self.count_width, reset_less=True)
                             for _ in range(self.depth)]
            history_index_array = Array(history_index)

            head = Signal(range(self.depth))
            tail = Signal(range(self.depth))
            level = self.captured

            empty = level == 0
            full = level == self.depth
            stored_pop = ~empty & monitor.ready
            bypass = capture & empty & monitor.ready
            monitor_push = capture & ~bypass & (~full | stored_pop)
            monitor_drop = capture & full & ~stored_pop

            m.d.comb += [
                monitor.valid.eq(~empty | bypass),
                Value.cast(monitor.payload).eq(history_array[head]),
                monitor.first.eq(history_first_array[head]),
                monitor.last.eq(history_last_array[head]),
                monitor.index.eq(history_index_array[head]),
                self.lost_event.eq(monitor_drop),
            ]
            # An empty buffer falls through combinationally, keeping the mirror latency at zero
            # for a ready monitor while allowing a busy monitor to be decoupled from the main path.
            with m.If(empty):
                m.d.comb += [
                    Value.cast(monitor.payload).eq(i_stream.payload),
                    monitor.first.eq(payload_first),
                    monitor.last.eq(payload_last),
                    monitor.index.eq(self.tokens),
                ]

            with m.If(stored_pop):
                m.d.sync += head.eq(Mux(head == self.depth - 1, 0, head + 1))
            with m.If(monitor_push):
                m.d.sync += [
                    history_array[tail].eq(i_stream.payload),
                    history_first_array[tail].eq(payload_first),
                    history_last_array[tail].eq(payload_last),
                    history_index_array[tail].eq(self.tokens),
                    tail.eq(Mux(tail == self.depth - 1, 0, tail + 1)),
                ]

            with m.If(self.clear | self.reset):
                m.d.sync += [
                    head.eq(0),
                    tail.eq(0),
                    level.eq(0),
                ]
            with m.Elif(monitor_push & ~stored_pop):
                m.d.sync += level.eq(level + 1)
            with m.Elif(stored_pop & ~monitor_push):
                m.d.sync += level.eq(level - 1)

        m.d.comb += self.underflows.eq(0)

        with m.If(self.clear | self.reset):
            m.d.sync += [
                self.overflow.eq(0),
                self.lost.eq(0),
                self.tokens.eq(0),
                self.packets.eq(0),
                self.observed.eq(0),
                self.overflows.eq(0),
                self.tokens_latched.eq(0),
                self.packets_latched.eq(0),
                self.observed_latched.eq(0),
                self.overflows_latched.eq(0),
                self.underflows_latched.eq(0),
                self.latched.eq(0),
            ]
        with m.Else():
            with m.If(self.lost_event):
                m.d.sync += self.lost.eq(1)
                with m.If(self.overflows != (1 << self.count_width) - 1):
                    m.d.sync += self.overflows.eq(self.overflows + 1)
                m.d.sync += self.overflow.eq(1)
            with m.If(main_transfer):
                with m.If(self.tokens != (1 << self.count_width) - 1):
                    m.d.sync += self.tokens.eq(self.tokens + 1)
                with m.If(payload_last):
                    with m.If(self.packets != (1 << self.count_width) - 1):
                        m.d.sync += self.packets.eq(self.packets + 1)
            with m.If(self.latch):
                m.d.sync += [
                    self.tokens_latched.eq(self.tokens),
                    self.packets_latched.eq(self.packets),
                    self.observed_latched.eq(self.observed),
                    self.overflows_latched.eq(self.overflows),
                    self.underflows_latched.eq(self.underflows),
                    self.latched.eq(1),
                ]

        if self.depth == 0:
            observed_push = Const(0)
        else:
            observed_push = monitor_push | bypass
        with m.If(self.clear | self.reset):
            m.d.sync += self.observed.eq(0)
        with m.Elif(observed_push):
            with m.If(self.observed != (1 << self.count_width) - 1):
                m.d.sync += self.observed.eq(self.observed + 1)

        return m


Tap = Monitor
Observer = Monitor
StreamMonitor = Monitor
Probe = Monitor
StreamTap = Monitor
StreamObserver = Monitor
