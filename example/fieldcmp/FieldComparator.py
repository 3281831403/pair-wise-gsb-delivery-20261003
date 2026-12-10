from myhdl import block, Signal, intbv, always, always_comb


@block
def FieldComparator(
    clock,
    reset,
    # input stream (producer side)
    sample_in,
    reference_in,
    field_width,
    valid_in,
    ready_out,
    # output stream (consumer side)
    sample_out,
    field_out,
    reference_out,
    equal,
    less,
    greater,
    diff,
    valid_out,
    ready_in,
    # public status
    empty,
    has_zero,
    overflow,
    reference_width=8,
):
    """Signed, width-aware field comparator with a one-entry skid buffer.

    The module repeatedly compares a narrow, locally defined signed bit field
    against a wider signed reference.  The narrow field is sign extended to the
    reference width before any comparison, so a genuinely negative sample is
    never mistaken for a large positive value.

    Input stream
    ------------
    sample_in    : raw word that contains the narrow field in its low bits
    reference_in : wider signed reference the narrow field is compared against
    field_width  : width, in bits, of the narrow field (1..reference_width)
    valid_in     : the producer presents a new item this clock edge
    ready_out    : the module can accept an item this clock edge

    Output stream
    -------------
    sample_out    : raw word of the item currently presented to the consumer
    field_out     : sign-extended narrow field, at the reference width
    reference_out : the wider signed reference the field is compared against
    equal/less/greater : comparison of the sign-extended field vs reference
    diff          : field - reference, saturated to the output width
    valid_out     : an item is available on the output stream
    ready_in      : the consumer accepts the presented item this clock edge

    Status
    ------
    empty    : no item is currently retained (no value available yet)
    has_zero : the presented item compared equal to a zero reference
    overflow : the presented item requested a field width outside the range

    The internal storage is a single output register plus one skid register,
    so the amount of state is fixed regardless of how long the consumer stalls.
    All storage is clocked and every combinational block has default assigns,
    which keeps the design free of inferred latches.
    """

    W = reference_width
    s_min = -(2 ** (W - 1))
    s_max = 2 ** (W - 1) - 1
    d_min = -(2 ** W)
    d_max = 2 ** W - 1

    # ------------------------------------------------------------------
    # combinational decode of the offered input: width check + sign extend
    # ------------------------------------------------------------------
    cap_width_ok = Signal(bool(0))
    cap_field = Signal(intbv(0, min=s_min, max=s_max + 1))
    cap_zero = Signal(bool(0))

    @always_comb
    def capture_decode():
        cap_width_ok.next = (field_width >= 1) and (field_width <= W)
        cap_field.next = 0
        if cap_width_ok:
            f = int(field_width)
            # explicit two's-complement sign extension, valid for any width
            # (avoids relying on intbv.signed(), which mishandles 1-bit fields)
            extended = intbv(0)[W:]
            if f >= 1:
                extended[f:] = sample_in[f:]
                sign_bit = sample_in[f - 1]
                for bit_pos in range(f, W):
                    extended[bit_pos] = sign_bit
                magnitude_mask = (1 << (f - 1)) - 1
                positive_value = extended & magnitude_mask
                if sign_bit:
                    cap_field.next = positive_value - (1 << (f - 1))
                else:
                    cap_field.next = positive_value
        cap_zero.next = (cap_field == 0) and (reference_in == 0)

    # ------------------------------------------------------------------
    # primary output register (the item currently presented to the consumer)
    # ------------------------------------------------------------------
    out_valid = Signal(bool(0))
    out_sample = Signal(intbv(0)[len(sample_in):])
    out_field = Signal(intbv(0, min=s_min, max=s_max + 1))
    out_ref = Signal(intbv(0, min=s_min, max=s_max + 1))
    out_zero = Signal(bool(0))
    out_over = Signal(bool(0))

    # one-entry skid register, used only while the consumer stalls
    skid_full = Signal(bool(0))
    skid_sample = Signal(intbv(0)[len(sample_in):])
    skid_field = Signal(intbv(0, min=s_min, max=s_max + 1))
    skid_ref = Signal(intbv(0, min=s_min, max=s_max + 1))
    skid_zero = Signal(bool(0))
    skid_over = Signal(bool(0))

    fire = Signal(bool(0))       # output handshake this edge
    accept = Signal(bool(0))     # input handshake this edge

    @always_comb
    def handshake():
        fire.next = out_valid and ready_in
        accept.next = valid_in and ready_out

    # accept whenever the output slot is empty, the item is being consumed,
    # or the spare skid slot can absorb the incoming item
    @always_comb
    def ready_logic():
        ready_out.next = (not out_valid) or fire or (not skid_full)

    @always(clock.posedge)
    def storage():
        if reset:
            out_valid.next = False
            skid_full.next = False
            out_zero.next = False
            out_over.next = False
        else:
            if not out_valid:
                # empty output slot: any accepted item fills it directly
                if accept:
                    out_sample.next = sample_in
                    out_field.next = cap_field
                    out_ref.next = reference_in
                    out_zero.next = cap_zero
                    out_over.next = not cap_width_ok
                    out_valid.next = True
            elif fire:
                if skid_full:
                    # move the buffered skid item into the output slot
                    out_sample.next = skid_sample
                    out_field.next = skid_field
                    out_ref.next = skid_ref
                    out_zero.next = skid_zero
                    out_over.next = skid_over
                    skid_full.next = False
                    out_valid.next = True
                elif accept:
                    # no buffered item: take the incoming item directly
                    out_sample.next = sample_in
                    out_field.next = cap_field
                    out_ref.next = reference_in
                    out_zero.next = cap_zero
                    out_over.next = not cap_width_ok
                    out_valid.next = True
                else:
                    out_valid.next = False
                    out_zero.next = False
                    out_over.next = False
            elif accept:
                # output held and not consumed: park the incoming item
                skid_full.next = True
                skid_sample.next = sample_in
                skid_field.next = cap_field
                skid_ref.next = reference_in
                skid_zero.next = cap_zero
                skid_over.next = not cap_width_ok

    # ------------------------------------------------------------------
    # comparison of the presented item (pure combination of output regs)
    # ------------------------------------------------------------------
    full_diff = Signal(intbv(0, min=d_min, max=d_max + 1))
    sat_diff = Signal(intbv(0, min=s_min, max=s_max + 1))

    @always_comb
    def compare_logic():
        full_diff.next = out_field - out_ref
        if full_diff > s_max:
            sat_diff.next = s_max
        elif full_diff < s_min:
            sat_diff.next = s_min
        else:
            sat_diff.next = full_diff

    eq = Signal(bool(0))
    lt = Signal(bool(0))
    gt = Signal(bool(0))

    @always_comb
    def flag_logic():
        eq.next = out_field == out_ref
        lt.next = out_field < out_ref
        gt.next = out_field > out_ref

    @always_comb
    def output_logic():
        sample_out.next = out_sample
        field_out.next = out_field
        reference_out.next = out_ref
        diff.next = sat_diff
        equal.next = eq
        less.next = lt
        greater.next = gt
        valid_out.next = out_valid
        empty.next = not out_valid
        has_zero.next = out_zero and out_valid
        overflow.next = out_over and out_valid

    return (
        capture_decode,
        handshake,
        ready_logic,
        storage,
        compare_logic,
        flag_logic,
        output_logic,
    )
