"""
Basic shifting is defined in PyRTL's core library, see:

- :func:`.shift_left_logical`

- :func:`.shift_right_logical`

- :func:`.shift_right_arithmetic`

:func:`barrel_shifter` should only be used when more complex shifting behavior is
required. For shifting or rotating a variable-position sub-range of a wider word,
use :func:`windowed_shifter` (or the registered :class:`WindowedShifter` wrapper).
"""

from enum import IntEnum

import pyrtl

from pyrtl.wire import WireVector, WireVectorLike


class Direction(IntEnum):
    """Assigns names to each shift direction, to improve code readability."""

    RIGHT = 0
    LEFT = 1


class Mode(IntEnum):
    """Assigns names to each :func:`windowed_shifter` operating mode."""

    LINEAR = 0
    CIRCULAR = 1


def barrel_shifter(
    bits_to_shift: WireVector,
    bit_in: WireVectorLike,
    direction: WireVectorLike,
    shift_dist: WireVector,
    wrap_around=0,
) -> WireVector:
    """Create a barrel shifter.

    .. doctest only::

        >>> import pyrtl
        >>> pyrtl.reset_working_block()

    Example::

        >>> bits_to_shift = pyrtl.Input(name="input", bitwidth=8)
        >>> shift_dist = pyrtl.Input(name="shift_dist", bitwidth=3)
        >>> output = pyrtl.Output(name="output")

        >>> output <<= pyrtl.rtllib.barrel.barrel_shifter(
        ...     bits_to_shift,
        ...     bit_in=1,
        ...     direction=pyrtl.rtllib.barrel.Direction.RIGHT,
        ...     shift_dist=shift_dist)

        >>> sim = pyrtl.Simulation()
        >>> sim.step(provided_inputs={"input": 0x55, "shift_dist": 4})
        >>> hex(sim.inspect("output"))
        '0xf5'

    :param bits_to_shift: :class:`.WireVector` with the value to shift.
    :param bit_in: A 1-bit :class:`.WireVector` representing the value to shift in.
    :param direction: A one bit :class:`.WireVector` representing the shift direction
        (``0`` = shift right, ``1`` = shift left). If ``direction`` is constant, use
        :class:`Direction` to improve code readability (``direction=Direction.RIGHT``
        instead of ``direction=0``).
    :param shift_dist: :class:`.WireVector` representing the amount to shift.
    :param wrap_around: ****currently not implemented****

    :return: The shifted :class:`.WireVector`.
    """
    from pyrtl import concat, select  # just for readability

    if wrap_around != 0:
        raise NotImplementedError

    # Implement with logN stages pyrtl.muxing between shifted and un-shifted values
    final_width = len(bits_to_shift)
    val = bits_to_shift
    append_val = bit_in

    for i in range(len(shift_dist)):
        shift_amt = pow(2, i)  # stages shift 1,2,4,8,...
        if shift_amt < final_width:
            newval = select(
                direction,
                concat(val[:-shift_amt], append_val),  # shift left
                concat(append_val, val[shift_amt:]),
            )  # shift right
            val = select(
                shift_dist[i],
                truecase=newval,  # if bit of shift is 1, do the shift
                falsecase=val,
            )  # otherwise, don't
            # the value to append grows exponentially, but is capped at full width
            append_val = concat(append_val, append_val)[:final_width]
        else:
            # if we are shifting this much, all the data is gone
            val = select(
                shift_dist[i],
                truecase=append_val,  # if bit of shift is 1, do the shift
                falsecase=val,
            )  # otherwise, don't

    return val


def _rotate_word_right(val, dist, width):
    """Rotate a full ``width``-bit word right by the dynamic distance ``dist``."""
    from pyrtl import concat, select

    out = val
    for i in range(len(dist)):
        amt = 1 << i
        if amt >= width:
            break
        rotated = concat(out[:amt], out[amt:])
        out = select(dist[i], truecase=rotated, falsecase=out)
    return out


def _rotate_word_left(val, dist, width):
    """Rotate a full ``width``-bit word left by the dynamic distance ``dist``."""
    from pyrtl import concat, select

    out = val
    for i in range(len(dist)):
        amt = 1 << i
        if amt >= width:
            break
        rotated = concat(out[: width - amt], out[width - amt:])
        out = select(dist[i], truecase=rotated, falsecase=out)
    return out


def _low_mask(width, word_width):
    """Contiguous mask with the low ``width`` (dynamic) positions set."""
    from pyrtl import concat

    bits = [width > i for i in range(word_width)]
    return concat(*reversed(bits))


