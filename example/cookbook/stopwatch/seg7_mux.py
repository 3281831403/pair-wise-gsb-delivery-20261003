"""Time-multiplexed seven-segment display controller.

The display is scanned one digit at a time.  A frame is built from a single
latched request, so changing ``value`` never mixes digits from two different
samples.  A blank interval is inserted between digits; the digit select lines
are all low while the segment source is changed.

The segment encoding is the active-low encoding already used by the stopwatch
example in ``seven_segment.py``.  A value is packed as one BCD nibble per
digit (nibble 0 is the least significant/right-most digit).
"""

from myhdl import always, always_comb, block, intbv, Signal

try:
    from .seven_segment import encoding as _encoding
except ImportError:  # examples are normally executed from this directory
    from seven_segment import encoding as _encoding


# All segments off for the active-low encoding used by the existing example.
SEG_OFF = 0x7F

# The original bcd2led table plus entries for non-BCD values.  Non-BCD
# nibbles are blanked instead of being displayed as an arbitrary code.
SEG_CODE = tuple(int(_encoding[digit], 2) for digit in range(10)) + (SEG_OFF,) * 6


def pack_bcd(*digits):
    """Pack BCD digits into a value (least significant digit first)."""

    value = 0
    for index, digit in enumerate(digits):
        digit = int(digit)
        if not 0 <= digit <= 9:
            raise ValueError("BCD digit out of range: %r" % (digit,))
        value |= digit << (4 * index)
    return value


def unpack_bcd(value, digits=4):
    """Return the BCD nibbles of *value*, least significant digit first."""

    return tuple((int(value) >> (4 * index)) & 0xF for index in range(digits))


