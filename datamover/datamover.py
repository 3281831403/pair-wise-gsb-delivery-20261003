"""Fixed width data mover with header validation and frame bookkeeping.

The block sits between two fixed-width streaming interfaces.  Every beat is
handshaked with the classic ``valid``/``ready`` convention: a transfer only
happens on a clock edge where both sides agree, so nothing is committed just
because the same value sat on the wires for an extra cycle.

The mover keeps at most ``depth`` beats in flight (two by default) and keeps
independent, registered state for header reliability, payload completeness
and the confirmed error source (bad header versus payload gap).

The regular data path is first-word-fall-through.  With a continuously ready
consumer the block sustains one accepted and one delivered beat per clock and
the first committed word becomes observable on the next clock.  Back pressure
is the only reason the input side stalls.
"""

from myhdl import Signal, intbv, always_seq, always_comb, block


STATUS_INCOMPLETE = 0
STATUS_GOOD = 1
STATUS_HEADER_BAD = 2
STATUS_PAYLOAD_GAP = 3


def err_code(header_bad, payload_gap):
    """Two bit error code: bit 1 header, bit 0 payload."""
    code = 0
    if header_bad:
        code = code | 2
    if payload_gap:
        code = code | 1
    return code


@block
def frame_checker(accept, i_sop, i_eop, i_header_good, i_gap,
                  hdr_bad, gap_seen, frame_active, frame_status,
                  clk, reset):
    """Classify the frame currently being accepted on the input port."""

    header_bad_flag = Signal(bool(0))
    payload_gap_flag = Signal(bool(0))
    active = Signal(bool(0))
    status_reg = Signal(intbv(STATUS_INCOMPLETE)[2:])

    @always_seq(clk.posedge, reset=reset)
    def logic():
        active.next = active
        header_bad_flag.next = header_bad_flag
        payload_gap_flag.next = payload_gap_flag
        status_reg.next = status_reg

        header_is_bad = not bool(i_header_good)

        if accept:
            if not active:
                active.next = not bool(i_eop)
                header_bad_flag.next = header_is_bad
                payload_gap_flag.next = False
                if i_eop:
                    if header_is_bad:
                        status_reg.next = STATUS_HEADER_BAD
                    else:
                        status_reg.next = STATUS_GOOD
                else:
                    if header_is_bad:
                        status_reg.next = STATUS_HEADER_BAD
                    else:
                        status_reg.next = STATUS_INCOMPLETE
            elif i_sop:
                active.next = not bool(i_eop)
                header_bad_flag.next = header_is_bad
                payload_gap_flag.next = True
                if i_eop:
                    if header_is_bad:
                        status_reg.next = STATUS_HEADER_BAD
                    else:
                        status_reg.next = STATUS_PAYLOAD_GAP
                else:
                    if header_is_bad:
                        status_reg.next = STATUS_HEADER_BAD
                    else:
                        status_reg.next = STATUS_INCOMPLETE
            elif i_eop:
                active.next = False
                if header_bad_flag:
                    status_reg.next = STATUS_HEADER_BAD
                elif payload_gap_flag:
                    status_reg.next = STATUS_PAYLOAD_GAP
                else:
                    status_reg.next = STATUS_GOOD

        if bool(i_gap) and bool(active):
            payload_gap_flag.next = True

    @always_comb
    def outputs():
        frame_active.next = active
        hdr_bad.next = header_bad_flag
        gap_seen.next = payload_gap_flag
        frame_status.next = status_reg

    return logic, outputs


