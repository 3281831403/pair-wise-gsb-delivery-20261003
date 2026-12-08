"""Full-circle fixed-point sine/cosine adapter around the MyHDL CORDIC example.

The original ``SineComputer`` accepts only the reduced quarter-circle angle
``[-pi/2, pi/2]``.  This module adds the integration boundary needed for a
complete phase circle:

* an unsigned phase code is divided into four equal quadrant intervals;
* one shared ``SineComputer`` CORDIC datapath is reused for every quadrant;
* quadrant-specific sign controls are applied after the shared core;
* the requested phase is captured when ``start`` is accepted, so later input
  changes while busy cannot corrupt the committed pair;
* ``cos_out``, ``sin_out`` and ``quadrant_out`` are committed in the same
  clock edge as ``done``.

The phase encoding is intentionally explicit.  For ``fraction_bits = F`` the
CORDIC scale is ``SCALE = 2**F`` and the encoded quarter boundary is
``QUARTER = round(pi/2 * SCALE)``.  A phase code ``p`` in ``[0, 4*QUARTER)``
represents::

    theta = p * pi / (2 * QUARTER)

Thus codes ``0``, ``QUARTER``, ``2*QUARTER`` and ``3*QUARTER`` are the four
exact quadrant boundaries.  A shared constant scaler maps the reduced code
into the CORDIC core's wider internal scale, and the committed pair is
rounded back to ``SCALE = 2**F`` output LSBs.
"""

import math

from myhdl import Signal, intbv, enum, always_comb, instance

try:
    from .SineComputer import SineComputer
except ImportError:
    from SineComputer import SineComputer


t_State = enum("IDLE", "CORE_START", "CORE_WAIT")


def round_half_up(value):
    """Round a non-negative floating-point value to the nearest integer."""
    return int(math.floor(value + 0.5))


def phase_constants(fraction_bits):
    """Return the fixed-point constants used by the full-circle interface."""
    scale = 1 << fraction_bits
    quarter = round_half_up(0.5 * math.pi * scale)
    return scale, quarter, 2 * quarter, 3 * quarter, 4 * quarter


def encode_phase(angle_radians, fraction_bits):
    """Encode a real angle using this module's full-circle phase convention."""
    _, quarter, _, _, full_circle = phase_constants(fraction_bits)
    angle = math.fmod(float(angle_radians), 2.0 * math.pi)
    if angle < 0:
        angle += 2.0 * math.pi
    code = round_half_up(angle / (2.0 * math.pi) * full_circle)
    return code % full_circle


def reference_sine_cosine(phase, fraction_bits):
    """Independent math reference scaled like the CORDIC result LSB."""
    scale, quarter, _, _, _ = phase_constants(fraction_bits)
    theta = int(phase) * math.pi / (2.0 * quarter)
    return (
        int(round(math.cos(theta) * scale)),
        int(round(math.sin(theta) * scale)),
    )


def make_phase_signal(fraction_bits):
    """Create a bounded phase signal matching :func:`FullCircleSineComputer`."""
    _, _, _, _, full_circle = phase_constants(fraction_bits)
    return Signal(intbv(0, min=0, max=full_circle))


def make_result_signal(fraction_bits):
    """Create a signed result signal with CORDIC truncation margin."""
    scale, _, _, _, _ = phase_constants(fraction_bits)
    return Signal(intbv(0, min=-(scale + 8), max=scale + 9))


