from myhdl import block, Signal, intbv

from FieldComparator import FieldComparator


W = 8
SW = 12


@block
def top():
    clock = Signal(bool(0))
    reset = Signal(bool(1))
    sample_in = Signal(intbv(0)[SW:])
    reference_in = Signal(intbv(0, min=-(2 ** (W - 1)), max=2 ** (W - 1)))
    field_width = Signal(intbv(0, min=0, max=W + 1))
    valid_in = Signal(bool(0))
    ready_out = Signal(bool(0))
    sample_out = Signal(intbv(0)[SW:])
    field_out = Signal(intbv(0, min=-(2 ** (W - 1)), max=2 ** (W - 1)))
    reference_out = Signal(intbv(0, min=-(2 ** (W - 1)), max=2 ** (W - 1)))
    equal = Signal(bool(0))
    less = Signal(bool(0))
    greater = Signal(bool(0))
    diff = Signal(intbv(0, min=-(2 ** (W - 1)), max=2 ** (W - 1)))
    valid_out = Signal(bool(0))
    ready_in = Signal(bool(0))
    empty = Signal(bool(0))
    has_zero = Signal(bool(0))
    overflow = Signal(bool(0))

    dut = FieldComparator(
        clock,
        reset,
        sample_in,
        reference_in,
        field_width,
        valid_in,
        ready_out,
        sample_out,
        field_out,
        reference_out,
        equal,
        less,
        greater,
        diff,
        valid_out,
        ready_in,
        empty,
        has_zero,
        overflow,
        reference_width=W,
    )
    return dut


if __name__ == "__main__":
    top().convert(hdl="Verilog", path="example/fieldcmp")
    print(open("example/fieldcmp/top.v").read())