@block
def Seg7Mux(
    seg,
    digit_sel,
    blank,
    frame,
    active_data,
    value,
    write,
    ready,
    accept,
    clear,
    reset,
    clock,
    digits=4,
    frame_cycles=256,
    blank_cycles=4,
    brightness_budget=20,
):
    """Scan a BCD value onto a multiplexed seven-segment display.

    Parameters
    ----------
    seg : Signal(intbv(0)[7:])
        Segment output, using the active-low code in ``seven_segment.py``.
    digit_sel : Signal(intbv(0)[digits:])
        One-hot digit select.  It is all zero while ``blank`` is asserted.
    blank : Signal(bool)
        High during the inter-digit blanking interval.  Its duration is
        exactly ``blank_cycles`` clock cycles.
    frame : Signal(bool)
        One-clock pulse at a frame boundary, when ``active_data`` changes.
    active_data : Signal(intbv(0)[digits*4:])
        BCD value latched for the current frame.  This output makes frame
        coherence directly observable in a waveform.
    value : Signal(intbv(0)[digits*4:])
        BCD value presented by the control port.
    write : Signal(bool)
        Request strobe.  A request is accepted when ``write and ready``.
    ready : Signal(bool)
        High when the two-entry request queue has room and no clear is active.
    accept : Signal(bool)
        Combinational acceptance pulse (``write and ready``).
    clear : Signal(bool)
        Synchronous display clear.  It aborts the current frame, blanks all
        digits, drops pending requests, and starts again at zero.
    reset : ResetSignal
        Active-high reset.
    clock : Signal(bool)
        Scan clock.
    digits : int
        Number of multiplexed digits.
    frame_cycles : int
        Scan-frame period in clock cycles.  Must be a multiple of ``digits``.
    blank_cycles : int
        Blanking interval between adjacent digit selections.
    brightness_budget : int
        Minimum acceptable per-digit duty cycle in percent.
    """

    if not 1 <= digits <= 4:
        raise ValueError("digits must be between 1 and 4")
    if frame_cycles % digits:
        raise ValueError("frame_cycles must be a multiple of digits")

    digit_cycles = frame_cycles // digits
    if not 1 <= blank_cycles < digit_cycles:
        raise ValueError("blank_cycles must leave time for each digit")
    active_cycles = digit_cycles - blank_cycles
    if active_cycles * 100 < frame_cycles * brightness_budget:
        raise ValueError("frame timing does not meet the brightness budget")

    data_width = digits * 4
    # The queue is deliberately two explicit registers, not a segment-code
    # buffer.  At most two accepted requests wait for the next two frames.
    request0 = Signal(intbv(0)[data_width:])
    request1 = Signal(intbv(0)[data_width:])
    pending = Signal(intbv(0, min=0, max=3))

    sample = Signal(intbv(0)[data_width:])
    active_count = Signal(intbv(0, min=0, max=active_cycles))
    blank_count = Signal(intbv(0, min=0, max=blank_cycles))
    digit_index = Signal(intbv(0, min=0, max=digits))
    frame_pulse = Signal(bool(0))

    blank_state = Signal(bool(1))
    select_state = Signal(intbv(0)[digits:])
    digit_raw = Signal(intbv(0xF)[4:])

    @always_comb
    def status():
        if clear or reset:
            ready.next = 0
            accept.next = 0
        else:
            ready.next = pending < 2
            accept.next = write and pending < 2

    @always_comb
    def mux_digit():
        digit_raw.next = (sample >> (digit_index * 4)) & 0xF

    @always_comb
    def segment_decode():
        if blank_state:
            seg.next = SEG_OFF
        elif digit_raw == 0:
            seg.next = SEG_CODE[0]
        elif digit_raw == 1:
            seg.next = SEG_CODE[1]
        elif digit_raw == 2:
            seg.next = SEG_CODE[2]
        elif digit_raw == 3:
            seg.next = SEG_CODE[3]
        elif digit_raw == 4:
            seg.next = SEG_CODE[4]
        elif digit_raw == 5:
            seg.next = SEG_CODE[5]
        elif digit_raw == 6:
            seg.next = SEG_CODE[6]
        elif digit_raw == 7:
            seg.next = SEG_CODE[7]
        elif digit_raw == 8:
            seg.next = SEG_CODE[8]
        elif digit_raw == 9:
            seg.next = SEG_CODE[9]
        else:
            seg.next = SEG_OFF

    @always(clock.posedge, reset.posedge)
    def scan():
        if reset:
            request0.next = 0
            request1.next = 0
            pending.next = 0
            sample.next = 0
            active_count.next = 0
            blank_count.next = 0
            digit_index.next = 0
            frame_pulse.next = 0
            blank_state.next = 1
            select_state.next = 0
        elif clear:
            # Drop everything and blank the panel for the clear interval.
            # No digit can be selected while clear is active, and no partial
            # frame of the old value is visible.
            request0.next = 0
            request1.next = 0
            pending.next = 0
            sample.next = 0
            active_count.next = 0
            blank_count.next = 0
            digit_index.next = 0
            frame_pulse.next = 0
            blank_state.next = 1
            select_state.next = 0
        else:
            frame_pulse.next = 0

            if blank_state:
                select_state.next = 0
                if blank_count == blank_cycles - 1:
                    blank_count.next = 0
                    blank_state.next = 0
                    active_count.next = 0
                    select_state.next = 1 << digit_index
                else:
                    blank_count.next = blank_count + 1
            else:
                select_state.next = 1 << digit_index
                if active_count == active_cycles - 1:
                    active_count.next = 0
                    blank_count.next = 0
                    blank_state.next = 1
                    select_state.next = 0

                    if digit_index == digits - 1:
                        digit_index.next = 0
                        frame_pulse.next = 1
                    else:
                        digit_index.next = digit_index + 1
                else:
                    active_count.next = active_count + 1

            # The request queue is updated on every cycle, not only during the
            # active window.  A write during blanking or on the last active
            # cycle of a digit is therefore accepted exactly once.
            if not blank_state and active_count == active_cycles - 1 and digit_index == digits - 1:
                # Frame boundary: consume the oldest accepted request.
                if pending > 0:
                    sample.next = request0
                    if pending == 2:
                        request0.next = request1
                        pending.next = 1
                    else:
                        if write and pending < 2:
                            request0.next = value
                            pending.next = 1
                        else:
                            pending.next = 0
                else:
                    if write and pending < 2:
                        request0.next = value
                        pending.next = 1
            else:
                if write and pending < 2:
                    if pending == 0:
                        request0.next = value
                        pending.next = 1
                    elif pending == 1:
                        request1.next = value
                        pending.next = 2

    @always_comb
    def outputs():
        blank.next = blank_state
        frame.next = frame_pulse
        active_data.next = sample
        digit_sel.next = select_state

    return status, mux_digit, segment_decode, scan, outputs
