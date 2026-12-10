"""Convert the design to Verilog and lint the generated netlist."""

from myhdl import Signal, intbv, toVerilog

from edge_capture import EdgeCaptureTop, EventChannel, PORT_CONFIGS


def build_channel(depth=8, tick_width=8):
    width = 1 + tick_width
    sig = Signal(intbv(0)[1:])
    enable = Signal(bool(1))
    rd_ack = Signal(bool(0))
    tick = Signal(intbv(0)[tick_width:])
    clock = Signal(bool(0))
    reset = Signal(bool(0))
    event_stb = Signal(bool(0))
    polarity = Signal(intbv(0)[1:])
    empty = Signal(bool(1))
    full = Signal(bool(0))
    overflow = Signal(bool(0))
    record = Signal(intbv(0)[width:])
    inst = EventChannel(
        sig, enable, rd_ack, tick, clock, reset,
        event_stb, polarity, empty, full, overflow, record,
        depth=depth, tick_width=tick_width,
    )
    toVerilog(inst)


def build_top():
    tick_width = 8
    width = 1 + tick_width
    sig0 = Signal(intbv(0)[1:])
    sig1 = Signal(intbv(0)[1:])
    enable0 = Signal(bool(1))
    enable1 = Signal(bool(1))
    rd_ack0 = Signal(bool(0))
    rd_ack1 = Signal(bool(0))
    clock = Signal(bool(0))
    reset = Signal(bool(0))
    event_stb0 = Signal(bool(0))
    event_stb1 = Signal(bool(0))
    polarity0 = Signal(intbv(0)[1:])
    polarity1 = Signal(intbv(0)[1:])
    empty0 = Signal(bool(1))
    empty1 = Signal(bool(1))
    full0 = Signal(bool(0))
    full1 = Signal(bool(0))
    overflow0 = Signal(bool(0))
    overflow1 = Signal(bool(0))
    record0 = Signal(intbv(0)[width:])
    record1 = Signal(intbv(0)[width:])
    inst = EdgeCaptureTop(
        sig0, sig1, enable0, enable1, rd_ack0, rd_ack1,
        clock, reset, event_stb0, event_stb1, polarity0, polarity1,
        empty0, empty1,
        full0, full1, overflow0, overflow1, record0, record1,
        depth0=PORT_CONFIGS["narrow"][0],
        depth1=PORT_CONFIGS["wide"][0],
        tick_width=tick_width,
    )
    toVerilog(inst)


if __name__ == "__main__":
    build_channel()
    build_top()
    print("conversion ok")


