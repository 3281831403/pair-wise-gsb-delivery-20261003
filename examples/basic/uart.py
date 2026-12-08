from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out


class UART(wiring.Component):
    """
    Parameters
    ----------
    divisor : int
        Set to ``round(clk-rate / baud-rate)``.
        E.g. ``12e6 / 115200`` = ``104``.

    ``rx_start_err`` pulses for one clock when a falling edge does not survive
    start-bit qualification.  Such a pulse does not produce ``rx_rdy``; a
    completed frame with a bad stop bit does, and carries ``rx_err``.
    """
    def __init__(self, divisor, data_bits=8):
        assert divisor >= 4

        self.data_bits = data_bits
        self.divisor   = divisor

        super().__init__({
            "tx_o": Out(1),
            "rx_i": In(1),

            "tx_data": In(data_bits),
            "tx_rdy": In(1),
            "tx_ack": Out(1),

            "rx_data": Out(data_bits),
            "rx_err": Out(1),
            "rx_ovf": Out(1),
            "rx_rdy": Out(1),
            "rx_ack": In(1),
            "rx_start_err": Out(1),
        })

    def elaborate(self, platform):
        m = Module()

        tx_phase = Signal(range(self.divisor))
        tx_shreg = Signal(1 + self.data_bits + 1, init=-1)
        tx_count = Signal(range(len(tx_shreg) + 1))

        m.d.comb += self.tx_o.eq(tx_shreg[0])
        with m.If(tx_count == 0):
            m.d.comb += self.tx_ack.eq(1)
            with m.If(self.tx_rdy):
                m.d.sync += [
                    tx_shreg.eq(Cat(C(0, 1), self.tx_data, C(1, 1))),
                    tx_count.eq(len(tx_shreg)),
                    tx_phase.eq(self.divisor - 1),
                ]
        with m.Else():
            with m.If(tx_phase != 0):
                m.d.sync += tx_phase.eq(tx_phase - 1)
            with m.Else():
                m.d.sync += [
                    tx_shreg.eq(Cat(tx_shreg[1:], C(1, 1))),
                    tx_count.eq(tx_count - 1),
                    tx_phase.eq(self.divisor - 1),
                ]

        # Synchronize the serial input and keep one previous sample so that a
        # frame can only begin on a falling edge, not on a level that is still
        # low from a preceding (possibly invalid) frame.
        rx_sync = Signal(init=1)
        rx_prev = Signal(init=1)
        m.d.sync += [
            rx_sync.eq(self.rx_i),
            rx_prev.eq(rx_sync),
        ]
        rx_fall = rx_prev & ~rx_sync

        # The working shift register stores only the data bits of the frame in
        # progress.  Completed results are held separately until acknowledged.
        rx_phase = Signal(range(self.divisor))
        rx_bit = Signal(range(self.data_bits))
        rx_shreg = Signal(self.data_bits)
        rx_data_q = Signal(self.data_bits)
        rx_err_q = Signal()
        rx_start_err_q = Signal()
        rx_timed_start = Signal()
        rx_auto_start = Signal()

        half_period = self.divisor // 2
        # The falling edge is detected one clock after the input transition.
        # The line must stay low for the rest of the start bit.  This rejects
        # short pulses using a small counter, not a history of input samples.
        start_qualify_phase = self.divisor - 2

        m.d.comb += [
            self.rx_data.eq(rx_data_q),
            # A rejected start is an error event too, but it must not disturb a
            # frame result that is still waiting to be acknowledged.
            self.rx_err.eq(rx_err_q | (rx_start_err_q & ~self.rx_rdy)),
            self.rx_start_err.eq(rx_start_err_q),
        ]

        m.d.sync += rx_start_err_q.eq(0)

        with m.FSM() as fsm:
            with m.State("IDLE"):
                with m.If(rx_fall):
                    m.d.sync += [
                        rx_phase.eq(start_qualify_phase),
                        rx_timed_start.eq(0),
                        rx_auto_start.eq(0),
                    ]
                    m.next = "CHECK_START"
                with m.Elif(rx_auto_start & ~rx_sync):
                    m.d.sync += [
                        rx_phase.eq(start_qualify_phase),
                        rx_timed_start.eq(1),
                        rx_auto_start.eq(0),
                    ]
                    m.next = "CHECK_START"

            with m.State("CHECK_START"):
                # A line that returns high before the end of the start bit is
                # a false start.  Abort before it can consume a following valid
                # frame.  A timed start from a back-to-back frame is silent
                # because it is not a new edge qualification.
                with m.If(rx_sync):
                    with m.If(~rx_timed_start):
                        m.d.sync += rx_start_err_q.eq(1)
                    m.d.sync += rx_timed_start.eq(0)
                    m.next = "IDLE"
                with m.Elif(rx_phase != 0):
                    m.d.sync += rx_phase.eq(rx_phase - 1)
                with m.Else():
                    with m.If(rx_timed_start):
                        # A timed start is checked at the expected center of
                        # the start bit, so the first data bit is one full bit
                        # later.
                        m.d.sync += [
                            rx_phase.eq(self.divisor - 1),
                            rx_timed_start.eq(0),
                        ]
                    with m.Else():
                        # A normal start is qualified over the full start bit.
                        # Wait half a bit for the first data bit center.
                        m.d.sync += rx_phase.eq(half_period - 1)
                    m.d.sync += rx_bit.eq(0)
                    m.next = "DATA"

            with m.State("DATA"):
                with m.If(rx_phase != 0):
                    m.d.sync += rx_phase.eq(rx_phase - 1)
                with m.Else():
                    m.d.sync += [
                        rx_shreg.eq(Cat(rx_shreg[1:], rx_sync)),
                        rx_phase.eq(self.divisor - 1),
                    ]
                    with m.If(rx_bit == self.data_bits - 1):
                        m.next = "STOP"
                    with m.Else():
                        m.d.sync += rx_bit.eq(rx_bit + 1)

            with m.State("STOP"):
                with m.If(rx_phase != 0):
                    m.d.sync += rx_phase.eq(rx_phase - 1)
                with m.Else():
                    m.next = "IDLE"
                    m.d.sync += [
                        rx_timed_start.eq(0),
                        # If the stop bit is low, the next frame may follow
                        # directly.  Keep timing so the first valid frame after
                        # the error is not lost.
                        rx_auto_start.eq(~rx_sync),
                    ]
                    with m.If(self.rx_rdy & ~self.rx_ack):
                        # Keep the result the reader has not accepted yet.
                        m.d.sync += self.rx_ovf.eq(1)
                    with m.Else():
                        m.d.sync += [
                            rx_data_q.eq(rx_shreg),
                            rx_err_q.eq(~rx_sync),
                            self.rx_rdy.eq(1),
                            self.rx_ovf.eq(0),
                        ]

        with m.If(self.rx_ack):
            # An accepted result frees the holding register.  A frame that
            # completes in this same cycle can replace it without a bubble.
            with m.If(~(fsm.ongoing("STOP") & (rx_phase == 0))):
                m.d.sync += [
                    self.rx_rdy.eq(0),
                    rx_err_q.eq(0),
                ]
            m.d.sync += self.rx_ovf.eq(0)

        return m


