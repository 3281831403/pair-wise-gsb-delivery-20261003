"""Exact fused floating-point multiply-add and format conversion.

The ``fma`` entry point combines ``operand_a * operand_b + operand_c`` at full
precision and rounds exactly once to the requested result format.  This preserves
the sign and magnitude of differences that a separately rounded multiply followed
by an add would lose.

``add(mult(a, b), c)`` is also recognized as an FMA.  ``mult`` keeps its historical
result interface, but attaches the exact product operands to the returned value so
the following add can use the fused path.
"""

from dataclasses import dataclass

import pyrtl
from pyrtl.rtllib.float.types import (
    BFloat16,
    Float16,
    Float32,
    Float64,
    RoundingMode,
)
from pyrtl.rtllib.float.utils import get_default_rounding_mode


_FLOAT_BASES = (BFloat16, Float16, Float32, Float64)


@pyrtl.wire_struct
class FloatFMAStatus:
    """Per-operation IEEE-style status bits for one fused multiply-add."""

    invalid: 1
    divide_by_zero: 1
    overflow: 1
    underflow: 1
    inexact: 1
    subnormal: 1
    zero: 1
    exact_zero: 1
    cancellation: 1
    finite_cancellation: 1
    infinite_cancellation: 1
    rounded_to_zero: 1
    subnormal_to_normal: 1
    is_nan: 1
    is_inf: 1
    quiet_nan: 1
    signaling_nan: 1
    sign: 1
    exact: 1


@dataclass(frozen=True)
class _Format:
    exponent_bits: int
    mantissa_bits: int
    bias: int
    max_exponent_field: int

    @property
    def minimum_normal_exponent(self) -> int:
        return 1 - self.bias

    @property
    def maximum_normal_exponent(self) -> int:
        return self.max_exponent_field - 1 - self.bias


@dataclass
class _Decoded:
    value: object
    fmt: _Format
    significand: pyrtl.WireVector
    exponent_quantum: pyrtl.WireVector
    is_zero: pyrtl.WireVector
    is_subnormal: pyrtl.WireVector
    is_normal: pyrtl.WireVector
    is_inf: pyrtl.WireVector
    is_nan: pyrtl.WireVector
    is_signaling_nan: pyrtl.WireVector


@dataclass
class _ProductTag:
    """Exact product information retained on a ``mult`` result."""

    operand_a: object
    operand_b: object
    significand: pyrtl.WireVector


def _float_base_class(value: object) -> type:
    for base in _FLOAT_BASES:
        if isinstance(value, base):
            return base
    msg = f"Expected a PyRTL floating-point value, got {type(value)!r}"
    raise pyrtl.PyrtlError(msg)


def _format_of(value: object) -> _Format:
    exponent_bits = value.exponent.bitwidth
    mantissa_bits = value.mantissa.bitwidth
    return _Format(
        exponent_bits=exponent_bits,
        mantissa_bits=mantissa_bits,
        bias=(1 << (exponent_bits - 1)) - 1,
        max_exponent_field=(1 << exponent_bits) - 1,
    )


def _result_template(result_type):
    if result_type is None:
        msg = "A result format is required"
        raise pyrtl.PyrtlError(msg)
    if isinstance(result_type, type):
        return result_type(sign=None, exponent=None, mantissa=None)
    return result_type


def _rounding_enable(rounding_mode) -> pyrtl.WireVector:
    """Return a 1-bit wire: 1 selects RNE, 0 selects RTZ."""
    if rounding_mode is None:
        rounding_mode = get_default_rounding_mode()
    if isinstance(rounding_mode, RoundingMode):
        return pyrtl.Const(1 if rounding_mode == RoundingMode.RNE else 0, 1)
    if isinstance(rounding_mode, pyrtl.WireVector):
        if rounding_mode.bitwidth != 1:
            msg = "Dynamic rounding mode must be a 1-bit wire (0=RTZ, 1=RNE)"
            raise pyrtl.PyrtlError(msg)
        return rounding_mode
    msg = f"Unsupported rounding mode {rounding_mode!r}"
    raise pyrtl.PyrtlError(msg)


