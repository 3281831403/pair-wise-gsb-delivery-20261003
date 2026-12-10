"""Thermometer-code decoder with single-bit error correction.

A bank of comparators reports a multi-step level as a row of bits:
normally all steps below the level are lit as one contiguous run of
ones starting at bit 0 (a thermometer code).  Two kinds of single-bit
noise are seen on the board:

* a bubble: one bit inside the run briefly drops (a missing one);
* an isolated high: one bit above the run briefly lights up.

Naive decoders misread both: counting the lit bits lowers the result
for a bubble, while taking the highest lit bit raises it far too much
for an isolated high.  This decoder instead finds the closest legal
thermometer code (Hamming distance over all clean prefixes) and
reports, next to the level, a diagnostic that tells how trustworthy
the reading is:

* EXACT     -- the input is a legal code (all zero, all ones, or one
               clean run); the level is certain;
* CORRECTED -- exactly one legal code is one bit away; the evidence
               is sufficient for a verifiable correction, and the
               result is flagged to keep it apart from a raw legal
               reading;
* UNCERTAIN -- several legal codes are equally close (e.g. an
               anomaly adjacent to the top of the run or stuck to an
               edge), or no legal code is closer than two bits; no
               trustworthy correction exists.

The diagnostic error mask (``diag_err``) marks the bit positions that
differ from the reported clean level, so inputs with the same number
of lit bits but a different position or shape still get different
diagnostics.  For legal inputs the level readback is identical to the
plain single-path decoder (:func:`thermo_to_level`).

The decoder is a two-stage pipeline with valid/ready handshakes on
both sides.  Legal samples are accepted and produced every cycle;
when nothing is blocked the latency is a fixed two cycles (at most
three).  A reading that is waiting at the output is held: new input
cannot push it out, because ``in_ready`` simply deasserts.
"""

from myhdl import (block, Signal, intbv, always_comb, always_seq,
                   instances)

# diagnostic kinds, reported on diag_kind
EXACT = 0
CORRECTED = 1
UNCERTAIN = 2

LATENCY = 2  # fixed pipeline delay in clock cycles


def thermo_to_level(thermo_value, nbits):
    """Plain single-path readback: the number of lit bits."""
    return bin(thermo_value).count('1')


def decode_reference(thermo_value, nbits):
    """Bit-true software model of the decoder core.

    Returns (level, kind, err_mask) for an nbits-wide thermometer word.
    """
    popc = thermo_to_level(thermo_value, nbits)
    prefix = 0
    dmin = nbits
    lmin = 0
    lmax = 0
    for lev in range(nbits + 1):
        dist = popc + lev - 2 * prefix
        if dist < dmin:
            dmin = dist
            lmin = lev
            lmax = lev
        elif dist == dmin:
            lmax = lev
        if lev < nbits:
            prefix += (thermo_value >> lev) & 1
    if dmin == 0:
        kind = EXACT
    elif dmin == 1 and lmin == lmax:
        kind = CORRECTED
    else:
        kind = UNCERTAIN
    err = thermo_value ^ ((1 << lmin) - 1)
    return lmin, kind, err


@block
def thermo_decoder(clk, reset, thermo, in_valid, in_ready,
                   out_valid, out_ready, level, diag_kind, diag_err,
                   nbits=8):
    """Pipelined thermometer-code decoder with correction diagnostics.

    clk       : clock input
    reset     : reset input (ResetSignal)
    thermo    : nbits-wide thermometer code input
    in_valid  : input sample is valid
    in_ready  : output, high when a new sample can be accepted
    out_valid : output, high when level/diag outputs hold a reading
    out_ready : input, high when the consumer takes the reading
    level     : decoded level, 0..nbits
    diag_kind : EXACT / CORRECTED / UNCERTAIN
    diag_err  : bit mask of positions differing from the clean level
    nbits     : number of comparator bits, 8..16
    """

    level_width = (nbits).bit_length()  # holds values 0..nbits

    dec_level = Signal(intbv(0)[level_width:])
    dec_kind = Signal(intbv(0)[2:])
    dec_err = Signal(intbv(0)[nbits:])

    s1_en = Signal(bool(0))
    s2_en = Signal(bool(0))
    s1_valid = Signal(bool(0))
    s2_valid = Signal(bool(0))
    s1_level = Signal(intbv(0)[level_width:])
    s1_kind = Signal(intbv(0)[2:])
    s1_err = Signal(intbv(0)[nbits:])

    @always_comb
    def decode():
        popc = intbv(0)[level_width:]
        prefix = intbv(0)[level_width:]
        dmin = intbv(nbits)[level_width:]
        lmin = intbv(0)[level_width:]
        lmax = intbv(0)[level_width:]
        dist = intbv(0)[level_width:]
        err = intbv(0)[nbits:]

        for i in range(nbits):
            if thermo[i]:
                popc[:] = popc + 1

        # distance to every clean prefix 0..nbits, tracking the
        # smallest and largest level that attain the minimum
        for lev in range(nbits + 1):
            dist[:] = popc + lev - 2 * prefix
            if dist < dmin:
                dmin[:] = dist
                lmin[:] = lev
                lmax[:] = lev
            elif dist == dmin:
                lmax[:] = lev
            if lev < nbits:
                if thermo[lev]:
                    prefix[:] = prefix + 1

        if dmin == 0:
            dec_kind.next = EXACT
        elif dmin == 1 and lmin == lmax:
            dec_kind.next = CORRECTED
        else:
            dec_kind.next = UNCERTAIN

        dec_level.next = lmin

        # positions that differ from the reported clean level
        for i in range(nbits):
            if i < lmin:
                err[i] = not thermo[i]
            else:
                err[i] = thermo[i]
        dec_err.next = err

    @always_comb
    def handshake():
        if (not s2_valid) or out_ready:
            s2_en.next = True
        else:
            s2_en.next = False
        if (not s1_valid) or (not s2_valid) or out_ready:
            s1_en.next = True
            in_ready.next = True
        else:
            s1_en.next = False
            in_ready.next = False
        out_valid.next = s2_valid

    @always_seq(clk.posedge, reset=reset)
    def pipe():
        if s1_en:
            s1_valid.next = in_valid
            s1_level.next = dec_level
            s1_kind.next = dec_kind
            s1_err.next = dec_err
        if s2_en:
            s2_valid.next = s1_valid
            level.next = s1_level
            diag_kind.next = s1_kind
            diag_err.next = s1_err

    return instances()
