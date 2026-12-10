from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, connect, flipped

from .bus import Feature, Interface, Signature, _FeatureShim


__all__ = ["GranularityDecoder"]


class _Route:
    def __init__(self, sub_bus, start, stop):
        self.sub_bus = sub_bus
        self.start = start
        self.stop = stop


class GranularityDecoder(wiring.Component):
    """Wishbone decoder for targets with different select granularities.

    The upstream bus may use byte-sized select lanes while one subordinate only
    accepts a complete wider word and another subordinate accepts individual
    byte lanes. Address windows are explicitly assigned in units of the
    upstream ``adr`` signal.

    Valid transactions are routed through the feature shim without adding a
    register stage. A selection that is not complete at a coarser subordinate
    granularity is not forwarded and receives ``ERR`` combinationally, which is
    visible within one clock edge and therefore within two cycles.
    """
    def __init__(self, *, addr_width, data_width=32, granularity=8,
                 features=frozenset()):
        features = frozenset(Feature(feature) for feature in features)
        if Feature.ERR not in features:
            features = features | {Feature.ERR}
        super().__init__({
            "bus": In(Signature(addr_width=addr_width, data_width=data_width,
                                granularity=granularity, features=features))
        })
        self._routes = []

    def add(self, sub_bus, *, addr, size=None):
        """Add an explicitly addressed subordinate window.

        ``addr`` and ``size`` are expressed in units of the upstream address
        signal. When ``size`` is omitted, the subordinate address width is used
        as the number of addressable words.
        """
        if isinstance(sub_bus, wiring.FlippedInterface):
            sub_bus_unflipped = flipped(sub_bus)
        else:
            sub_bus_unflipped = sub_bus
        if not isinstance(sub_bus_unflipped, Interface):
            raise TypeError(f"Subordinate bus must be an instance of wishbone.Interface, "
                            f"not {sub_bus_unflipped!r}")
        if sub_bus_unflipped.data_width != self.bus.data_width:
            raise ValueError(
                f"Subordinate bus has data width {sub_bus_unflipped.data_width}, which "
                f"is not the same as decoder data width {self.bus.data_width}")
        if not isinstance(addr, int) or addr < 0:
            raise TypeError(f"Address must be a non-negative integer, not {addr!r}")
        if size is None:
            size = 1 << sub_bus_unflipped.addr_width
        if not isinstance(size, int) or size <= 0:
            raise TypeError(f"Window size must be a positive integer, not {size!r}")

        stop = addr + size
        if stop > (1 << self.bus.addr_width):
            raise ValueError(f"Address range {addr:#x}..{stop:#x} is out of bounds for "
                             f"address width {self.bus.addr_width}")
        for route in self._routes:
            if addr < route.stop and route.start < stop:
                raise ValueError(f"Address range {addr:#x}..{stop:#x} overlaps with "
                                 f"{route.start:#x}..{route.stop:#x}")

        route = _Route(sub_bus, addr, stop)
        self._routes.append(route)
        return addr, stop

    def _select_translation(self, route):
        upstream_count = self.bus.data_width // self.bus.granularity
        downstream_count = route.sub_bus.data_width // route.sub_bus.granularity

        if route.sub_bus.granularity == self.bus.granularity:
            return self.bus.sel, Const(1)

        if route.sub_bus.granularity < self.bus.granularity:
            ratio = self.bus.granularity // route.sub_bus.granularity
            translated = Cat(
                self.bus.sel[lane].replicate(ratio)
                for lane in range(upstream_count)
            )
            return translated, Const(1)

        ratio = route.sub_bus.granularity // self.bus.granularity
        groups = []
        group_valid = []
        for lane in range(downstream_count):
            group = self.bus.sel[lane * ratio:(lane + 1) * ratio]
            full_group = group == (1 << ratio) - 1
            empty_group = group == 0
            groups.append(full_group)
            group_valid.append(full_group | empty_group)

        translated = Cat(groups)
        if downstream_count == 1:
            valid = self.bus.sel == (1 << upstream_count) - 1
        else:
            valid = group_valid[0]
            for term in group_valid[1:]:
                valid = valid & term
        return translated, valid

    def elaborate(self, platform):
        m = Module()
        request = self.bus.cyc & self.bus.stb
        invalid_request = Const(0)

        read_data_fanin = Const(0, unsigned(self.bus.data_width))
        ack_fanin = Const(0)
        err_fanin = Const(0)
        rty_fanin = Const(0)
        stall_fanin = Const(0)

        for index, route in enumerate(self._routes):
            sub_bus = route.sub_bus
            translated_sel, select_valid = self._select_translation(route)

            hit = Signal(name=f"route_{index}_hit")
            select_accepted = Signal(name=f"route_{index}_select_accepted")
            m.d.comb += [
                hit.eq((self.bus.adr >= route.start) & (self.bus.adr < route.stop)),
                select_accepted.eq(select_valid),
            ]
            route_active = hit & select_accepted
            invalid_request = invalid_request | (request & hit & ~select_accepted)

            shim = _FeatureShim(
                sub_bus.addr_width, sub_bus.data_width, sub_bus.granularity,
                intr_features=self.bus.features, sub_features=sub_bus.features)
            m.submodules[f"select_shim_{index}"] = shim
            connect(m, shim.sub_bus, sub_bus)

            address_offset = self.bus.adr - route.start
            m.d.comb += [
                shim.intr_bus.adr.eq(address_offset[0:sub_bus.addr_width]),
                shim.intr_bus.dat_w.eq(self.bus.dat_w),
                shim.intr_bus.sel.eq(translated_sel),
                shim.intr_bus.we.eq(self.bus.we),
                shim.intr_bus.cyc.eq(self.bus.cyc & hit & select_accepted),
                shim.intr_bus.stb.eq(self.bus.stb & hit & select_accepted),
            ]
            if hasattr(self.bus, "lock"):
                m.d.comb += shim.intr_bus.lock.eq(self.bus.lock)
            if hasattr(self.bus, "cti"):
                m.d.comb += shim.intr_bus.cti.eq(self.bus.cti)
            if hasattr(self.bus, "bte"):
                m.d.comb += shim.intr_bus.bte.eq(self.bus.bte)

            read_data_fanin = Mux(route_active, shim.intr_bus.dat_r, read_data_fanin)
            ack_fanin = Mux(route_active, shim.intr_bus.ack, ack_fanin)
            err_fanin = Mux(route_active, shim.intr_bus.err, err_fanin)
            if hasattr(self.bus, "rty"):
                rty_fanin = Mux(route_active, shim.intr_bus.rty, rty_fanin)
            if hasattr(self.bus, "stall"):
                stall_fanin = Mux(route_active, shim.intr_bus.stall, stall_fanin)

        m.d.comb += [
            self.bus.dat_r.eq(read_data_fanin),
            self.bus.ack.eq(ack_fanin),
            self.bus.err.eq(err_fanin | invalid_request),
        ]
        if hasattr(self.bus, "rty"):
            m.d.comb += self.bus.rty.eq(rty_fanin)
        if hasattr(self.bus, "stall"):
            m.d.comb += self.bus.stall.eq(stall_fanin)

        return m