def _bits_needed(value: int) -> int:
    return max(1, int(value).bit_length() + (1 if value < 0 else 0))


def _negate(value: pyrtl.WireVector) -> pyrtl.WireVector:
    width = value.bitwidth
    inverted = (~value) + pyrtl.Const(1, bitwidth=width)
    return inverted[:width]


def _msb_index(value: pyrtl.WireVector) -> pyrtl.WireVector:
    """Return the index of the most-significant set bit, or zero for zero."""
    index_width = max(1, value.bitwidth.bit_length())
    index = pyrtl.Const(0, bitwidth=index_width)
    for bit in range(value.bitwidth):
        index = pyrtl.select(
            value[bit], pyrtl.Const(bit, bitwidth=index_width), index
        )
    return index


def _decode(value: object) -> _Decoded:
    fmt = _format_of(value)
    all_ones = pyrtl.Const(fmt.max_exponent_field, fmt.exponent_bits)
    zero_exp = value.exponent == 0
    zero_mant = value.mantissa == 0
    is_nan = (value.exponent == all_ones) & ~zero_mant
    is_inf = (value.exponent == all_ones) & zero_mant
    is_zero = zero_exp & zero_mant
    is_subnormal = zero_exp & ~zero_mant
    is_normal = ~(is_nan | is_inf | is_zero | is_subnormal)

    # Encoding bit 0 is the quiet bit in both binary16 and bfloat16.
    quiet = value.mantissa[-1]
    is_signaling_nan = is_nan & ~quiet

    significand = pyrtl.select(
        is_normal,
        pyrtl.concat(pyrtl.Const(1, 1), value.mantissa),
        pyrtl.concat(pyrtl.Const(0, 1), value.mantissa),
    )

    # For a normal value the least-significant bit has weight
    # exponent - bias - mantissa_bits.  A subnormal uses the same quantum with
    # the exponent field treated as one.
    exponent_quantum = pyrtl.select(
        zero_exp,
        pyrtl.Const(1, bitwidth=fmt.exponent_bits),
        value.exponent,
    )

    return _Decoded(
        value=value,
        fmt=fmt,
        significand=significand,
        exponent_quantum=exponent_quantum,
        is_zero=is_zero,
        is_subnormal=is_subnormal,
        is_normal=is_normal,
        is_inf=is_inf,
        is_nan=is_nan,
        is_signaling_nan=is_signaling_nan,
    )


