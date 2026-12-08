from myhdl import Signal, always_comb, always_seq, block, modbv

from .barrel_shifter import barrel_left_shifter
from .lzc import leading_zero_counter


@block
def narrow_normalizer(
    clock,
    reset,
    in_data,
    in_valid,
    in_ready,
    out_data,
    out_shift,
    out_sticky,
    out_zero,
    out_valid,
    out_ready,
    out_width,
):
    """Streaming normalize-and-narrow pipeline with fixed latency.

    Each accepted word is left-justified with the leading-zero counter,
    truncated to ``out_width`` bits and tagged with a sticky flag that ORs
    the bits discarded by truncation.  ``out_zero`` is a dedicated state
    for an all-zero input.

    Ready/valid stream contract:
      * a word is accepted only when ``in_valid and in_ready``;
      * a result is consumed only when ``out_valid and out_ready``;
      * latency is fixed at two clock cycles without back-pressure and a
        new word can be accepted on every clock;
      * stalling the read side freezes both register banks, keeping data,
        shift amount and sticky information bound to the same transaction
        until it drains.

    State is confined to two fixed register banks.  The barrel shifter is
    a pure mux network, so synthesis cannot replicate output state once
    per shift amount.
    """
    width = len(in_data)
    shift_bits = max(1, width.bit_length())
    discarded_bits = width - out_width

    shift = Signal(modbv(0)[shift_bits:])
    nonzero = Signal(bool(0))
    normalized = Signal(modbv(0)[width:])

    lzc = leading_zero_counter(in_data, shift, nonzero)
    shifter = barrel_left_shifter(in_data, normalized, shift)

    sticky_chain = [Signal(bool(0)) for i in range(discarded_bits + 1)]

    s1_valid = Signal(bool(0))
    s1_data = Signal(modbv(0)[width:])
    s1_shift = Signal(modbv(0)[shift_bits:])
    s1_sticky = Signal(bool(0))
    s1_zero = Signal(bool(0))

    out_valid_reg = Signal(bool(0))
    out_data_reg = Signal(modbv(0)[out_width:])
    out_shift_reg = Signal(modbv(0)[shift_bits:])
    out_sticky_reg = Signal(bool(0))
    out_zero_reg = Signal(bool(0))

    @always_comb
    def comb():
        s1_advances = not out_valid_reg or out_ready
        in_ready.next = not s1_valid or s1_advances

        sticky_chain[0].next = False
        for sticky_index in range(discarded_bits):
            sticky_chain[sticky_index + 1].next = (
                sticky_chain[sticky_index] or normalized[sticky_index]
            )

        out_data.next = out_data_reg
        out_shift.next = out_shift_reg
        out_sticky.next = out_sticky_reg
        out_zero.next = out_zero_reg
        out_valid.next = out_valid_reg

    @always_seq(clock.posedge, reset=reset)
    def seq():
        push = in_valid and in_ready
        drain = out_valid_reg and out_ready
        s1_advances = not out_valid_reg or drain

        # Output register takes the stage-1 bundle whenever its slot is free
        # or is being consumed this same clock edge.
        if s1_valid and s1_advances:
            out_data_reg.next = s1_data[width:width - out_width]
            out_shift_reg.next = s1_shift
            out_sticky_reg.next = s1_sticky
            out_zero_reg.next = s1_zero
            out_valid_reg.next = True
        elif drain and not s1_valid:
            out_valid_reg.next = False

        # Stage 1 is the compute stage. A new combinational result is
        # registered either into an empty slot or while the current bundle
        # moves to the output register, sustaining one word per cycle.
        if push and (not s1_valid or s1_advances):
            s1_data.next = normalized
            s1_shift.next = shift
            s1_sticky.next = sticky_chain[discarded_bits]
            s1_zero.next = not nonzero
            s1_valid.next = True
        elif s1_valid and s1_advances:
            s1_valid.next = False

    return lzc, shifter, comb, seq
