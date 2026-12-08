from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out
from amaranth.cli import main


class UARTReceiver(wiring.Component):
    i: In(1)
    data: Out(8)
    rdy: Out(1)
    ack: In(1)
    err: Out(1)

    def __init__(self, divisor):
        assert divisor >= 4
        super().__init__()
        self.divisor = divisor

    def elaborate(self, platform):
        m = Module()

        i_sync = Signal(init=1)
        i_prev = Signal(init=1)
        m.d.sync += [
            i_sync.eq(self.i),
            i_prev.eq(i_sync),
        ]
        i_fall = i_prev & ~i_sync

        phase = Signal(range(self.divisor))
        bit = Signal(range(8))
        shreg = Signal(8)
        data_q = Signal(8)
        err_pulse = Signal()
        timed_start = Signal()
        auto_start = Signal()

        half_period = self.divisor // 2
        start_qualify_phase = self.divisor - 2

        m.d.comb += self.data.eq(data_q)

        m.d.sync += err_pulse.eq(0)

        with m.FSM() as fsm:
            with m.State("START"):
                with m.If(i_fall):
                    m.d.sync += [
                        phase.eq(start_qualify_phase),
                        timed_start.eq(0),
                        auto_start.eq(0),
                    ]
                    m.next = "CHECK"
                with m.Elif(auto_start & ~i_sync):
                    m.d.sync += [
                        phase.eq(start_qualify_phase),
                        timed_start.eq(1),
                        auto_start.eq(0),
                    ]
                    m.next = "CHECK"

            with m.State("CHECK"):
                with m.If(i_sync):
                    with m.If(~timed_start):
                        m.d.sync += err_pulse.eq(1)
                    m.d.sync += timed_start.eq(0)
                    m.next = "START"
                with m.Elif(phase != 0):
                    m.d.sync += phase.eq(phase - 1)
                with m.Else():
                    with m.If(timed_start):
                        m.d.sync += [
                            phase.eq(self.divisor - 1),
                            timed_start.eq(0),
                        ]
                    with m.Else():
                        m.d.sync += phase.eq(half_period - 1)
                    m.d.sync += bit.eq(0)
                    m.next = "DATA"

            with m.State("DATA"):
                with m.If(phase != 0):
                    m.d.sync += phase.eq(phase - 1)
                with m.Else():
                    m.d.sync += [
                        shreg.eq(Cat(shreg[1:], i_sync)),
                        phase.eq(self.divisor - 1),
                    ]
                    with m.If(bit == 7):
                        m.next = "STOP"
                    with m.Else():
                        m.d.sync += bit.eq(bit + 1)

            with m.State("STOP"):
                with m.If(phase != 0):
                    m.d.sync += phase.eq(phase - 1)
                with m.Else():
                    with m.If(i_sync):
                        m.d.sync += [
                            data_q.eq(shreg),
                            self.rdy.eq(1),
                            auto_start.eq(0),
                        ]
                        m.next = "DONE"
                    with m.Else():
                        m.d.sync += auto_start.eq(1)
                        m.next = "ERROR"

            with m.State("DONE"):
                with m.If(self.ack):
                    m.d.sync += self.rdy.eq(0)
                    m.next = "START"

            with m.State("ERROR"):
                m.next = "START"

        m.d.comb += self.err.eq(fsm.ongoing("ERROR") | err_pulse)

        return m


if __name__ == "__main__":
    rx = UARTReceiver(20)
    main(rx)