def _exact_fma(
    operand_a: object,
    operand_b: object,
    operand_c: object,
    result_template: object,
    rounding_mode,
    product_significand: pyrtl.WireVector = None,
) -> tuple[object, FloatFMAStatus]:
    decoded_a = _decode(operand_a)
    decoded_b = _decode(operand_b)
    decoded_c = _decode(operand_c)
    fmt_r = _format_of(result_template)

    fmt_a = decoded_a.fmt
    fmt_b = decoded_b.fmt
    fmt_c = decoded_c.fmt
    shifted_a = fmt_a.bias + fmt_a.mantissa_bits
    shifted_b = fmt_b.bias + fmt_b.mantissa_bits
    shifted_c = fmt_c.bias + fmt_c.mantissa_bits

    product_min = 2 - shifted_a - shifted_b
    product_max = (
        fmt_a.max_exponent_field - 1
        + fmt_b.max_exponent_field - 1
        - shifted_a
        - shifted_b
    )
    addend_min = 1 - shifted_c
    addend_max = fmt_c.max_exponent_field - 1 - shifted_c

    base_position = min(product_min, addend_min)
    product_significand_width = (
        fmt_a.mantissa_bits + 1 + fmt_b.mantissa_bits + 1
    )
    addend_significand_width = fmt_c.mantissa_bits + 1
    high_position = max(
        product_max + product_significand_width - 1,
        addend_max + addend_significand_width - 1,
    )
    magnitude_width = high_position - base_position + 3

    if product_significand is None:
        raw_product_significand = (
            decoded_a.significand * decoded_b.significand
        )
    else:
        raw_product_significand = product_significand
    product_significand = raw_product_significand[
        :product_significand_width
    ]
    product_sign = operand_a.sign ^ operand_b.sign
    product_is_inf = (
        (decoded_a.is_inf & ~decoded_b.is_zero)
        | (decoded_b.is_inf & ~decoded_a.is_zero)
    )
    product_is_invalid = (
        (decoded_a.is_inf & decoded_b.is_zero)
        | (decoded_a.is_zero & decoded_b.is_inf)
    )

    shift_width = _bits_needed(
        max(
            product_max + product_significand_width,
            2 * ((1 << max(fmt_a.exponent_bits, fmt_b.exponent_bits)) - 1),
            addend_max + addend_significand_width,
            shifted_a + shifted_b + base_position,
            shifted_c + base_position,
        )
    ) + 1
    product_shift = (
        decoded_a.exponent_quantum.zero_extended(shift_width)
        + decoded_b.exponent_quantum.zero_extended(shift_width)
        - pyrtl.Const(
            shifted_a + shifted_b + base_position, bitwidth=shift_width
        )
    )[:shift_width]
    addend_shift = (
        decoded_c.exponent_quantum.zero_extended(shift_width)
        - pyrtl.Const(shifted_c + base_position, bitwidth=shift_width)
    )[:shift_width]

    product_aligned = pyrtl.shift_left_logical(
        product_significand.zero_extended(magnitude_width), product_shift
    )
    addend_aligned = pyrtl.shift_left_logical(
        decoded_c.significand.zero_extended(magnitude_width), addend_shift
    )

    product_magnitude_term = pyrtl.select(
        product_sign, _negate(product_aligned), product_aligned
    )
    addend_magnitude_term = pyrtl.select(
        operand_c.sign, _negate(addend_aligned), addend_aligned
    )
    exact_sum = pyrtl.signed_add(
        product_magnitude_term, addend_magnitude_term
    )
    sum_is_negative = exact_sum[-1]
    exact_magnitude = pyrtl.select(
        sum_is_negative, _negate(exact_sum), exact_sum
    )

    magnitude_is_zero = exact_magnitude == 0
    product_is_nonzero = product_significand != 0
    addend_is_nonzero = decoded_c.significand != 0

    # Offset all exponent coordinates so comparisons remain unsigned.  The
    # coordinate of the exact result's leading bit is ``4 + msb_index``.
    exponent_offset = -min(
        base_position, fmt_r.minimum_normal_exponent
    ) + 4
    base_coordinate = base_position + exponent_offset
    min_normal_coordinate = fmt_r.minimum_normal_exponent + exponent_offset
    max_normal_coordinate = fmt_r.maximum_normal_exponent + exponent_offset
    coordinate_width = _bits_needed(
        max(
            max_normal_coordinate + 2,
            exponent_offset
            + max(
                (1 << max(fmt_a.exponent_bits, fmt_b.exponent_bits)) - 1,
                1 << fmt_r.exponent_bits,
            )
            + 2,
        )
    )
    msb_index = _msb_index(exact_magnitude)
    msb_coordinate = (
        msb_index.zero_extended(coordinate_width)
        + pyrtl.Const(base_coordinate, bitwidth=coordinate_width)
    )
    below_min_normal = msb_coordinate < pyrtl.Const(
        min_normal_coordinate, bitwidth=coordinate_width
    )
    selected_exponent_coordinate = pyrtl.select(
        below_min_normal,
        pyrtl.Const(min_normal_coordinate, bitwidth=coordinate_width),
        msb_coordinate,
    )

    shift_width = max(
        shift_width,
        coordinate_width + 1,
        _bits_needed(max_normal_coordinate - fmt_r.mantissa_bits + 2),
    )
    quantum_shift = (
        selected_exponent_coordinate.zero_extended(shift_width)
        - pyrtl.Const(
            fmt_r.mantissa_bits + base_coordinate, bitwidth=shift_width
        )
    )[:shift_width]

    quotient_full = pyrtl.shift_right_logical(exact_magnitude, quantum_shift)
    quotient = quotient_full[: fmt_r.mantissa_bits + 2]
    guard_shift = (quantum_shift - pyrtl.Const(1, bitwidth=shift_width))[
        :shift_width
    ]
    guard_aligned = pyrtl.shift_right_logical(exact_magnitude, guard_shift)
    guard = pyrtl.select(
        quantum_shift == 0, pyrtl.Const(0, 1), guard_aligned[0]
    )

    round_shift = (quantum_shift - pyrtl.Const(2, bitwidth=shift_width))[
        :shift_width
    ]
    round_aligned = pyrtl.shift_right_logical(exact_magnitude, round_shift)
    round_bit = pyrtl.select(
        quantum_shift < 2, pyrtl.Const(0, 1), round_aligned[0]
    )

    sticky_amount = (
        pyrtl.Const(exact_magnitude.bitwidth + 1, bitwidth=shift_width)
        - quantum_shift
    )[:shift_width]
    sticky_aligned = pyrtl.shift_left_logical(
        exact_magnitude, sticky_amount
    )
    sticky = pyrtl.select(
        quantum_shift == 0,
        pyrtl.Const(0, 1),
        pyrtl.select(
            quantum_shift >= exact_magnitude.bitwidth,
            exact_magnitude != 0,
            sticky_aligned != 0,
        ),
    )

    use_rne = _rounding_enable(rounding_mode)
    round_up = (
        use_rne & guard & (round_bit | sticky | quotient[0])
    )
    quotient_rounded = (quotient + round_up)[: fmt_r.mantissa_bits + 2]
    quotient_is_zero = quotient_rounded == 0
    inexact_discarded = guard | round_bit | sticky

    subnormal_to_normal = below_min_normal & (
        quotient_rounded >= pyrtl.Const(
            1 << fmt_r.mantissa_bits, bitwidth=fmt_r.mantissa_bits + 2
        )
    )
    result_is_subnormal = (
        below_min_normal & ~quotient_is_zero & ~subnormal_to_normal
    )
    normal_round_carry = quotient_rounded >= pyrtl.Const(
        1 << (fmt_r.mantissa_bits + 1), bitwidth=fmt_r.mantissa_bits + 2
    )
    final_exponent_coordinate = (
        selected_exponent_coordinate + normal_round_carry
    )
    overflow = final_exponent_coordinate > pyrtl.Const(
        max_normal_coordinate, bitwidth=coordinate_width + 1
    )

    exponent_field_width = (
        max(
            coordinate_width + 2,
            _bits_needed(abs(fmt_r.bias - exponent_offset) + 4),
        )
        + 1
    )
    exponent_field_signed = pyrtl.signed_add(
        final_exponent_coordinate.zero_extended(exponent_field_width),
        pyrtl.Const(
            fmt_r.bias - exponent_offset,
            bitwidth=exponent_field_width,
            signed=True,
        ),
    )
    exponent_field_normal = exponent_field_signed[: fmt_r.exponent_bits]
    mantissa_normal = quotient_rounded[: fmt_r.mantissa_bits]

    subnormal_exponent_field = pyrtl.select(
        subnormal_to_normal,
        pyrtl.Const(1, bitwidth=fmt_r.exponent_bits),
        pyrtl.Const(0, bitwidth=fmt_r.exponent_bits),
    )
    subnormal_mantissa = pyrtl.select(
        subnormal_to_normal,
        pyrtl.Const(0, bitwidth=fmt_r.mantissa_bits),
        quotient_rounded[: fmt_r.mantissa_bits],
    )

    any_nan = decoded_a.is_nan | decoded_b.is_nan | decoded_c.is_nan
    any_signaling_nan = (
        decoded_a.is_signaling_nan
        | decoded_b.is_signaling_nan
        | decoded_c.is_signaling_nan
    )
    any_quiet_nan = (
        (decoded_a.is_nan & ~decoded_a.is_signaling_nan)
        | (decoded_b.is_nan & ~decoded_b.is_signaling_nan)
        | (decoded_c.is_nan & ~decoded_c.is_signaling_nan)
    )
    infinite_cancellation = (
        product_is_inf
        & decoded_c.is_inf
        & (product_sign != operand_c.sign)
    )
    invalid = any_signaling_nan | product_is_invalid | infinite_cancellation
    special_nan = any_nan | product_is_invalid | infinite_cancellation
    special_inf = ~special_nan & (product_is_inf | decoded_c.is_inf)

    inf_sign = pyrtl.select(
        product_is_inf, product_sign, operand_c.sign
    )
    finite_cancellation = (
        ~special_nan
        & ~special_inf
        & magnitude_is_zero
        & (product_is_nonzero | addend_is_nonzero)
    )
    exact_zero = ~special_nan & ~special_inf & magnitude_is_zero
    rounded_to_zero = (
        ~special_nan
        & ~special_inf
        & ~magnitude_is_zero
        & quotient_is_zero
    )
    finite_inexact = (
        ~special_nan
        & ~special_inf
        & (inexact_discarded | overflow)
    )
    finite_underflow = (
        ~special_nan
        & ~special_inf
        & ~magnitude_is_zero
        & below_min_normal
        & (inexact_discarded | quotient_is_zero)
    )

    cancellation_is_exact = exact_magnitude == 0
    zero_sign = pyrtl.select(
        cancellation_is_exact,
        pyrtl.select(
            product_is_nonzero | addend_is_nonzero,
            pyrtl.Const(0, 1),
            pyrtl.select(
                product_sign == operand_c.sign,
                product_sign,
                pyrtl.Const(0, 1),
            ),
        ),
        sum_is_negative,
    )

    nan_exponent = pyrtl.Const(
        fmt_r.max_exponent_field, bitwidth=fmt_r.exponent_bits
    )
    nan_mantissa = pyrtl.Const(
        1 << (fmt_r.mantissa_bits - 1), bitwidth=fmt_r.mantissa_bits
    )
    inf_exponent = nan_exponent
    inf_mantissa = pyrtl.Const(0, bitwidth=fmt_r.mantissa_bits)
    overflow_exponent = pyrtl.select(
        use_rne, nan_exponent, pyrtl.Const(
            fmt_r.max_exponent_field - 1, bitwidth=fmt_r.exponent_bits
        )
    )
    overflow_mantissa = pyrtl.select(
        use_rne,
        pyrtl.Const(0, bitwidth=fmt_r.mantissa_bits),
        pyrtl.Const(
            (1 << fmt_r.mantissa_bits) - 1,
            bitwidth=fmt_r.mantissa_bits,
        ),
    )

    result_sign = pyrtl.WireVector(1)
    result_exponent = pyrtl.WireVector(fmt_r.exponent_bits)
    result_mantissa = pyrtl.WireVector(fmt_r.mantissa_bits)
    with pyrtl.conditional_assignment:
        with special_nan:
            result_sign |= 0
            result_exponent |= nan_exponent
            result_mantissa |= nan_mantissa
        with special_inf:
            result_sign |= inf_sign
            result_exponent |= inf_exponent
            result_mantissa |= inf_mantissa
        with overflow:
            result_sign |= sum_is_negative
            result_exponent |= overflow_exponent
            result_mantissa |= overflow_mantissa
        with magnitude_is_zero:
            result_sign |= zero_sign
            result_exponent |= 0
            result_mantissa |= 0
        with quotient_is_zero:
            result_sign |= sum_is_negative
            result_exponent |= 0
            result_mantissa |= 0
        with result_is_subnormal:
            result_sign |= sum_is_negative
            result_exponent |= subnormal_exponent_field
            result_mantissa |= subnormal_mantissa
        with pyrtl.otherwise:
            result_sign |= sum_is_negative
            result_exponent |= exponent_field_normal
            result_mantissa |= mantissa_normal

    result_template.sign <<= result_sign
    result_template.exponent <<= result_exponent
    result_template.mantissa <<= result_mantissa

    status = FloatFMAStatus(
        invalid=invalid,
        divide_by_zero=pyrtl.Const(0, 1),
        overflow=overflow & ~special_nan & ~special_inf,
        underflow=finite_underflow,
        inexact=finite_inexact,
        subnormal=result_is_subnormal,
        zero=(magnitude_is_zero | quotient_is_zero)
        & ~special_nan
        & ~special_inf,
        exact_zero=exact_zero,
        cancellation=finite_cancellation,
        finite_cancellation=finite_cancellation,
        infinite_cancellation=infinite_cancellation,
        rounded_to_zero=rounded_to_zero,
        subnormal_to_normal=subnormal_to_normal,
        is_nan=special_nan,
        is_inf=special_inf,
        quiet_nan=any_quiet_nan,
        signaling_nan=any_signaling_nan,
        sign=result_sign,
        exact=~finite_inexact & ~special_nan & ~special_inf,
    )
    return result_template, status


