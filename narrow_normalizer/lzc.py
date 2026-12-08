from myhdl import always_comb, block, intbv


@block
def leading_zero_counter(data, count, valid):
    """Combinational leading-zero counter.

    data  -- input word, width ``W``
    count -- number of leading zeros, range ``0..W`` (all-zero returns ``W``)
    valid -- high whenever ``data`` contains at least one set bit

    The scan starts at the most significant bit and walks downward once,
    recording the position of the first set bit in a local variable.  The
    block is purely combinational and keeps no per-shift-amount state, so
    callers that only need the shift amount can use it unchanged.
    """
    width = len(data)
    count_bits = max(1, width.bit_length())

    @always_comb
    def logic():
        found = False
        position = intbv(0)[count_bits:]
        for index in range(width):
            bit_index = width - 1 - index
            if (not found) and data[bit_index]:
                found = True
                position = intbv(index)[count_bits:]

        valid.next = found
        if found:
            count.next = position
        else:
            count.next = width

    return logic
