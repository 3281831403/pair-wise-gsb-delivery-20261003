from amaranth import *
from amaranth.lib import enum, wiring
from amaranth.lib.wiring import In, Out, connect, flipped
from amaranth.utils import exact_log2

from ..memory import MemoryMap


__all__ = ["CycleType", "BurstTypeExt", "Feature", "ArbiterState", "Signature", "Interface",
           "Decoder", "Arbiter"]


class CycleType(enum.Enum):
    """Wishbone Registered Feedback cycle type."""
    CLASSIC      = 0b000
    CONST_BURST  = 0b001
    INCR_BURST   = 0b010
    END_OF_BURST = 0b111


class BurstTypeExt(enum.Enum):
    """Wishbone Registered Feedback burst type extension."""
    LINEAR  = 0b00
    WRAP_4  = 0b01
    WRAP_8  = 0b10
    WRAP_16 = 0b11


class Feature(enum.Enum):
    """Optional Wishbone interface signals."""
    ERR   = "err"
    RTY   = "rty"
    STALL = "stall"
    LOCK  = "lock"
    CTI   = "cti"
    BTE   = "bte"


class ArbiterState(enum.Enum, shape=unsigned(2)):
    """State of the frame currently visible on the shared bus.

    ``IDLE`` means that no frame is in flight, ``BUSY`` means that a granted frame has not been
    terminated yet, and ``DONE`` means that the subordinate has asserted ACK, ERR, or RTY for
    the granted frame.  ``NONE``, ``ACTIVE``, and ``TERMINATED`` are aliases.
    """
    IDLE       = 0
    BUSY       = 1
    DONE       = 2
    NONE       = 0
    ACTIVE     = 1
    TERMINATED = 2


