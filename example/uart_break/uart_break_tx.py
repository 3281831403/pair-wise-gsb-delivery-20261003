from myhdl import block, always_comb, always_seq, enum, intbv, Signal


UartBreakState = enum(
    "IDLE",
    "START",
    "DATA",
    "STOP",
    "BREAK_GAP",
    "BREAK",
    "BREAK_RECOVERY",
)


@block
def uart_break_tx(
    tx,
    clk,
    reset_n,
    tx_valid,
    tx_byte,
    tx_ready,
    break_req,
    break_bits,
    byte_accepted,
    break_accepted,
    break_rejected,
    break_busy,
    break_active,
    break_done,
    break_accept_cycle,
    reject_count,
    cycle_count,
    frame_start,
    bit_cycles=1,
    frame_bit_times=10,
    pre_break_idle_bits=1,
    post_break_idle_bits=1,
):
    """8N1 UART transmitter with a bounded line-break request resource.

    The ordinary UART path uses one start bit, eight LSB-first data bits,
    and one stop bit.  A break request is accepted by a one-entry request
    resource.  While that resource is busy, additional rising-edge requests
    are rejected with a pulse.  The transmitter stores at most one pending
    byte in a holding register; there is no byte FIFO.
    """

    state = Signal(UartBreakState.IDLE)
    shift_byte = Signal(intbv(0)[8:])
    hold_byte = Signal(intbv(0)[8:])
    hold_valid = Signal(bool(0))
    bit_index = Signal(intbv(7, min=0, max=8))
    timer = Signal(intbv(0, min=0, max=65536))
    break_cycles = Signal(intbv(0, min=0, max=65536))
    break_request_previous = Signal(bool(0))
    break_pending = Signal(bool(0))

    @always_comb
    def ready_output():
        tx_ready.next = not hold_valid

    @always_seq(clk.posedge, reset=reset_n)
    def transmitter():
        cycle_count.next = cycle_count + 1
        break_request_previous.next = break_req

        byte_accepted.next = 0
        break_accepted.next = 0
        break_rejected.next = 0
        break_done.next = 0
        break_active.next = 0
        frame_start.next = 0

        tx.next = 1
        state.next = state
        timer.next = timer
        bit_index.next = bit_index
        hold_valid.next = hold_valid
        break_pending.next = break_pending
        break_busy.next = break_busy
        reject_count.next = reject_count

        request_rising = (break_req == 1) and (break_request_previous == 0)
        if request_rising:
            if break_busy:
                break_rejected.next = 1
                reject_count.next = reject_count + 1
            else:
                break_busy.next = 1
                break_pending.next = 1
                break_accepted.next = 1
                break_accept_cycle.next = cycle_count

                requested_bit_times = int(break_bits)
                if requested_bit_times < frame_bit_times:
                    requested_bit_times = frame_bit_times
                break_cycles.next = requested_bit_times * bit_cycles

        if tx_valid == 1 and tx_ready == 1:
            if state == UartBreakState.IDLE and not break_pending:
                shift_byte.next = tx_byte
                byte_accepted.next = 1
            else:
                hold_byte.next = tx_byte
                hold_valid.next = 1
                byte_accepted.next = 1

        bit_duration = bit_cycles
        pre_gap_duration = pre_break_idle_bits * bit_cycles
        post_recovery_duration = post_break_idle_bits * bit_cycles

        if state == UartBreakState.IDLE:
            tx.next = 1
            if break_pending:
                state.next = UartBreakState.BREAK_GAP
                timer.next = 0
            elif tx_valid and not hold_valid:
                state.next = UartBreakState.START
                timer.next = 0
                bit_index.next = 7
            elif hold_valid:
                shift_byte.next = hold_byte
                hold_valid.next = 0
                state.next = UartBreakState.START
                timer.next = 0
                bit_index.next = 7

        elif state == UartBreakState.START:
            tx.next = 0
            if timer == 0:
                frame_start.next = 1
            if timer == bit_duration - 1:
                timer.next = 0
                state.next = UartBreakState.DATA
            else:
                timer.next = timer + 1

        elif state == UartBreakState.DATA:
            tx.next = shift_byte[bit_index]
            if timer == bit_duration - 1:
                timer.next = 0
                if bit_index == 0:
                    state.next = UartBreakState.STOP
                else:
                    bit_index.next = bit_index - 1
            else:
                timer.next = timer + 1

        elif state == UartBreakState.STOP:
            tx.next = 1
            if timer == bit_duration - 1:
                timer.next = 0
                if break_pending:
                    state.next = UartBreakState.BREAK_GAP
                elif hold_valid:
                    shift_byte.next = hold_byte
                    hold_valid.next = 0
                    state.next = UartBreakState.START
                    bit_index.next = 7
                else:
                    state.next = UartBreakState.IDLE
            else:
                timer.next = timer + 1

        elif state == UartBreakState.BREAK_GAP:
            tx.next = 1
            if timer == pre_gap_duration - 1:
                timer.next = 0
                break_pending.next = 0
                state.next = UartBreakState.BREAK
            else:
                timer.next = timer + 1

        elif state == UartBreakState.BREAK:
            tx.next = 0
            break_active.next = 1
            if timer == break_cycles - 1:
                timer.next = 0
                state.next = UartBreakState.BREAK_RECOVERY
            else:
                timer.next = timer + 1

        elif state == UartBreakState.BREAK_RECOVERY:
            tx.next = 1
            if timer == 0:
                break_done.next = 1
            if timer == post_recovery_duration - 1:
                timer.next = 0
                break_busy.next = 0
                if hold_valid:
                    shift_byte.next = hold_byte
                    hold_valid.next = 0
                    state.next = UartBreakState.START
                    bit_index.next = 7
                else:
                    state.next = UartBreakState.IDLE
            else:
                timer.next = timer + 1

    return ready_output, transmitter