def _attach_status(result: object, status: FloatFMAStatus) -> object:
    result.status = status
    result.fma_status = status
    return result


def fma(
    operand_a: object,
    operand_b: object,
    operand_c: object,
    result_type=None,
    rounding_mode=None,
    *,
    addend=None,
    return_status: bool = False,
):
    """Return the exactly fused ``operand_a * operand_b + operand_c``.

    Operands may use different supported formats.  ``result_type`` selects the
    output format and defaults to ``operand_c``'s format.  Passing a 1-bit wire
    as ``rounding_mode`` selects RNE when it is one and RTZ when it is zero.

    The returned float carries its status as both ``.status`` and
    ``.fma_status``.  If ``return_status`` is true, ``(result, status)`` is
    returned instead.
    """
    if addend is not None:
        if operand_c is not None:
            msg = "Specify either operand_c or addend, not both"
            raise pyrtl.PyrtlError(msg)
        operand_c = addend
    if operand_c is None:
        msg = "fma requires an addend"
        raise pyrtl.PyrtlError(msg)
    if result_type is None:
        result_type = _float_base_class(operand_c)
    template = _result_template(result_type)
    result, status = _exact_fma(
        operand_a, operand_b, operand_c, template, rounding_mode
    )
    result = _attach_status(result, status)
    if return_status:
        return result, status
    return result