class Signature(wiring.Signature):
    """Wishbone interface signature.

    See the `Wishbone specification <https://opencores.org/howto/wishbone>`_ for description
    of the Wishbone signals. The ``RST_I`` and ``CLK_I`` signals are provided as a part of
    the clock domain that drives the interface.

    Parameters
    ----------
    addr_width : int
        Width of the address signal.
    data_width : ``8``, ``16``, ``32`` or ``64``
        Width of the data signals ("port size" in Wishbone terminology).
    granularity : ``8``, ``16``, ``32``, ``64`` or ``None``
        Granularity of select signals ("port granularity" in Wishbone terminology).
        Optional. If ``None`` (by default), the granularity is equal to ``data_width``.
    features : iter(:class:`Feature`)
        Selects additional signals that will be a part of this interface.
        Optional.

    Interface attributes
    --------------------
    The correspondence between the Amaranth-SoC signals and the Wishbone signals changes depending
    on whether the interface acts as an initiator or a target.

    adr : Signal(addr_width)
        Corresponds to Wishbone signal ``ADR_O`` (initiator) or ``ADR_I`` (target).
    dat_w : Signal(data_width)
        Corresponds to Wishbone signal ``DAT_O`` (initiator) or ``DAT_I`` (target).
    dat_r : Signal(data_width)
        Corresponds to Wishbone signal ``DAT_I`` (initiator) or ``DAT_O`` (target).
    sel : Signal(data_width // granularity)
        Corresponds to Wishbone signal ``SEL_O`` (initiator) or ``SEL_I`` (target).
    cyc : Signal()
        Corresponds to Wishbone signal ``CYC_O`` (initiator) or ``CYC_I`` (target).
    stb : Signal()
        Corresponds to Wishbone signal ``STB_O`` (initiator) or ``STB_I`` (target).
    we : Signal()
        Corresponds to Wishbone signal ``WE_O``  (initiator) or ``WE_I``  (target).
    ack : Signal()
        Corresponds to Wishbone signal ``ACK_I`` (initiator) or ``ACK_O`` (target).
    err : Signal()
        Optional. Corresponds to Wishbone signal ``ERR_I`` (initiator) or ``ERR_O`` (target).
    rty : Signal()
        Optional. Corresponds to Wishbone signal ``RTY_I`` (initiator) or ``RTY_O`` (target).
    stall : Signal()
        Optional. Corresponds to Wishbone signal ``STALL_I`` (initiator) or ``STALL_O`` (target).
    lock : Signal()
        Optional. Corresponds to Wishbone signal ``LOCK_O`` (initiator) or ``LOCK_I`` (target).
    cti : Signal()
        Optional. Corresponds to Wishbone signal ``CTI_O`` (initiator) or ``CTI_I`` (target).
    bte : Signal()
        Optional. Corresponds to Wishbone signal ``BTE_O`` (initiator) or ``BTE_I`` (target).
    """
    def __init__(self, *, addr_width, data_width, granularity=None, features=frozenset()):
        if granularity is None:
            granularity = data_width

        if not isinstance(addr_width, int) or addr_width < 0:
            raise TypeError(f"Address width must be a non-negative integer, not {addr_width!r}")
        if data_width not in (8, 16, 32, 64):
            raise ValueError(f"Data width must be one of 8, 16, 32, 64, not {data_width!r}")
        if granularity not in (8, 16, 32, 64):
            raise ValueError(f"Granularity must be one of 8, 16, 32, 64, not {granularity!r}")
        if granularity > data_width:
            raise ValueError(f"Granularity {granularity} may not be greater than data width "
                             f"{data_width}")
        for feature in features:
            Feature(feature) # raises ValueError if feature is invalid

        self._addr_width  = addr_width
        self._data_width  = data_width
        self._granularity = granularity
        self._features    = frozenset(Feature(f) for f in features)

        members = {
            "adr":   Out(self.addr_width),
            "dat_w": Out(self.data_width),
            "dat_r": In(self.data_width),
            "sel":   Out(self.data_width // self.granularity),
            "cyc":   Out(1),
            "stb":   Out(1),
            "we":    Out(1),
            "ack":   In(1),
        }
        if Feature.ERR in self.features:
            members["err"]   = In(1)
        if Feature.RTY in self.features:
            members["rty"]   = In(1)
        if Feature.STALL in self.features:
            members["stall"] = In(1)
        if Feature.LOCK in self.features:
            members["lock"]  = Out(1)
        if Feature.CTI in self.features:
            members["cti"]   = Out(CycleType)
        if Feature.BTE in self.features:
            members["bte"]   = Out(BurstTypeExt)
        super().__init__(members)

    @property
    def addr_width(self):
        return self._addr_width

    @property
    def data_width(self):
        return self._data_width

    @property
    def granularity(self):
        return self._granularity

    @property
    def features(self):
        return self._features

    def create(self, *, path=None, src_loc_at=0):
        """Create a compatible interface.

        See :meth:`wiring.Signature.create` for details.

        Returns
        -------
        An :class:`Interface` object using this signature.
        """
        return Interface(addr_width=self.addr_width, data_width=self.data_width,
                         granularity=self.granularity, features=self.features,
                         path=path, src_loc_at=1 + src_loc_at)

    def __eq__(self, other):
        """Compare signatures.

        Two signatures are equal if they have the same address width, data width, granularity and
        features.
        """
        return (isinstance(other, Signature) and
                self.addr_width == other.addr_width and
                self.data_width == other.data_width and
                self.granularity == other.granularity and
                self.features == other.features)

    def __repr__(self):
        return f"wishbone.Signature({self.members!r})"


class Interface(wiring.PureInterface):
    """Wishbone bus interface.

    Note that the data width of the underlying memory map of the interface is equal to port
    granularity, not port size. If port granularity is less than port size, then the address width
    of the underlying memory map is extended to reflect that.

    Parameters
    ----------
    addr_width : :class:`int`
        Width of the address signal. See :class:`Signature`.
    data_width : :class:`int`
        Width of the data signals. See :class:`Signature`.
    granularity : :class:`int`
        Granularity of select signals. Optional. See :class:`Signature`.
    features : iter(:class:`Feature`)
        Describes additional signals of this interface. Optional. See :class:`Signature`.
    path : iter(:class:`str`)
        Path to this Wishbone interface. Optional. See :class:`wiring.PureInterface`.

    Attributes
    ----------
    memory_map: :class:`MemoryMap`
        Memory map of the bus. Optional.
    """
    def __init__(self, *, addr_width, data_width, granularity=None, features=frozenset(),
                 path=None, src_loc_at=0):
        super().__init__(Signature(addr_width=addr_width, data_width=data_width,
                                   granularity=granularity, features=features),
                         path=path, src_loc_at=1 + src_loc_at)
        self._memory_map = None

    @property
    def addr_width(self):
        return self.signature.addr_width

    @property
    def data_width(self):
        return self.signature.data_width

    @property
    def granularity(self):
        return self.signature.granularity

    @property
    def features(self):
        return self.signature.features

    @property
    def memory_map(self):
        if self._memory_map is None:
            raise AttributeError(f"{self!r} does not have a memory map")
        return self._memory_map

    @memory_map.setter
    def memory_map(self, memory_map):
        if not isinstance(memory_map, MemoryMap):
            raise TypeError(f"Memory map must be an instance of MemoryMap, not {memory_map!r}")
        if memory_map.data_width != self.granularity:
            raise ValueError(f"Memory map has data width {memory_map.data_width}, which is "
                             f"not the same as bus interface granularity {self.granularity}")
        granularity_bits = exact_log2(self.data_width // self.granularity)
        effective_addr_width = self.addr_width + granularity_bits
        if memory_map.addr_width != max(1, effective_addr_width):
            raise ValueError(f"Memory map has address width {memory_map.addr_width}, which is "
                             f"not the same as the bus interface effective address width "
                             f"{effective_addr_width} (= {self.addr_width} address bits + "
                             f"{granularity_bits} granularity bits)")
        self._memory_map = memory_map

    def __repr__(self):
        return f"wishbone.Interface({self.signature!r})"


class _FeatureShim(wiring.Component):
    """A connector for Wishbone bus interfaces with mismatching features."""
    def __init__(self, addr_width, data_width, granularity=None, intr_features=frozenset(),
                 sub_features=frozenset()):
        super().__init__({
            "intr_bus": In(Signature(addr_width=addr_width, data_width=data_width,
                                     granularity=granularity, features=intr_features)),
            "sub_bus": Out(Signature(addr_width=addr_width, data_width=data_width,
                                     granularity=granularity, features=sub_features))})

    def elaborate(self, platform):
        m = Module()

        m.d.comb += [
            self.sub_bus.cyc.eq(self.intr_bus.cyc),
            self.sub_bus.stb.eq(self.intr_bus.stb),
            self.sub_bus.adr.eq(self.intr_bus.adr),
            self.sub_bus.sel.eq(self.intr_bus.sel),
            self.sub_bus.we.eq(self.intr_bus.we),
            self.sub_bus.dat_w.eq(self.intr_bus.dat_w),
            self.intr_bus.dat_r.eq(self.sub_bus.dat_r)
        ]
        if hasattr(self.sub_bus, "lock"):
            m.d.comb += self.sub_bus.lock.eq(getattr(self.intr_bus, "lock", self.intr_bus.cyc))
        if hasattr(self.sub_bus, "cti"):
            m.d.comb += self.sub_bus.cti.eq(getattr(self.intr_bus, "cti", CycleType.CLASSIC))
        if hasattr(self.sub_bus, "bte"):
            m.d.comb += self.sub_bus.bte.eq(getattr(self.intr_bus, "bte", BurstTypeExt.LINEAR))
        if hasattr(self.intr_bus, "err"):
            m.d.comb += self.intr_bus.err.eq(getattr(self.sub_bus, "err", 0))
        if hasattr(self.intr_bus, "rty"):
            m.d.comb += self.intr_bus.rty.eq(getattr(self.sub_bus, "rty", 0))

        # If the initiator doesn't have ERR or RTY, connect them to ACK.
        intr_ack_fanin = self.sub_bus.ack
        if hasattr(self.sub_bus, "err") and not hasattr(self.intr_bus, "err"):
            intr_ack_fanin |= self.sub_bus.err
        if hasattr(self.sub_bus, "rty") and not hasattr(self.intr_bus, "rty"):
            intr_ack_fanin |= self.sub_bus.rty
        m.d.comb += self.intr_bus.ack.eq(intr_ack_fanin)

        sub_ack_err_rty = self.sub_bus.ack \
                        | getattr(self.sub_bus, "err", 0) \
                        | getattr(self.sub_bus, "rty", 0)

        if hasattr(self.intr_bus, "stall") and hasattr(self.sub_bus, "stall"):
            # Pipelined initiator to pipelined subordinate.
            m.d.comb += self.intr_bus.stall.eq(self.sub_bus.stall)
        elif hasattr(self.intr_bus, "stall"):
            # Pipelined initiator to standard subordinate.
            m.d.comb += self.intr_bus.stall.eq(self.intr_bus.cyc & ~sub_ack_err_rty)
        elif hasattr(self.sub_bus, "stall"):
            # Standard initiator to pipelined subordinate.
            # In pipelined mode, a new transfer is initiated every clock cycle where STB is high
            # and STALL is low. To accomodate a standard mode initiator, STB is limited to a one-
            # clock pulse until the subordinate asserts ACK, ERR or RTY.
            with m.FSM():
                with m.State("IDLE"):
                    m.d.comb += self.sub_bus.stb.eq(self.intr_bus.stb)
                    with m.If(self.intr_bus.cyc & self.intr_bus.stb & ~self.sub_bus.stall):
                        m.next = "BUSY"
                with m.State("BUSY"):
                    m.d.comb += self.sub_bus.stb.eq(0)
                    with m.If(~self.intr_bus.cyc | sub_ack_err_rty):
                        m.next = "IDLE"

        return m


class Decoder(wiring.Component):
    """Wishbone bus decoder.

    An address decoder for subordinate Wishbone buses.

    Parameters
    ----------
    addr_width : :class:`int`
        Address width. See :class:`Signature`.
    data_width : :class:`int`
        Data width. See :class:`Signature`.
    granularity : :class:`int`
        Granularity. See :class:`Signature`
    features : iter(:class:`Feature`)
        Optional signal set. See :class:`Signature`.
    alignment : int, power-of-2 exponent
        Window alignment. Optional. See :class:`..memory.MemoryMap`.

    Attributes
    ----------
    bus : :class:`Interface`
        Wishbone bus providing access to subordinate buses.
    """
    def __init__(self, *, addr_width, data_width, granularity=None, features=frozenset(),
                 alignment=0, name=None):
        if granularity is None:
            granularity = data_width
        super().__init__({"bus": In(Signature(addr_width=addr_width, data_width=data_width,
                                              granularity=granularity, features=features))})
        self.bus.memory_map = MemoryMap(
                addr_width=max(1, addr_width + exact_log2(data_width // granularity)),
                data_width=granularity, alignment=alignment)
        self._subs = dict()

    def align_to(self, alignment):
        """Align the implicit address of the next window.

        See :meth:`MemoryMap.align_to` for details.
        """
        return self.bus.memory_map.align_to(alignment)

    def add(self, sub_bus, *, name=None, addr=None, sparse=False):
        """Add a window to a subordinate bus.

        The decoder can perform either sparse or dense address translation. If dense address
        translation is used (the default), the subordinate bus must have the same data width as
        the decoder; the window will be contiguous. If sparse address translation is used,
        the subordinate bus may have data width less than the data width of the decoder;
        the window may be discontiguous. In either case, the granularity of the subordinate bus
        must be equal to or less than the granularity of the decoder.

        See :meth:`MemoryMap.add_resource` for details.
        """
        if isinstance(sub_bus, wiring.FlippedInterface):
            sub_bus_unflipped = flipped(sub_bus)
        else:
            sub_bus_unflipped = sub_bus
        if not isinstance(sub_bus_unflipped, Interface):
            raise TypeError(f"Subordinate bus must be an instance of wishbone.Interface, not "
                            f"{sub_bus_unflipped!r}")
        if sub_bus.granularity > self.bus.granularity:
            raise ValueError(f"Subordinate bus has granularity {sub_bus.granularity}, which is "
                             f"greater than the decoder granularity {self.bus.granularity}")
        if not sparse:
            if sub_bus.data_width != self.bus.data_width:
                raise ValueError(f"Subordinate bus has data width {sub_bus.data_width}, which is "
                                 f"not the same as decoder data width {self.bus.data_width} "
                                 f"(required for dense address translation)")
        else:
            if sub_bus.granularity != sub_bus.data_width:
                raise ValueError(f"Subordinate bus has data width {sub_bus.data_width}, which is "
                                 f"not the same as its granularity {sub_bus.granularity} "
                                 f"(required for sparse address translation)")

        self._subs[sub_bus.memory_map] = sub_bus
        return self.bus.memory_map.add_window(sub_bus.memory_map, name=name, addr=addr,
                                              sparse=sparse)

    def elaborate(self, platform):
        m = Module()

        with m.Switch(self.bus.adr):
            for sub_map, sub_name, (sub_pattern, ratio) in self.bus.memory_map.window_patterns():
                sub_bus = self._subs[sub_map]
                m.submodules[f"shim_{sub_pattern.replace('-', 'x')}"] = shim = \
                    _FeatureShim(sub_bus.addr_width, sub_bus.data_width, sub_bus.granularity,
                                 intr_features=self.bus.features, sub_features=sub_bus.features)
                connect(m, shim.sub_bus, sub_bus)

                m.d.comb += [
                    shim.intr_bus.adr.eq(self.bus.adr << exact_log2(ratio)),
                    shim.intr_bus.dat_w.eq(self.bus.dat_w),
                    shim.intr_bus.sel.eq(Cat(sel.replicate(ratio) for sel in self.bus.sel)),
                    shim.intr_bus.we.eq(self.bus.we),
                    shim.intr_bus.stb.eq(self.bus.stb)
                ]
                if hasattr(self.bus, "lock"):
                    m.d.comb += shim.intr_bus.lock.eq(self.bus.lock)
                if hasattr(self.bus, "cti"):
                    m.d.comb += shim.intr_bus.cti.eq(self.bus.cti)
                if hasattr(self.bus, "bte"):
                    m.d.comb += shim.intr_bus.bte.eq(self.bus.bte)

                granularity_bits = exact_log2(self.bus.data_width // self.bus.granularity)
                with m.Case(sub_pattern[:-granularity_bits if granularity_bits > 0 else None]):
                    m.d.comb += [
                        shim.intr_bus.cyc.eq(self.bus.cyc),
                        self.bus.dat_r.eq(shim.intr_bus.dat_r),
                        self.bus.ack.eq(shim.intr_bus.ack)
                    ]
                    if hasattr(self.bus, "err"):
                        m.d.comb += self.bus.err.eq(shim.intr_bus.err)
                    if hasattr(self.bus, "rty"):
                        m.d.comb += self.bus.rty.eq(shim.intr_bus.rty)
                    if hasattr(self.bus, "stall"):
                        m.d.comb += self.bus.stall.eq(shim.intr_bus.stall)

        return m


class Arbiter(wiring.Component):
    """Wishbone bus arbiter.

    A bounded round-robin arbiter for initiators accessing a shared Wishbone bus.

    Once a frame has been granted, the initiator keeps the bus until the subordinate terminates
    the frame with ACK, ERR, or RTY.  A registered-feedback burst is additionally kept until
    CTI indicates the end of the burst, and a LOCKed sequence is kept while LOCK is asserted.
    At a legal frame boundary the arbiter rotates to the next waiting initiator.  If nobody else
    is waiting, the same initiator is immediately granted the next frame without an artificial
    idle cycle.

    If ``max_cycles`` is specified, an initiator that keeps one frame active for more cycles
    than its limit is aborted: the shared bus is released, ``timeout`` is asserted, and the
    initiator remains blocked until it negates CYC.  No ACK is fabricated for such a frame.
    If ``max_wait`` is specified, a waiting initiator that remains ungranted for at least that
    many clock cycles is reported on ``timeout`` and is selected at the next legal boundary.
    The waiting bound is meaningful when initiators obey their cycle limits and the subordinate
    terminates requests within the negotiated latency; both limits are observable rather than
    silently converted into successful transfers.

    Parameters
    ----------
    addr_width : int
        Address width. See :class:`Signature`.
    data_width : int
        Data width. See :class:`Signature`.
    granularity : int
        Granularity. See :class:`Signature`
    features : iter(:class:`Feature`)
        Optional signal set. See :class:`Signature`.
    max_cycles : int or ``None``
        Default maximum number of clock cycles for one granted frame. Optional. A value of
        ``None`` disables cycle-timeout enforcement by default.
    max_wait : int or ``None``
        Default maximum number of clock cycles an initiator may wait for a grant. Optional.

    Attributes
    ----------
    bus : :class:`Interface`
        Shared Wishbone bus.
    state : :class:`ArbiterState`
        State of the frame on the shared bus.
    status : :class:`ArbiterState`
        Alias of ``state``.
    grant_valid : :class:`Signal`
        Asserted while a request is selected on the shared bus.
    cycle_timeout : :class:`Signal`
        Asserted when the granted frame stays active without a legal termination for longer
        than ``max_cycles``.
    wait_timeout : :class:`Signal`
        Asserted while an initiator has waited for a grant for at least ``max_wait`` cycles.
    timeout : :class:`Signal`
        Aggregation of ``cycle_timeout`` and ``wait_timeout``.  Overlong frames remain visible
        as a level while their CYC is asserted, and expired waiters remain visible until they
        are granted or withdraw their request.
    """
    def __init__(self, *, addr_width, data_width, granularity=None, features=frozenset(),
                 max_cycles=None, max_wait=None, timeout=None):
        if timeout is not None:
            if max_cycles is not None:
                raise TypeError("The timeout alias and max_cycles may not be used together")
            max_cycles = timeout
        if max_cycles is not None and (not isinstance(max_cycles, int) or max_cycles <= 0):
            raise ValueError(f"Maximum cycle count must be a positive integer, not "
                             f"{max_cycles!r}")
        if max_wait is not None and (not isinstance(max_wait, int) or max_wait <= 0):
            raise ValueError(f"Maximum wait count must be a positive integer, not {max_wait!r}")
        super().__init__({
            "bus":       Out(Signature(addr_width=addr_width, data_width=data_width,
                                       granularity=granularity, features=features)),
            "state":     Out(ArbiterState),
            "status":    Out(ArbiterState),
            "grant_valid": Out(1),
            "cycle_timeout": Out(1),
            "wait_timeout": Out(1),
            "timeout":   Out(1),
        })
        self._intrs = []
        self._max_cycles = max_cycles
        self._max_wait = max_wait
        self._intr_max_cycles = []
        self._intr_max_wait = []

    def add(self, intr_bus, *, max_cycles=None, max_wait=None):
        """Add an initiator bus to the arbiter.

        The initiator bus must have the same address width and data width as the arbiter. The
        granularity of the initiator bus must be greater than or equal to the granularity of
        the arbiter.

        The optional ``max_cycles`` and ``max_wait`` arguments override the arbiter-wide defaults
        for this initiator.
        """
        if not isinstance(intr_bus, Interface):
            raise TypeError(f"Initiator bus must be an instance of wishbone.Interface, not "
                            f"{intr_bus!r}")
        if intr_bus.addr_width != self.bus.addr_width:
            raise ValueError(f"Initiator bus has address width {intr_bus.addr_width}, which is "
                             f"not the same as arbiter address width {self.bus.addr_width}")
        if intr_bus.granularity < self.bus.granularity:
            raise ValueError(f"Initiator bus has granularity {intr_bus.granularity}, which is "
                             f"lesser than the arbiter granularity {self.bus.granularity}")
        if intr_bus.data_width != self.bus.data_width:
            raise ValueError(f"Initiator bus has data width {intr_bus.data_width}, which is not "
                             f"the same as arbiter data width {self.bus.data_width}")
        if max_cycles is not None and (not isinstance(max_cycles, int) or max_cycles <= 0):
            raise ValueError(f"Maximum cycle count must be a positive integer, not "
                             f"{max_cycles!r}")
        if max_wait is not None and (not isinstance(max_wait, int) or max_wait <= 0):
            raise ValueError(f"Maximum wait count must be a positive integer, not {max_wait!r}")
        self._intrs.append(intr_bus)
        self._intr_max_cycles.append(max_cycles)
        self._intr_max_wait.append(max_wait)

    def elaborate(self, platform):
        m = Module()

        count = len(self._intrs)

        m.d.comb += [
            self.bus.cyc.eq(0),
            self.bus.stb.eq(0),
            self.bus.adr.eq(0),
            self.bus.dat_w.eq(0),
            self.bus.sel.eq(0),
            self.bus.we.eq(0),
            self.state.eq(ArbiterState.IDLE),
            self.status.eq(ArbiterState.IDLE),
            self.grant_valid.eq(0),
            self.cycle_timeout.eq(0),
            self.wait_timeout.eq(0),
            self.timeout.eq(0),
        ]
        if hasattr(self.bus, "lock"):
            m.d.comb += self.bus.lock.eq(0)
        if hasattr(self.bus, "cti"):
            m.d.comb += self.bus.cti.eq(CycleType.CLASSIC)
        if hasattr(self.bus, "bte"):
            m.d.comb += self.bus.bte.eq(BurstTypeExt.LINEAR)

        if count == 0:
            return m

        requests = Signal(count)
        blocked = Signal(count)
        request_mask = Signal(count)
        any_request = Signal()
        other_request = Signal()
        candidate = Signal(range(count))
        candidate_normal = Signal(range(count))
        candidate_urgent = Signal(range(count))
        urgent_mask = Signal(count)
        any_urgent = Signal()
        # The initial round-robin pointer is the predecessor of initiator 0.
        rr = Signal(range(count), init=count - 1)
        owner = Signal(range(count))
        active = Signal()
        selected = Signal(range(count))
        selected_valid = Signal()
        owner_cyc = Signal()
        owner_cti = Signal(CycleType)
        owner_lock = Signal()
        burst_continues = Signal()
        terminated = Signal()
        cycle_count = Signal()
        cycle_timeout = Signal()
        timeout_pulse = Signal()
        blocked_active = Signal()
        wait_timeout = Signal()

        cycle_limits = [
            limit if limit is not None else self._max_cycles
            for limit in self._intr_max_cycles
        ]
        wait_limits = [
            limit if limit is not None else self._max_wait
            for limit in self._intr_max_wait
        ]
        max_cycle_limit = max((limit for limit in cycle_limits if limit is not None),
                              default=None)
        max_wait_limit = max((limit for limit in wait_limits if limit is not None),
                             default=None)
        if max_cycle_limit is not None:
            cycle_count = Signal(range(max_cycle_limit + 1))
        if max_wait_limit is not None:
            wait_count = [Signal(range(max_wait_limit + 1)) for _ in range(count)]
            wait_expired = Signal(count)

        m.d.comb += [
            requests.eq(Cat(intr_bus.cyc for intr_bus in self._intrs)),
            request_mask.eq(Cat(intr_bus.cyc & ~blocked[i]
                                for i, intr_bus in enumerate(self._intrs))),
            any_request.eq(request_mask.any()),
            other_request.eq(0),
            blocked_active.eq((blocked & requests).any()),
            cycle_timeout.eq(0),
            wait_timeout.eq(0),
        ]

        def rotate(mask, result):
            with m.Switch(rr):
                for i in range(count):
                    with m.Case(i):
                        first = True
                        for offset in range(1, count + 1):
                            index = (i + offset) % count
                            if first:
                                context = m.If(mask[index])
                                first = False
                            else:
                                context = m.Elif(mask[index])
                            with context:
                                m.d.comb += result.eq(index)
                        with m.Else():
                            m.d.comb += result.eq(0)

        rotate(request_mask, candidate_normal)
        with m.Switch(owner):
            for i in range(count):
                with m.Case(i):
                    with m.If(request_mask[i]):
                        m.d.comb += other_request.eq(
                            (request_mask & ~(1 << i)).any())

        # A request that reached its wait limit is preferred at the next boundary.
        if max_wait_limit is not None:
            m.d.comb += wait_expired.eq(0)
            for i, limit in enumerate(wait_limits):
                if limit is None:
                    continue
                with m.If(self._intrs[i].cyc & (wait_count[i] >= limit)):
                    m.d.comb += wait_expired[i].eq(1)
            m.d.comb += urgent_mask.eq(request_mask & wait_expired)
            m.d.comb += any_urgent.eq(urgent_mask.any())
            rotate(urgent_mask, candidate_urgent)
            with m.If(any_urgent):
                m.d.comb += candidate.eq(candidate_urgent)
            with m.Else():
                m.d.comb += candidate.eq(candidate_normal)
        else:
            m.d.comb += candidate.eq(candidate_normal)

        with m.Switch(owner):
            for i, intr_bus in enumerate(self._intrs):
                with m.Case(i):
                    m.d.comb += owner_cyc.eq(intr_bus.cyc)
                    if hasattr(intr_bus, "cti"):
                        m.d.comb += owner_cti.eq(intr_bus.cti)
                    if hasattr(intr_bus, "lock"):
                        m.d.comb += owner_lock.eq(intr_bus.lock)

        m.d.comb += burst_continues.eq((owner_cti == CycleType.CONST_BURST) |
                                       (owner_cti == CycleType.INCR_BURST))

        m.d.comb += selected.eq(0)
        m.d.comb += selected_valid.eq(0)
        with m.If(active & owner_cyc):
            m.d.comb += [
                selected.eq(owner),
                selected_valid.eq(1),
            ]
        with m.Elif(any_request):
            m.d.comb += [
                selected.eq(candidate),
                selected_valid.eq(1),
            ]

        m.d.comb += self.grant_valid.eq(selected_valid)

        terminated_value = self.bus.ack
        if hasattr(self.bus, "err"):
            terminated_value = terminated_value | self.bus.err
        if hasattr(self.bus, "rty"):
            terminated_value = terminated_value | self.bus.rty
        m.d.comb += terminated.eq(terminated_value)

        with m.Switch(selected):
            for i, intr_bus in enumerate(self._intrs):
                m.submodules[f"shim_{i}"] = shim = \
                    _FeatureShim(intr_bus.addr_width, intr_bus.data_width, intr_bus.granularity,
                                 intr_features=intr_bus.features, sub_features=self.bus.features)
                connect(m, intr_bus, shim.intr_bus)

                m.d.comb += shim.sub_bus.dat_r.eq(0)
                if hasattr(self.bus, "stall"):
                    m.d.comb += shim.sub_bus.stall.eq(1)

                with m.Case(i):
                    ratio = intr_bus.granularity // self.bus.granularity
                    m.d.comb += [
                        self.bus.adr.eq(Mux(selected_valid, shim.sub_bus.adr, 0)),
                        self.bus.dat_w.eq(Mux(selected_valid, shim.sub_bus.dat_w, 0)),
                        self.bus.sel.eq(Mux(selected_valid,
                                            Cat(sel.replicate(ratio)
                                                for sel in shim.sub_bus.sel), 0)),
                        self.bus.we.eq(Mux(selected_valid, shim.sub_bus.we, 0)),
                        self.bus.cyc.eq(shim.sub_bus.cyc & selected_valid),
                        self.bus.stb.eq(shim.sub_bus.stb & selected_valid),
                        shim.sub_bus.dat_r.eq(Mux(selected_valid, self.bus.dat_r, 0)),
                        shim.sub_bus.ack.eq(self.bus.ack & selected_valid),
                    ]
                    if hasattr(self.bus, "lock"):
                        m.d.comb += self.bus.lock.eq(
                            Mux(selected_valid, shim.sub_bus.lock, 0))
                    if hasattr(self.bus, "cti"):
                        m.d.comb += self.bus.cti.eq(
                            Mux(selected_valid, shim.sub_bus.cti, 0))
                    if hasattr(self.bus, "bte"):
                        m.d.comb += self.bus.bte.eq(
                            Mux(selected_valid, shim.sub_bus.bte, 0))
                    if hasattr(self.bus, "err"):
                        m.d.comb += shim.sub_bus.err.eq(self.bus.err & selected_valid)
                    if hasattr(self.bus, "rty"):
                        m.d.comb += shim.sub_bus.rty.eq(self.bus.rty & selected_valid)
                    if hasattr(self.bus, "stall"):
                        m.d.comb += shim.sub_bus.stall.eq(self.bus.stall)

        with m.If(self.bus.cyc & self.bus.stb):
            with m.If(terminated):
                m.d.comb += [
                    self.state.eq(ArbiterState.DONE),
                    self.status.eq(ArbiterState.DONE),
                ]
            with m.Else():
                m.d.comb += [
                    self.state.eq(ArbiterState.BUSY),
                    self.status.eq(ArbiterState.BUSY),
                ]

        if max_cycle_limit is not None:
            owner_cycle_limit = Signal(range(max_cycle_limit + 1))
            m.d.comb += owner_cycle_limit.eq(0)
            for i, limit in enumerate(cycle_limits):
                if limit is not None:
                    with m.If(owner == i):
                        m.d.comb += owner_cycle_limit.eq(limit)
            with m.If(active & (owner_cycle_limit != 0)):
                with m.If(cycle_count + 1 >= owner_cycle_limit):
                    with m.If(~terminated | burst_continues | owner_lock):
                        m.d.comb += cycle_timeout.eq(1)

        m.d.sync += timeout_pulse.eq(0)

        def advance_count():
            if max_cycle_limit is not None:
                m.d.sync += cycle_count.eq(cycle_count + 1)

        def reset_count():
            if max_cycle_limit is not None:
                m.d.sync += cycle_count.eq(0)

        with m.If(active):
            with m.If(~owner_cyc):
                # The initiator withdrew CYC (or terminated the burst by dropping it).
                with m.If(any_request):
                    m.d.sync += [
                        owner.eq(candidate),
                        rr.eq(candidate),
                        active.eq(1),
                    ]
                    reset_count()
                with m.Else():
                    m.d.sync += active.eq(0)
                    reset_count()
            with m.Elif(terminated):
                with m.If(burst_continues | owner_lock):
                    # Do not split a CTI burst or a LOCKed sequence.
                    with m.If(cycle_timeout):
                        m.d.sync += [
                            blocked.bit_select(owner, 1).eq(1),
                            active.eq(0),
                            timeout_pulse.eq(1),
                        ]
                        reset_count()
                    with m.Else():
                        advance_count()
                with m.Else():
                    # This is a legal frame boundary.  Serve the next waiter, or keep the
                    # current initiator without an idle cycle when it is the only requester.
                    with m.If(other_request):
                        m.d.sync += [
                            owner.eq(candidate),
                            rr.eq(candidate),
                            active.eq(1),
                        ]
                        reset_count()
                    with m.Else():
                        m.d.sync += rr.eq(owner)
                        reset_count()
            with m.Else():
                with m.If(cycle_timeout):
                    m.d.sync += [
                        blocked.bit_select(owner, 1).eq(1),
                        active.eq(0),
                        timeout_pulse.eq(1),
                    ]
                    reset_count()
                with m.Else():
                    advance_count()
        with m.Else():
            with m.If(any_request):
                m.d.sync += [
                    owner.eq(candidate),
                    rr.eq(candidate),
                    active.eq(1),
                ]
                reset_count()

        if max_wait_limit is not None:
            for i, limit in enumerate(wait_limits):
                if limit is None:
                    continue
                with m.If(~self._intrs[i].cyc | (selected_valid & (selected == i))):
                    m.d.sync += wait_count[i].eq(0)
                with m.Elif(self._intrs[i].cyc & (wait_count[i] < limit)):
                    m.d.sync += wait_count[i].eq(wait_count[i] + 1)
            m.d.comb += wait_timeout.eq((wait_expired & request_mask).any())

        for i, intr_bus in enumerate(self._intrs):
            with m.If(~intr_bus.cyc):
                m.d.sync += blocked[i].eq(0)

        m.d.comb += [
            self.cycle_timeout.eq(timeout_pulse | cycle_timeout | blocked_active),
            self.wait_timeout.eq(wait_timeout),
            self.timeout.eq(self.cycle_timeout | self.wait_timeout),
        ]

        return m