@block
def stream_fifo(i_valid, i_ready, i_data, i_sop, i_eop, i_hdr_ok, i_err,
                o_valid, o_ready, o_data, o_sop, o_eop, o_hdr_ok, o_err,
                level, taken_strobe, taken_data, taken_sop, taken_eop,
                taken_hdr, taken_err, clk, reset, depth=2, width=8):
    """First-word-fall-through elastic FIFO bounded at ``depth`` beats.

    Classic ring buffer: the head slot is driven combinationally onto the
    output so the first word falls through with one clock latency.  A single
    occupancy counter governs push, pop and the ready flag; all storage is
    clocked and every combinational output is fully assigned (no latches).
    """

    data_mem = [Signal(intbv(0)[width:]) for _ in range(depth)]
    sop_mem = [Signal(bool(0)) for _ in range(depth)]
    eop_mem = [Signal(bool(0)) for _ in range(depth)]
    hdr_mem = [Signal(bool(0)) for _ in range(depth)]
    err_mem = [Signal(intbv(0)[2:]) for _ in range(depth)]

    head = Signal(intbv(0, min=0, max=depth))
    tail = Signal(intbv(0, min=0, max=depth))
    count = Signal(intbv(0, min=0, max=depth + 1))

    view_data = Signal(intbv(0)[width:])
    view_sop = Signal(bool(0))
    view_eop = Signal(bool(0))
    view_hdr = Signal(bool(0))
    view_err = Signal(intbv(0)[2:])
    view_valid = Signal(bool(0))
    take_pulse = Signal(bool(0))

    @always_comb
    def handshake():
        # A read in the current clock frees a slot, so a simultaneous write
        # is accepted even when the FIFO looks full right now.
        reading = bool(o_ready) and (count > 0)
        i_ready.next = (count < depth) or reading
        o_valid.next = view_valid
        level.next = count
        o_data.next = view_data
        o_sop.next = view_sop
        o_eop.next = view_eop
        o_hdr_ok.next = view_hdr
        o_err.next = view_err
        taken_strobe.next = take_pulse
        taken_data.next = view_data
        taken_sop.next = view_sop
        taken_eop.next = view_eop
        taken_hdr.next = view_hdr
        taken_err.next = view_err

    @always_seq(clk.posedge, reset=reset)
    def storage():
        reading = bool(o_ready) and (count > 0)
        writing = bool(i_valid) and ((count < depth) or reading)
        take_pulse.next = reading

        if writing:
            data_mem[tail.val].next = i_data
            sop_mem[tail.val].next = i_sop
            eop_mem[tail.val].next = i_eop
            hdr_mem[tail.val].next = i_hdr_ok
            err_mem[tail.val].next = i_err
            if tail == depth - 1:
                tail.next = 0
            else:
                tail.next = tail + 1

        if reading:
            if head == depth - 1:
                head.next = 0
            else:
                head.next = head + 1

        if writing and not reading:
            count.next = count + 1
        elif reading and not writing:
            count.next = count - 1
        else:
            count.next = count

        # The output view only changes when it is empty or the current view
        # word is taken, so the driven word stays stable across a read clock.
        if not view_valid or reading:
            if count == 0 and not writing:
                view_valid.next = False
                view_sop.next = False
                view_eop.next = False
                view_hdr.next = False
                view_err.next = 0
            elif count == 0 and writing:
                view_valid.next = True
                view_data.next = i_data
                view_sop.next = i_sop
                view_eop.next = i_eop
                view_hdr.next = i_hdr_ok
                view_err.next = i_err
            else:
                view_valid.next = True
                view_data.next = data_mem[head.val]
                view_sop.next = sop_mem[head.val]
                view_eop.next = eop_mem[head.val]
                view_hdr.next = hdr_mem[head.val]
                view_err.next = err_mem[head.val]
        else:
            view_valid.next = view_valid

    return handshake, storage


@block
def status_fifo(i_push, i_status, o_pop, o_status, o_valid, level,
                clk, reset, depth=2):
    """Small FIFO holding the independent per-frame completion status."""

    mem = [Signal(intbv(0)[2:]) for _ in range(depth)]
    head = Signal(intbv(0, min=0, max=depth))
    tail = Signal(intbv(0, min=0, max=depth))
    count = Signal(intbv(0, min=0, max=depth + 1))

    @always_comb
    def handshake():
        o_valid.next = count > 0
        level.next = count
        o_status.next = mem[head.val]

    @always_seq(clk.posedge, reset=reset)
    def logic():
        push_now = bool(i_push) and (count < depth)
        pop_now = bool(o_pop) and (count > 0)

        if push_now:
            mem[tail.val].next = i_status
            if tail == depth - 1:
                tail.next = 0
            else:
                tail.next = tail + 1
        if pop_now:
            if head == depth - 1:
                head.next = 0
            else:
                head.next = head + 1
        if push_now and not pop_now:
            count.next = count + 1
        elif pop_now and not push_now:
            count.next = count - 1
        else:
            count.next = count

    return handshake, logic


