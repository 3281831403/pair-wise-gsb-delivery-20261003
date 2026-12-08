"""Pure-Python reference behaviour for the normalize-and-narrow datapath.

The datapath left-justifies an input word by removing its leading zeros,
keeps the ``out_width`` most significant bits of the normalized word and
reports whether any *discarded* low-order bit was set (the sticky bit).

The sticky bit only ever observes bits that genuinely leave the output
window; the bit landing on the output's least significant edge is kept.
"""


def count_leading_zeros(value, width):
    """Return the number of leading zero bits of ``value``.

    An all-zero word returns ``width`` so that callers only interested in
    the shift amount can keep using the same counter unchanged.
    """
    value &= (1 << width) - 1
    if value == 0:
        return width
    return width - value.bit_length()


def normalize_narrow(value, width, out_width):
    """Software model of the streamed narrow normalizer.

    Returns a tuple ``(is_zero, shift, data, sticky)`` matching the
    hardware outputs.  ``sticky`` is the OR of every bit shifted past the
    output window; bits retained inside the window never set it.
    """
    if not 1 <= out_width <= width:
        raise ValueError("out_width must be between 1 and width")
    mask = (1 << width) - 1
    value &= mask
    if value == 0:
        return True, width, 0, False

    shift = count_leading_zeros(value, width)
    normalized = (value << shift) & mask
    data = normalized >> (width - out_width)
    discarded = normalized & ((1 << (width - out_width)) - 1)
    return False, shift, data, bool(discarded)
