from myhdl import Signal, always_comb, block, concat, modbv


@block
def _shift_level_normal(data_in, data_out, shift, stage, width, amount):
    """One barrel-shifter mux level for ``amount < width``."""

    @always_comb
    def logic():
        if shift[stage]:
            data_out.next = concat(
                data_in[width - amount:0], modbv(0)[amount:]
            )
        else:
            data_out.next = data_in

    return logic


@block
def _shift_level_full(data_in, data_out, shift, stage, width):
    """Final level of a power-of-two width shifter: a full shift zeroes."""

    @always_comb
    def logic():
        if shift[stage]:
            data_out.next = modbv(0)[width:]
        else:
            data_out.next = data_in

    return logic


@block
def barrel_left_shifter(data_in, data_out, shift):
    """Logarithmic left barrel shifter.

    The shift amount is one-hot decoded across mux levels at elaboration
    time, so the result is a pure multiplexer network with no storage and
    no shift-dependent register replication.
    """
    width = len(data_in)
    stage_count = max(1, width.bit_length())
    stages = [Signal(modbv(0)[width:]) for i in range(stage_count)]

    levels = []
    previous = data_in
    for stage in range(stage_count):
        amount = 1 << stage
        if amount >= width:
            level = _shift_level_full(
                previous, stages[stage], shift, stage, width
            )
        else:
            level = _shift_level_normal(
                previous, stages[stage], shift, stage, width, amount
            )
        levels.append(level)
        previous = stages[stage]

    @always_comb
    def output_logic():
        data_out.next = stages[stage_count - 1]

    return levels, output_logic