def _fma_from_product(
    product: _ProductTag,
    operand_c: object,
    result_type=None,
    rounding_mode=None,
    *,
    return_status: bool = False,
):
    if result_type is None:
        result_type = _float_base_class(operand_c)
    template = _result_template(result_type)
    result, status = _exact_fma(
        product.operand_a,
        product.operand_b,
        operand_c,
        template,
        rounding_mode,
        product_significand=product.significand,
    )
    _attach_status(result, status)
    if return_status:
        return result, status
    return result


def convert(operand: object, result_type, rounding_mode=None):
    """Convert ``operand`` to ``result_type`` with one exact rounding."""
    source_fmt = _format_of(operand)
    source_class = _float_base_class(operand)
    one = source_class(
        sign=0, exponent=source_fmt.bias, mantissa=0
    )
    zero = source_class(sign=0, exponent=0, mantissa=0)
    return fma(
        operand,
        one,
        zero,
        result_type=result_type,
        rounding_mode=rounding_mode,
    )


def add_is_fma_shape(operand_a: object, operand_b: object) -> tuple:
    """Return ``(product_tag, addend)`` when one operand is a tagged product."""
    tag_a = getattr(operand_a, "_pyrtl_fma_product", None)
    tag_b = getattr(operand_b, "_pyrtl_fma_product", None)
    if tag_a is not None and tag_b is None:
        return tag_a, operand_b
    if tag_b is not None and tag_a is None:
        return tag_b, operand_a
    return None, None