@block
def DataMover(i_valid, i_ready, i_data, i_sop, i_eop, i_header_good, i_gap,
              o_valid, o_ready, o_data, o_sop, o_eop, o_hdr_ok,
              o_header_bad, o_payload_gap,
              status_valid, status, status_pop,
              accept_count, take_count, error_count,
              level, taken_strobe, taken_data, taken_sop, taken_eop,
              taken_hdr, taken_err, clk, reset, depth=2, width=8):
    """Top level fixed width data mover.

    Inputs
    ------
    i_valid, i_data, i_sop, i_eop, i_header_good, i_gap : input stream.
        ``i_gap`` pulses when a payload beat is visibly missing.
    o_ready, status_pop : consumer controls.

    Outputs
    -------
    o_* : output stream with the header flag and two independent error flags.
    status_valid, status : per-frame completion code FIFO.
    accept_count, take_count, error_count : event based counters.
    level : number of beats currently buffered.
    """

    internal_ready = Signal(bool(0))
    accepted = Signal(bool(0))
    taken = Signal(bool(0))

    hdr_bad_live = Signal(bool(0))
    gap_live = Signal(bool(0))
    frame_active = Signal(bool(0))
    live_status = Signal(intbv(STATUS_INCOMPLETE)[2:])
    err_code_sig = Signal(intbv(0)[2:])

    fifo_err = Signal(intbv(0)[2:])
    fifo_hdr_ok = Signal(bool(0))
    fifo_sop = Signal(bool(0))
    fifo_eop = Signal(bool(0))
    fifo_valid = Signal(bool(0))

    status_push = Signal(bool(0))
    status_word = Signal(intbv(0)[2:])
    status_level = Signal(intbv(0, min=0, max=depth + 1))
    closing_with_error = Signal(bool(0))
    header_bad_now = Signal(bool(0))

    @always_comb
    def accept_logic():
        accepted.next = bool(i_valid) and bool(internal_ready)
        # Use the single-cycle FIFO read pulse so a held-ready consumer does
        # not count the same head word more than once.
        taken.next = bool(taken_strobe)

    checker = frame_checker(
        accepted, i_sop, i_eop, i_header_good, i_gap,
        hdr_bad_live, gap_live, frame_active, live_status,
        clk, reset)

    @always_comb
    def header_verdict():
        # On an accepted header beat use the current header input directly;
        # the registered live flag only settles after the clock edge.
        header_bad_now.next = hdr_bad_live
        if accepted and (not frame_active or bool(i_sop)):
            header_bad_now.next = not bool(i_header_good)

    @always_comb
    def err_encoding():
        err_code_sig.next = err_code(header_bad_now, gap_live)

    @always_comb
    def status_push_logic():
        status_push.next = accepted and bool(i_eop)
        if header_bad_now:
            status_word.next = STATUS_HEADER_BAD
        elif gap_live:
            status_word.next = STATUS_PAYLOAD_GAP
        else:
            status_word.next = STATUS_GOOD

    @always_comb
    def closing_error_logic():
        closing_with_error.next = (accepted and bool(i_eop) and
                                   (bool(header_bad_now) or bool(gap_live)))

    fifo = stream_fifo(
        i_valid, internal_ready, i_data, i_sop, i_eop, i_header_good,
        err_code_sig,
        fifo_valid, o_ready, o_data, fifo_sop, fifo_eop, fifo_hdr_ok,
        fifo_err, level, taken_strobe, taken_data, taken_sop, taken_eop,
        taken_hdr, taken_err, clk, reset, depth=depth, width=width)

    stat_fifo = status_fifo(
        status_push, status_word, status_pop, status, status_valid,
        status_level, clk, reset, depth=depth)

    @always_comb
    def output_passthrough():
        o_valid.next = fifo_valid
        o_sop.next = fifo_sop
        o_eop.next = fifo_eop
        o_hdr_ok.next = fifo_hdr_ok
        o_header_bad.next = bool(fifo_err[1])
        o_payload_gap.next = bool(fifo_err[0])

    @always_seq(clk.posedge, reset=reset)
    def counters():
        accept_count.next = accept_count
        take_count.next = take_count
        error_count.next = error_count
        if accepted and not taken:
            accept_count.next = accept_count + 1
        elif taken and not accepted:
            take_count.next = take_count + 1
        elif accepted and taken:
            accept_count.next = accept_count + 1
            take_count.next = take_count + 1
        if closing_with_error:
            error_count.next = error_count + 1

    return (accept_logic, checker, header_verdict, err_encoding,
            status_push_logic,
            closing_error_logic, fifo, stat_fifo, output_passthrough,
            counters)
