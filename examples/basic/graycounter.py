from random import Random

from migen import *
from migen.genlib.cdc import GrayCounter


def tb(dut):
    width = len(dut.q)
    mask = (1 << width) - 1
    prng = Random(7345)

    def show(label):
        print("{}: gray={:0{}b} bin={:>2} next_gray={:0{}b} "
              "next_bin={:>2} accepted={} step={} reposition={}".format(
                  label,
                  (yield dut.q), width, (yield dut.q_binary),
                  (yield dut.q_next), width, (yield dut.q_next_binary),
                  (yield dut.accepted), (yield dut.step_accepted),
                  (yield dut.reposition_accepted)))

    # Random forward sequence, identical in shape to the original counter.
    print("-- forward --")
    for _ in range(2 * (1 << width)):
        yield from show("fwd")
        yield dut.ce.eq(prng.getrandbits(1))
        yield

    # Reverse direction while held: the observed position must stay fixed.
    print("-- reverse while held --")
    yield dut.ce.eq(0)
    yield dut.direction.eq(0)
    yield
    yield from show("held")

    # Backward sequence, including the modular seam (0 -> max).
    print("-- backward --")
    for _ in range(2 * (1 << width) + 1):
        yield dut.ce.eq(1)
        yield from show("rev")
        yield
    yield dut.ce.eq(0)

    # Relocation is a distinct external state from a normal one-bit step.
    print("-- relocate --")
    yield dut.ce.eq(0)
    yield
    target = ((yield dut.q_binary) + mask // 2) & mask
    yield dut.reposition_value.eq(target)
    yield dut.reposition.eq(1)
    yield
    yield from show("load-request")
    yield
    yield dut.reposition.eq(0)
    yield
    yield from show("loaded")
    yield
    yield from show("held")


if __name__ == "__main__":
    dut = GrayCounter(4)
    run_simulation(dut, tb(dut), vcd_name="graycounter.vcd")
