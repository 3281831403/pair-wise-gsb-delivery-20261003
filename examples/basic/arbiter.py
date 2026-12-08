from amaranth import *
from amaranth.lib import stream, wiring
from amaranth.lib.wiring import In, Out
from amaranth.cli import main


class OneHotMux(wiring.Component):
    """Direct one-hot parallel selector.

    The output follows ``select`` combinationally, exactly like the parallel
    mux in :mod:`examples.basic.pmux`. It is kept as a standalone component so
    callers that already have a one-hot select of their own can drive the data
    path directly, with no arbitration state added.
    """

    def __init__(self, width):
        super().__init__({
            "select": In(2),
            "a": In(width),
            "b": In(width),
            "o": Out(width),
        })

    def elaborate(self, platform):
        m = Module()
        with m.If(self.select[0]):
            m.d.comb += self.o.eq(self.a)
        with m.Elif(self.select[1]):
            m.d.comb += self.o.eq(self.b)
        with m.Else():
            m.d.comb += self.o.eq(0)
        return m


class HeldArbiter(wiring.Component):
    """Two-source stream arbiter with a held, width-independent grant.

    Two :class:`amaranth.lib.stream` inputs are merged onto one output. The
    component keeps a single one-bit grant register that identifies the source
    currently visible downstream:

    * Once a source becomes visible (``o.valid`` asserted) its grant is held
      until the transfer is actually accepted (``o.valid & o.ready``), even if
      the other source raises its request in the meantime. The data path is a
      pure combinational mux driven by this grant, so the visible source and
      payload stay paired across a downstream stall; no payload is stored.
    * A request that disappears before it is accepted never produces a beat:
      while no transfer happens the grant simply re-arbitrates, and
      ``o.valid`` follows the granted source's valid.
    * On every accepted transfer the grant rotates using round-robin
      priority (the other source wins when both request), giving a
      deterministic turn order with source 0 as the reset priority.

    The control state is one flip-flop regardless of ``width``; only the
    combinational data mux scales with the payload width. The direct select
    style remains available through :class:`OneHotMux`.
    """

    def __init__(self, width):
        self._width = width
        super().__init__({
            "i0": In(stream.Signature(width)),
            "i1": In(stream.Signature(width)),
            "o": Out(stream.Signature(width)),
            "grant": Out(1),
        })

    def elaborate(self, platform):
        m = Module()

        m.submodules.data_mux = data_mux = OneHotMux(self._width)
        m.d.comb += [
            data_mux.select[0].eq(~self.grant),
            data_mux.select[1].eq(self.grant),
            data_mux.a.eq(self.i0.payload),
            data_mux.b.eq(self.i1.payload),
            self.o.payload.eq(data_mux.o),
        ]

        accepted = Signal()
        m.d.comb += accepted.eq(self.o.valid & self.o.ready)

        with m.If(accepted):
            # Round-robin: rotate away from the source just serviced.
            m.d.sync += self.grant.eq(~self.grant)
        with m.Elif(~self.o.valid):
            # Nothing visible yet: arbitrate fresh, source 0 has priority.
            with m.If(self.i0.valid):
                m.d.sync += self.grant.eq(0)
            with m.Elif(self.i1.valid):
                m.d.sync += self.grant.eq(1)

        m.d.comb += [
            self.o.valid.eq(Mux(self.grant, self.i1.valid, self.i0.valid)),
            self.i0.ready.eq(self.o.ready & ~self.grant),
            self.i1.ready.eq(self.o.ready & self.grant),
        ]

        return m


if __name__ == "__main__":
    main(HeldArbiter(width=16))