if __name__ == "__main__":
    uart = UART(divisor=5)

    import argparse

    parser = argparse.ArgumentParser()
    p_action = parser.add_subparsers(dest="action")
    p_action.add_parser("simulate")
    p_action.add_parser("generate")

    args = parser.parse_args()
    if args.action == "simulate":
        from amaranth.sim import Simulator, Passive, Period

        sim = Simulator(uart)
        sim.add_clock(Period(MHz=1))

        async def testbench_loopback(ctx):
            async for (val,) in ctx.changed(uart.tx_o):
                ctx.set(uart.rx_i, val)

        sim.add_testbench(testbench_loopback, background=True)

        async def testbench_transmit(ctx):
            assert ctx.get(uart.tx_ack)
            assert not ctx.get(uart.rx_rdy)

            ctx.set(uart.tx_data, 0x5A)
            ctx.set(uart.tx_rdy, 1)
            await ctx.tick()
            ctx.set(uart.tx_rdy, 0)
            await ctx.tick()
            assert not ctx.get(uart.tx_ack)

            await ctx.tick().repeat(uart.divisor * 12)

            assert ctx.get(uart.tx_ack)
            assert ctx.get(uart.rx_rdy)
            assert not ctx.get(uart.rx_err)
            assert ctx.get(uart.rx_data) == 0x5A

            ctx.set(uart.rx_ack, 1)
            await ctx.tick()
            ctx.set(uart.rx_ack, 0)
            await ctx.tick()
            assert not ctx.get(uart.rx_rdy)

        sim.add_testbench(testbench_transmit)

        with sim.write_vcd("uart.vcd", "uart.gtkw"):
            sim.run()

    if args.action == "generate":
        from amaranth.back import verilog

        print(verilog.convert(uart))