def _modulo_window_width(dist, width):
    """Return ``dist % width`` for a dynamic positive ``width``.

    Binary modular reduction walks a divisor that starts at the largest useful
    power-of-two multiple of ``width`` and halves each stage, subtracting whenever
    the running remainder is at least the divisor. Every power-of-two multiple is
    considered once, from largest to smallest, so it removes *any* number of whole
    turns and returns the true remainder. It uses only comparisons, subtraction and
    muxes (no multiplier), which keeps the result independent of how many times the
    data has already rotated.
    """
    from pyrtl import concat, select

    top_k = len(dist) - 1
    wide = len(dist) + 1
    remainder = concat(pyrtl.Const(0, bitwidth=wide - len(dist)), dist)
    width = concat(pyrtl.Const(0, bitwidth=wide - len(width)), width)
    divisor = concat(width, pyrtl.Const(0, bitwidth=top_k))
    pad = wide - len(divisor)
    if pad > 0:
        divisor = concat(pyrtl.Const(0, bitwidth=pad), divisor)
    for _ in range(top_k + 1):
        remainder = select(
            remainder >= divisor,
            truecase=remainder - divisor,
            falsecase=remainder,
        )
        divisor = pyrtl.shift_right_logical(divisor, pyrtl.Const(1))
    return remainder


def _window_barrel(window, mask, dist, direction, mode, fill, width):
    """Linear/circular barrel shifter operating only inside a dynamic window.

    The window occupies the low ``width`` bits of ``window``; ``mask`` marks those
    bits. The result never drives a bit outside the window.
    """
    from pyrtl import concat, select

    word_width = len(window)
    guard_zero = pyrtl.Const(0)
    wide_dist = concat(guard_zero, dist)
    wide_width = concat(guard_zero, width)

    # Circular distance folds modulo the *actual* window width, so arbitrarily many
    # whole rotations never get "stuck" on an old value.
    circ_dist = _modulo_window_width(wide_dist, wide_width)[: len(dist)]
    # Linear mode uses the raw distance; an overflow (>= width) fills the window.
    linear_overflow = (~mode) & (wide_dist >= wide_width)
    eff_dist = select(mode, truecase=circ_dist, falsecase=dist)

    val = window
    fill_bus = concat(*([fill] * word_width))
    for i in range(len(eff_dist)):
        amt = 1 << i
        if amt >= word_width:
            break

        low_amt = _low_mask(pyrtl.Const(amt), word_width)
        stay_mask = _low_mask(
            concat(guard_zero, width) - pyrtl.Const(amt), word_width
        )
        high_zone = mask & ~stay_mask
        wrap_dist = concat(guard_zero, width) - pyrtl.Const(amt)

        # Circular: one contiguous part shifts in place, the other wraps to the
        # opposite window edge. All masks are window-relative, so nothing leaks.
        left_stay = pyrtl.shift_left_logical(
            val & (mask & stay_mask), pyrtl.Const(amt)
        )
        left_wrap = pyrtl.shift_right_logical(val & high_zone, wrap_dist)
        left_rot = (left_stay & mask) | (left_wrap & low_amt)
        right_stay = pyrtl.shift_right_logical(
            val & (mask & ~low_amt), pyrtl.Const(amt)
        )
        right_wrap = pyrtl.shift_left_logical(
            val & (mask & low_amt), wrap_dist
        )
        right_rot = (right_stay & mask) | (right_wrap & high_zone)
        rotated = select(direction, truecase=left_rot, falsecase=right_rot)

        # Linear: vacated window slots take the fill value instead of wrapping.
        moved_left = pyrtl.shift_left_logical(val, pyrtl.Const(amt))
        left_linear = (moved_left & mask) | (fill_bus & mask & low_amt)
        moved_right = pyrtl.shift_right_logical(val, pyrtl.Const(amt))
        right_linear = (moved_right & mask) | (fill_bus & high_zone)
        linear = select(
            direction, truecase=left_linear, falsecase=right_linear
        )

        newval = select(mode, truecase=rotated, falsecase=linear)
        # A circular stage only exists below the window width (its folded distance
        # is always < width); the mask-safe linear stages only need the distance bit.
        circular_stage = eff_dist[i] & (width > amt)
        stage_on = select(mode, truecase=circular_stage, falsecase=eff_dist[i])
        val = select(stage_on, truecase=newval, falsecase=val)

    # A linear distance >= width shifts every window bit out, leaving all fill.
    return select(linear_overflow, truecase=fill_bus & mask, falsecase=val)


