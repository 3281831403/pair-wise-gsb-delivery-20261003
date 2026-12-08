from amaranth import *
from amaranth.lib import enum, wiring
from amaranth.lib.wiring import In, Out
from amaranth.utils import ceil_log2


__all__ = ["Source", "EventMap", "Monitor", "BoundedMonitor"]


class Source(wiring.PureInterface):
    class Trigger(enum.Enum):
        """Event trigger mode."""
        LEVEL = "level"
        RISE  = "rise"
        FALL  = "fall"

    class Signature(wiring.Signature):
        """Event source signature.

        Parameters
        ----------
        trigger : :class:`Source.Trigger`
            Trigger mode. An event can be edge- or level-triggered by the input line.

        Interface attributes
        --------------------
        i : Signal()
            Input line. Sampled in order to detect an event.
        trg : Signal()
            Event trigger. Asserted when an event occurs, according to the trigger mode.
        """
        def __init__(self, *, trigger="level"):
            super().__init__({
                "i":   Out(1),
                "trg": In(1),
            })
            self._trigger = Source.Trigger(trigger)

        @property
        def trigger(self):
            return self._trigger

        def create(self, *, path=None, src_loc_at=0):
            """Create a compatible interface.

            See :meth:`wiring.Signature.create` for details.

            Returns
            -------
            A :class:`Source` object using this signature.
            """
            return Source(trigger=self.trigger, path=path, src_loc_at=1 + src_loc_at)

        def __eq__(self, other):
            """Compare signatures.

            Two signatures are equal if they have the same trigger mode.
            """
            return isinstance(other, Source.Signature) and self.trigger == other.trigger

        def __repr__(self):
            return f"event.Source.Signature({self.members!r})"

    """Event source interface.

    Parameters
    ----------
    trigger : :class:`Source.Trigger`
        Trigger mode. An event can be edge- or level-triggered by the input line.
    path : iter(:class:`str`)
        Path to this event source interface. Optional. See :class:`wiring.PureInterface`.

    Attributes
    ----------
    event_map : :class:`EventMap`
        A collection of event sources.
    """
    def __init__(self, *, trigger="level", path=None, src_loc_at=0):
        super().__init__(Source.Signature(trigger=trigger), path=path, src_loc_at=1 + src_loc_at)
        self._event_map = None

    @property
    def trigger(self):
        return self.signature.trigger

    @property
    def event_map(self):
        if self._event_map is None:
            raise AttributeError(f"{self!r} does not have an event map")
        return self._event_map

    @event_map.setter
    def event_map(self, event_map):
        if not isinstance(event_map, EventMap):
            raise TypeError(f"Event map must be an instance of EventMap, not {event_map!r}")
        event_map.freeze()
        self._event_map = event_map

    def __repr__(self):
        return f"event.Source({self.signature!r})"


class EventMap:
    """Event map.

    An event map is a description of a set of events. It is built by adding event sources
    and can be queried later to determine their index. Event indexing is done implicitly by
    increment, starting at 0.
    """
    def __init__(self):
        self._sources = dict()
        self._frozen  = False

    @property
    def size(self):
        """Size of the event map.

        Return value
        ------------
        The number of event sources in the map.
        """
        return len(self._sources)

    def freeze(self):
        """Freeze the event map.

        Once the event map is frozen, sources cannot be added anymore.
        """
        self._frozen = True

    def add(self, src):
        """Add an event source.

        Arguments
        ---------
        src : :class:`Source`
            Event source.

        Exceptions
        ----------
        Raises :exn:`ValueError` if the event map is frozen.
        """
        if self._frozen:
            raise ValueError("Event map has been frozen. Cannot add source")
        if not isinstance(src, Source):
            raise TypeError(f"Event source must be an instance of event.Source, not {src!r}")
        if id(src) not in self._sources:
            self._sources[id(src)] = src, self.size

    def index(self, src):
        """Get the index corresponding to an event source.

        Arguments
        ---------
        src : :class:`Source`
            Event source.

        Return value
        ------------
        The index of the source.

        Exceptions
        ----------
        Raises :exn:`KeyError` if the source is not found.
        """
        if not isinstance(src, Source):
            raise TypeError(f"Event source must be an instance of event.Source, not {src!r}")
        _, index = self._sources[id(src)]
        return index

    def sources(self):
        """Iterate event sources.

        Yield values
        ------------
        A tuple ``src, index`` corresponding to an event source and its index.
        """
        yield from self._sources.values()


