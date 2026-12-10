from amaranth import Module, Mux, Signal, unsigned
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

from .interfaces import MemoryBusSignature


class WideReadReplayBuffer(wiring.Component):
    """Replay a recent wide backend read for another narrow request.

    A backend word can contain several narrower cache words or even several
    narrower cache lines. When two requests address ranges inside the same
    physical word, the second request can be answered from the captured wide
    response instead of issuing another physical read.

    The buffer has one fixed entry and no per-consumer state. All state is
    clocked and every combinational output has a default driver, so the module
    is synthesizable without inferred latches.
    """

    def __init__(self, signature: MemoryBusSignature) -> None:
        self.mem_signature = signature
        super().__init__({"fe": In(signature), "be": Out(signature)})

    def elaborate(self, platform) -> Module:
        m = Module()
        fe = self.fe
        be = self.be

        entry_valid = Signal()
        entry_address = Signal(unsigned(self.mem_signature.address_width))
        entry_data = Signal(unsigned(self.mem_signature.data_width))

        response_valid = Signal()
        response_data = Signal(unsigned(self.mem_signature.data_width))

        outstanding_read = Signal()
        forwarded_address = Signal(unsigned(self.mem_signature.address_width))

        fe_read = fe.request_valid & ~fe.write_strobe.any()
        fe_write = fe.request_valid & fe.write_strobe.any()
        replay_hit = entry_valid & (entry_address == fe.address) & fe_read

        m.d.comb += [
            be.address.eq(fe.address),
            be.write_data.eq(fe.write_data),
            be.write_strobe.eq(fe.write_strobe),
            be.flush.eq(fe.flush),
            be.request_valid.eq(fe.request_valid & ~replay_hit),
            fe.port_ready.eq(Mux(replay_hit, 1, be.port_ready)),
            fe.flush_done.eq(be.flush_done),
        ]

        with m.If(outstanding_read):
            m.d.comb += [
                fe.read_data.eq(be.read_data),
                fe.read_data_valid.eq(be.read_data_valid),
            ]
        with m.Else():
            m.d.comb += [
                fe.read_data.eq(response_data),
                fe.read_data_valid.eq(response_valid),
            ]

        response_received = outstanding_read & be.read_data_valid
        request_accepted = fe.request_valid & fe.port_ready
        flush_accepted = fe.flush & fe.port_ready

        with m.If(flush_accepted):
            m.d.sync += [
                outstanding_read.eq(0),
                response_valid.eq(0),
                entry_valid.eq(0),
            ]
        with m.Elif(request_accepted):
            with m.If(replay_hit):
                m.d.sync += [
                    outstanding_read.eq(0),
                    response_valid.eq(1),
                    response_data.eq(entry_data),
                ]
            with m.Elif(fe_read):
                m.d.sync += [
                    outstanding_read.eq(1),
                    response_valid.eq(0),
                    forwarded_address.eq(fe.address),
                ]
            with m.Elif(fe_write):
                m.d.sync += [
                    outstanding_read.eq(0),
                    response_valid.eq(0),
                    entry_valid.eq(0),
                ]
        with m.Elif(response_received):
            m.d.sync += [
                outstanding_read.eq(0),
                response_valid.eq(1),
                response_data.eq(be.read_data),
                entry_valid.eq(1),
                entry_address.eq(forwarded_address),
                entry_data.eq(be.read_data),
            ]

        return m