def windowed_shifter(
    data,
    window_start,
    window_len,
    shift_dist,
    direction,
    mode,
    fill,
    bypass_mask=None,
):
    """Shift/rotate a contiguous, variable-position window inside a wider word.

    Only the ``window_len`` bits beginning at ``window_start`` are moved. Bits
    outside the window keep their original value, except where ``bypass_mask`` is
    set: those positions instead take the ``fill`` value. ``bypass_mask`` is
    interpreted in the original (unshifted) bit coordinates, so an update that
    overlaps the window only changes positions it is actually allowed to change.

    Two modes are supported, selected by ``mode``:

    * :attr:`Mode.LINEAR` (``0``): a normal shift. Bits that leave the window are
      replaced by ``fill``; a distance of at least the window length fills the whole
      window. Nothing is shifted past the window.
    * :attr:`Mode.CIRCULAR` (``1``): bits wrap around inside the window. The
      distance is reduced modulo the *current* window length, so rotating by many
      whole turns behaves exactly like rotating by the remainder.

    ``direction`` selects :attr:`Direction.LEFT` (``1``) or :attr:`Direction.RIGHT`
    (``0``). The window may start in the middle of the word and may be empty
    (``window_len == 0``), in which case ``data`` is returned unchanged.

    The function is purely combinational and built from logarithmic barrel stages,
    so its area scales with the amount of data moved (``O(width * log width)``)
    rather than storing a full word for every possible window length.

    :param data: :class:`.WireVector` holding the word to transform.
    :param window_start: Index of the window's least-significant bit.
    :param window_len: Dynamic window length in bits (``0`` means an empty window).
    :param shift_dist: Shift/rotate distance; may be larger than the window.
    :param direction: One-bit direction (see :class:`Direction`).
    :param mode: One-bit mode (see :class:`Mode`).
    :param fill: One-bit value shifted in for linear moves and bypass updates.
    :param bypass_mask: Optional word-width mask selecting out-of-window positions
        that take ``fill`` instead of keeping their old value.
    :return: A tuple ``(result, valid)`` where ``result`` is the transformed word and
        ``valid`` is low when the window does not fit inside ``data``.
    """
    from pyrtl import PyrtlError, as_wires, concat, select

    data = as_wires(data)
    window_start = as_wires(window_start)
    window_len = as_wires(window_len)
    shift_dist = as_wires(shift_dist)
    direction = as_wires(direction)
    mode = as_wires(mode)
    fill = as_wires(fill)

    word_width = len(data)
    if len(direction) != 1:
        raise PyrtlError("direction must be a one-bit WireVector")
    if len(mode) != 1:
        raise PyrtlError("mode must be a one-bit WireVector")
    if len(fill) != 1:
        raise PyrtlError("fill must be a one-bit WireVector")

    if bypass_mask is None:
        bypass_mask = pyrtl.Const(0, bitwidth=word_width)
    else:
        bypass_mask = as_wires(bypass_mask)
        if len(bypass_mask) != word_width:
            raise PyrtlError("bypass_mask must match the data width")

    # The window is legal only when it lies entirely inside the word.
    valid = (
        (window_len + window_start <= word_width)
        & (window_len <= word_width)
        & (window_start < word_width)
    )

    # Right-rotate the whole word so the window lands in the low bits, which lets a
    # single barrel shifter handle any starting position.
    aligned = _rotate_word_right(data, window_start, word_width)
    mask = _low_mask(window_len, word_width)
    window = aligned & mask
    shifted = _window_barrel(
        window, mask, shift_dist, direction, mode, fill, window_len
    )

    # Splice the moved window back together with the untouched/bypassed outside.
    # The bypass mask uses original coordinates, so rotate it into aligned space.
    fill_bus = concat(*([fill] * word_width))
    aligned_bypass = _rotate_word_right(bypass_mask, window_start, word_width)
    bypassed = (fill_bus & aligned_bypass) | (aligned & ~aligned_bypass)
    spliced = (shifted & mask) | (bypassed & ~mask)

    # Undo the initial rotation to restore the original bit positions.
    result = _rotate_word_left(spliced, window_start, word_width)
    return result, valid


class WindowedShifter:
    """Registered, stall-free wrapper around :func:`windowed_shifter`.

    Every accepted input produces a result one cycle later, and a new input can be
    accepted on every clock (the controls are sampled together with the data, so
    changing the distance, direction, mode or window between back-to-back inputs
    needs no stalls). Consumers that only use a fixed window see the same latency as
    a simple registered interface: one cycle of delay, one result per cycle.

    Assign each :class:`.Input` every cycle and read :attr:`result` / :attr:`valid`
    on the following cycle.
    """

    def __init__(
        self,
        bitwidth,
        start_bitwidth,
        len_bitwidth,
        dist_bitwidth,
        name="windowed_shifter",
    ):
        with pyrtl.name_scope(name):
            self.data = pyrtl.Input(bitwidth, "data")
            self.window_start = pyrtl.Input(start_bitwidth, "window_start")
            self.window_len = pyrtl.Input(len_bitwidth, "window_len")
            self.shift_dist = pyrtl.Input(dist_bitwidth, "shift_dist")
            self.direction = pyrtl.Input(1, "direction")
            self.mode = pyrtl.Input(1, "mode")
            self.fill = pyrtl.Input(1, "fill")
            self.bypass_mask = pyrtl.Input(bitwidth, "bypass_mask")

            shifted, valid = windowed_shifter(
                self.data,
                self.window_start,
                self.window_len,
                self.shift_dist,
                self.direction,
                self.mode,
                self.fill,
                self.bypass_mask,
            )
            self.result = pyrtl.Register(bitwidth, "result")
            self.valid = pyrtl.Register(1, "valid")
            self.result.next <<= shifted
            self.valid.next <<= valid