class Monitor(wiring.Component):
    """Event monitor.

    A monitor for subordinate event sources.

    Parameters
    ----------
    event_map : :class:`EventMap`
        A collection of event sources.
    trigger : :class:`Source.Trigger`
        Trigger mode. See :class:`Source`.

    Attributes
    ----------
    src : :class:`Source`
        Event source. Its input is asserted when a subordinate event is enabled and pending.
    enable : Signal(event_map.size), bit mask, in
        Enabled events.
    pending : Signal(event_map.size), bit mask, out
        Pending events.
    clear : Signal(event_map.size), bit mask, in
        Clear selected pending events.
    """
    def __init__(self, event_map, *, trigger="level"):
        if not isinstance(event_map, EventMap):
            raise TypeError(f"Event map must be an instance of EventMap, not {event_map!r}")
        super().__init__({
            "src":     Out(Source.Signature(trigger=trigger)),
            "enable":  In(event_map.size),
            "pending": In(event_map.size),
            "clear":   In(event_map.size),
        })
        self.src.event_map = event_map

    def elaborate(self, platform):
        m = Module()

        for sub, index in self.src.event_map.sources():
            if sub.trigger != Source.Trigger.LEVEL:
                sub_i_r = Signal.like(sub.i, name_suffix="_r")
                m.d.sync += sub_i_r.eq(sub.i)

            if sub.trigger == Source.Trigger.LEVEL:
                m.d.comb += sub.trg.eq(sub.i)
            elif sub.trigger == Source.Trigger.RISE:
                m.d.comb += sub.trg.eq(~sub_i_r &  sub.i)
            elif sub.trigger == Source.Trigger.FALL:
                m.d.comb += sub.trg.eq( sub_i_r & ~sub.i)
            else:
                assert False # :nocov:

            with m.If(sub.trg):
                m.d.sync += self.pending[index].eq(1)
            with m.Elif(self.clear[index]):
                m.d.sync += self.pending[index].eq(0)

        m.d.comb += self.src.i.eq((self.enable & self.pending).any())

        return m