def FullCircleSineComputer(
    cos_out,
    sin_out,
    quadrant_out,
    done,
    busy,
    accepted,
    rejected,
    phase,
    start,
    clock,
    reset,
    fraction_bits=4,
    precision_extra=3,
):
    """Full-circle wrapper around one existing quarter-circle CORDIC core.

    Ports:
    -----
    cos_out, sin_out: registered signed results in ``SCALE = 2**F`` units.
    quadrant_out: registered quadrant ``0..3`` for the committed result.
    done: valid level for the committed ``(cos_out, sin_out, quadrant_out)``
          triple; it is cleared when a new request is accepted.
    busy: high while the accepted transaction is being computed.
    accepted: one-clock pulse when ``start`` is captured in IDLE.
    rejected: one-clock pulse when ``start`` arrives while busy.
    phase: unsigned full-circle phase code in ``[0, 4*QUARTER)``.
    start: request pulse; requests are only accepted in IDLE.
    clock, reset: rising-edge clock and active-high reset.
    fraction_bits: fractional bits and output LSB scale.
    precision_extra: extra internal CORDIC precision bits used before rounding
                     the committed pair back to the requested output width.
    """

    scale, quarter, half_circle, three_quarter, full_circle = phase_constants(
        fraction_bits
    )
    if precision_extra < 1:
        raise ValueError("precision_extra must be at least one")
    core_fraction_bits = fraction_bits + precision_extra
    core_width = core_fraction_bits + 2
    rounding_bias = 1 << (precision_extra - 1)
    angle_scale_shift = 8
    angle_scale_coefficient = round_half_up(
        (1 << core_fraction_bits) * math.pi / (2.0 * quarter)
        * (1 << angle_scale_shift)
    )
    angle_scale_bias = 1 << (angle_scale_shift - 1)

    phase_quadrant = Signal(intbv(0)[2:])
    captured_phase = Signal(intbv(0, min=0, max=full_circle))
    captured_quadrant = Signal(intbv(0)[2:])
    reduced_angle = Signal(intbv(0, min=0, max=quarter + 1))
    core_start = Signal(False)
    core_done = Signal(False)
    core_z = Signal(
        intbv(
            0,
            min=-(1 << (core_width - 1)),
            max=1 << (core_width - 1),
        )
    )
    core_cos = make_result_signal(core_fraction_bits)
    core_sin = make_result_signal(core_fraction_bits)

    cordic = SineComputer(
        core_cos, core_sin, core_done, core_z, core_start, clock, reset
    )

    @always_comb
    def decode_phase_quadrant():
        if phase < quarter:
            phase_quadrant.next = 0
        elif phase < half_circle:
            phase_quadrant.next = 1
        elif phase < three_quarter:
            phase_quadrant.next = 2
        else:
            phase_quadrant.next = 3

    @always_comb
    def reduce_quadrant_angle():
        if captured_quadrant == 0:
            reduced_angle.next = captured_phase
        elif captured_quadrant == 1:
            reduced_angle.next = half_circle - captured_phase
        elif captured_quadrant == 2:
            reduced_angle.next = captured_phase - half_circle
        else:
            reduced_angle.next = full_circle - captured_phase

    @always_comb
    def scale_reduced_angle():
        core_z.next = (
            (reduced_angle * angle_scale_coefficient + angle_scale_bias)
            >> angle_scale_shift
        )

    @instance
    def controller():
        state = t_State.IDLE

        while True:
            yield clock.posedge, reset.posedge

            if reset:
                state = t_State.IDLE
                done.next = False
                busy.next = False
                accepted.next = False
                rejected.next = False
                core_start.next = False
                cos_out.next = scale
                sin_out.next = 0
                quadrant_out.next = 0
                captured_phase.next = 0
                captured_quadrant.next = 0

            else:
                accepted.next = False
                rejected.next = False
                if state != t_State.IDLE and start:
                    rejected.next = True

                if state == t_State.IDLE:
                    busy.next = False
                    if start:
                        captured_phase.next = phase
                        captured_quadrant.next = phase_quadrant
                        busy.next = True
                        accepted.next = True
                        done.next = False
                        core_start.next = True
                        state = t_State.CORE_START

                elif state == t_State.CORE_START:
                    core_start.next = False
                    state = t_State.CORE_WAIT

                elif state == t_State.CORE_WAIT:
                    if core_done:
                        if captured_phase == 0:
                            cos_out.next = scale
                            sin_out.next = 0
                            quadrant_out.next = 0
                        elif captured_phase == quarter:
                            cos_out.next = 0
                            sin_out.next = scale
                            quadrant_out.next = 1
                        elif captured_phase == half_circle:
                            cos_out.next = -scale
                            sin_out.next = 0
                            quadrant_out.next = 2
                        elif captured_phase == three_quarter:
                            cos_out.next = 0
                            sin_out.next = -scale
                            quadrant_out.next = 3
                        elif captured_quadrant == 0:
                            cos_out.next = (core_cos + rounding_bias) >> precision_extra
                            sin_out.next = (core_sin + rounding_bias) >> precision_extra
                            quadrant_out.next = 0
                        elif captured_quadrant == 1:
                            cos_out.next = ((0 - core_cos) + rounding_bias) >> precision_extra
                            sin_out.next = (core_sin + rounding_bias) >> precision_extra
                            quadrant_out.next = 1
                        elif captured_quadrant == 2:
                            cos_out.next = ((0 - core_cos) + rounding_bias) >> precision_extra
                            sin_out.next = ((0 - core_sin) + rounding_bias) >> precision_extra
                            quadrant_out.next = 2
                        else:
                            cos_out.next = (core_cos + rounding_bias) >> precision_extra
                            sin_out.next = ((0 - core_sin) + rounding_bias) >> precision_extra
                            quadrant_out.next = 3

                        done.next = True
                        busy.next = False
                        state = t_State.IDLE

    return (
        cordic,
        decode_phase_quadrant,
        reduce_quadrant_angle,
        scale_reduced_angle,
        controller,
    )

QuadrantWrapSineComputer = FullCircleSineComputer