class BoundedMonitor(wiring.Component):
    """Bounded event monitor.

    A monitor for subordinate event sources that keeps a bounded, saturating count of
    edge-triggered events instead of a single pending bit.

    Every edge source can be used in one of two modes:

    * *flag mode* (the default): a single sticky pending bit, identical in behavior to
      :class:`Monitor`. It adds no pipeline stage and no extra latency.
    * *count mode* (selected through the ``counted`` argument): a bounded counter of width
      ``count_width`` plus an explicit, sticky saturation flag. The counter records how many
      accepted events have not yet been acknowledged, capped at ``2 ** count_width - 1``; once an
      event arrives while the counter is already at its capacity, the saturation flag is raised so
      that software can tell "capacity reached and overflowed" apart from an ordinary, merely
      non-zero event count.

    Level-triggered sources always keep their original meaning: their pending state follows the
    input line directly, so clearing one while its line stays asserted re-asserts it immediately.

    A simple, single-cycle peripheral bus exposes the state. Reads and writes are separate, valid
    bus cycles (``r_stb`` and ``w_stb``); a write acknowledges (removes) events of the selected
    source while a read observes its state. An event accepted on the same clock edge as an
    acknowledgment write is retained, so the remaining count always matches the number of events
    actually accepted minus the number actually acknowledged. Masking a source through ``enable``
    only gates its interrupt output; it never alters, drops, or clears recorded state.

    Parameters
    ----------
    event_map : :class:`EventMap`
        A collection of event sources.
    counted : iterable of :class:`Source`
        Edge-triggered sources that use count mode. Every other source uses flag mode.
        Level-triggered sources cannot be counted.
    count_width : int
        Width in bits of every bounded counter; the recordable capacity is
        ``2 ** count_width - 1``.
    trigger : :class:`Source.Trigger`
        Trigger mode of the aggregated interrupt output. See :class:`Source`.

    Attributes
    ----------
    src : :class:`Source`
        Aggregated event source. Its input line is asserted when a subordinate event is enabled
        and pending.
    enable : Signal(event_map.size), bit mask, in
        Per-source interrupt enable. Masked sources keep recording; only their output is gated.
    pending : Signal(event_map.size), bit mask, out
        Per-source pending flag, combinational. Asserted while a source has an event to report:
        a set flag bit, a non-zero bounded count, or an asserted level line.
    saturated : Signal(event_map.size), bit mask, out
        Per-source saturation flag, combinational. Only meaningful for counted sources; asserted
        once at least one event was lost because the bounded counter was full.
    addr : Signal(addr_width), in
        Selects the source accessed on the bus.
    r_stb : Signal(), in
        Read strobe. When asserted, ``r_data`` carries the state of the source selected by
        ``addr``.
    r_data : Signal(count_width + 1), out
        Read data. Bit ``count_width`` is the saturation flag (count mode) or pending bit
        (flag/level mode); bits ``count_width - 1 .. 0`` are the bounded count (count mode) or
        zero otherwise.
    w_stb : Signal(), in
        Write strobe. When asserted, the write acknowledges events of the source selected by
        ``addr``.
    w_data : Signal(count_width + 1), in
        Write data. For counted sources the low ``count_width`` bits give the number of events to
        acknowledge; for flag/level sources bit 0 clears the pending state.
    """
    def __init__(self, event_map, *, counted=(), count_width=2, trigger="level"):
        if not isinstance(count_width, int) or count_width <= 0:
            raise ValueError(f"Count width must be a positive integer, not {count_width!r}")
        if not isinstance(event_map, EventMap):
            raise TypeError(f"Event map must be an instance of EventMap, not {event_map!r}")

        indexed = dict(event_map.sources())
        counted_set = set()
        for sub in counted:
            if not isinstance(sub, Source):
                raise TypeError(f"Counted source must be an instance of event.Source, not {sub!r}")
            if sub.trigger == Source.Trigger.LEVEL:
                raise ValueError("Level-triggered sources cannot be counted")
            if sub not in indexed:
                raise ValueError("Counted source must be part of the event map")
            counted_set.add(indexed[sub])

        self._counted     = counted_set
        self._count_width = count_width
        self._capacity    = 2 ** count_width - 1

        addr_width = max(1, ceil_log2(event_map.size))
        super().__init__({
            "src":       Out(Source.Signature(trigger=trigger)),
            "enable":    In(event_map.size),
            "pending":   Out(event_map.size),
            "saturated": Out(event_map.size),
            "addr":      In(addr_width),
            "r_stb":     In(1),
            "r_data":    Out(count_width + 1),
            "w_stb":     In(1),
            "w_data":    In(count_width + 1),
        })
        self.src.event_map = event_map

    @property
    def capacity(self):
        """Recordable capacity of each bounded counter (``2 ** count_width - 1``)."""
        return self._capacity

    def elaborate(self, platform):
        m = Module()

        # Per-source recorded state, indexed like the event map.
        flag_reg   = [Signal(name=f"flag_{index}")  for index in range(self.src.event_map.size)]
        count_reg  = [Signal(self._count_width, name=f"count_{index}")
                      for index in range(self.src.event_map.size)]
        sat_reg    = [Signal(name=f"sat_{index}")   for index in range(self.src.event_map.size)]
        self._flag_regs  = flag_reg
        self._count_regs = count_reg
        self._sat_regs   = sat_reg

        for sub, index in self.src.event_map.sources():
            is_counted = index in self._counted

            # Edge detection: one register stage, shared by flag and count mode.
            if sub.trigger != Source.Trigger.LEVEL:
                sub_i_r = Signal.like(sub.i, name_suffix="_r")
                m.d.sync += sub_i_r.eq(sub.i)

            if sub.trigger == Source.Trigger.LEVEL:
                m.d.comb += sub.trg.eq(sub.i)
            elif sub.trigger == Source.Trigger.RISE:
                m.d.comb += sub.trg.eq(~sub_i_r &  sub.i)
            elif sub.trigger == Source.Trigger.FALL:
                m.d.comb += sub.trg.eq( sub_i_r & ~sub.i)
            else:
                assert False # :nocov:

            write_sel  = self.w_stb & (self.addr == index)

            if sub.trigger == Source.Trigger.LEVEL:
                # Level sources keep their original semantics: the line itself is the pending
                # state, and a clear only takes effect while the line is deasserted.
                with m.If(sub.trg):
                    m.d.sync += flag_reg[index].eq(1)
                with m.Elif(write_sel & self.w_data[0]):
                    m.d.sync += flag_reg[index].eq(0)

            elif is_counted:
                # Acknowledge at most the currently recorded number of events.
                ack = Signal(self._count_width, name=f"ack_{index}")
                m.d.comb += ack.eq(Mux(self.w_data[:self._count_width] > count_reg[index],
                                       count_reg[index],
                                       self.w_data[:self._count_width]))

                base = Signal(self._count_width, name=f"base_{index}")
                with m.If(write_sel):
                    m.d.comb += base.eq(count_reg[index] - ack)
                with m.Else():
                    m.d.comb += base.eq(count_reg[index])

                saturated_next = Signal(name=f"sat_next_{index}")
                with m.If(write_sel & (base == 0) & ~sub.trg):
                    # A full drain with no incoming event clears the sticky overflow flag.
                    m.d.comb += saturated_next.eq(0)
                with m.Else():
                    m.d.comb += saturated_next.eq(
                        sat_reg[index] | (sub.trg & (base == self._capacity)))
                m.d.sync += sat_reg[index].eq(saturated_next)

                with m.If(sub.trg):
                    # Saturate; the counter never wraps, so a lost event is reported by sat_reg.
                    m.d.sync += count_reg[index].eq(Mux(base == self._capacity,
                                                        self._capacity, base + 1))
                with m.Else():
                    m.d.sync += count_reg[index].eq(base)

            else:
                # Flag mode: exactly the original single-bit behavior, no added latency.
                with m.If(sub.trg):
                    m.d.sync += flag_reg[index].eq(1)
                with m.Elif(write_sel & self.w_data[0]):
                    m.d.sync += flag_reg[index].eq(0)

            if is_counted:
                m.d.comb += self.pending[index].eq(count_reg[index] != 0)
                m.d.comb += self.saturated[index].eq(sat_reg[index])
            else:
                m.d.comb += self.pending[index].eq(flag_reg[index])

        # The aggregated interrupt is a purely combinational mask of the pending state, so
        # masking changes the output immediately and never modifies recorded state.
        m.d.comb += self.src.i.eq((self.enable & self.pending).any())

        # Read path: a single, fully assigned multiplexer (no latches), valid while r_stb is
        # asserted. Reads are side-effect free and independent of write cycles.
        for sub, index in self.src.event_map.sources():
            with m.If(self.r_stb & (self.addr == index)):
                if index in self._counted:
                    m.d.comb += self.r_data.eq(Cat(count_reg[index], sat_reg[index]))
                else:
                    m.d.comb += self.r_data.eq(Cat(C(0, self._count_width), flag_reg[index]))

        return m
