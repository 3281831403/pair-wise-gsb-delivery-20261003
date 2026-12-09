from __future__ import absolute_import
from __future__ import print_function

import veriloggen.core.vtypes as vtypes


# Rounding modes supported when narrowing a fixed-point value.
# ROUND_EVEN rounds a discarded half toward the nearest even code
# (banker's rounding); ROUND_ZERO always truncates toward zero.
ROUND_EVEN = 'even'
ROUND_ZERO = 'zero'
_DEFAULT_ROUND = ROUND_EVEN


def _is_rtl(value):
    return not isinstance(value, (int, bool, float))


def _resolve_module(node):
    """Find the owning module of an RTL expression, descending into operands."""
    direct = node._get_module() if hasattr(node, '_get_module') else None
    if direct is not None:
        return direct
    for attr in getattr(node, 'attr_names', ()):
        child = getattr(node, attr, None)
        if isinstance(child, vtypes.VeriloggenNode):
            found = _resolve_module(child)
            if found is not None:
                return found
    return None


_tmp_count = 0


def reset():
    global _tmp_count
    _tmp_count = 0


def _tmp_name(prefix='_tmp_fixed'):
    global _tmp_count
    v = _tmp_count
    _tmp_count += 1
    ret = '_'.join([prefix, str(v)])
    return ret


def FixedInput(m, name, width=32, point=0,
               dims=None, signed=True):
    obj = _FixedInput(width=width, dims=dims, signed=signed,
                      name=name, module=m, point=point)
    m.add_object(obj)
    return obj


def FixedOutput(m, name, width=32, point=0,
                dims=None, signed=True):
    obj = _FixedOutput(width=width, dims=dims, signed=signed,
                       name=name, module=m, point=point)
    m.add_object(obj)
    return obj


def FixedOutputReg(m, name, width=32, point=0,
                   dims=None, signed=True, initval=None):
    obj = _FixedOutput(width=width, dims=dims, signed=signed,
                       name=name, module=m, point=point)
    m.add_object(obj)
    obj = _FixedReg(width=width, dims=dims, signed=signed, initval=initval,
                    name=name, module=m, point=point)
    m.add_object(obj)
    return obj


def FixedInout(m, name, width=32, point=0,
               dims=None, signed=True):
    obj = _FixedInout(width=width, dims=dims, signed=signed,
                      name=name, module=m, point=point)
    m.add_object(obj)
    return obj


def FixedReg(m, name, width=32, point=0,
             dims=None, signed=True, initval=None):
    obj = _FixedReg(width=width, dims=dims, signed=signed, initval=initval,
                    name=name, module=m, point=point)
    m.add_object(obj)
    return obj


def FixedWire(m, name, width=32, point=0,
              dims=None, signed=True):
    obj = _FixedWire(width=width, dims=dims, signed=signed,
                     name=name, module=m, point=point)
    m.add_object(obj)
    return obj


def FixedTmpReg(m, width=32, point=0, dims=None, signed=True, initval=None):
    name = _tmp_name()
    return FixedReg(m, name, width, point, dims, signed, initval)


def FixedTmpWire(m, width=32, point=0, dims=None, signed=True):
    name = _tmp_name()
    return FixedWire(m, name, width, point, dims, signed)


def FixedConst(value, point=0, signed=True, raw=False):
    obj = _FixedInt(value, point=point, raw=raw, signed=signed)
    return obj


def reinterpret_cast_to_fixed(value, point, signed=True):
    m = value._get_module()
    width = vtypes.get_width(value)
    v = FixedTmpWire(m, width=width, point=point, signed=signed)
    v.assign_raw(value)
    return v


def to_fixed(value, point):
    if point < 0:
        return _to_fixed_neg_point(value, point)

    if point == 0:
        return value

    if isinstance(value, (int, bool, float)) and isinstance(point, int):
        mag = 2 ** point
        return int(value * mag)

    if isinstance(value, (int, bool)):
        mag = vtypes.Int(2) ** point
        return vtypes.Int(value) * mag

    if isinstance(value, float):
        mag = vtypes.Int(2) ** point
        return vtypes.Float(value) * mag

    signed = vtypes.get_signed(value)
    return shift_left(value, point, signed)


def _to_fixed_neg_point(value, point):
    point = -point

    if isinstance(value, (int, bool, float)) and isinstance(point, int):
        mag = 2 ** point
        return int(value / mag)

    if isinstance(value, (int, bool)):
        return vtypes.Int(value) >> point

    if isinstance(value, float):
        mag = vtypes.Int(2) ** point
        return vtypes.Float(value) / mag

    signed = vtypes.get_signed(value)
    return shift_right(value, point, signed)


def fixed_to_int(value, point):
    if point < 0:
        return _fixed_to_int_neg_point(value, point)

    if point == 0:
        return value

    if isinstance(value, (int, bool, float)) and isinstance(point, int):
        mag = 2 ** point
        return value // mag

    if isinstance(value, (int, bool, float)):
        mag = vtypes.Int(2) ** point
        return vtypes.Int(value) // mag

    signed = vtypes.get_signed(value)
    return shift_right(value, point, signed)


def _fixed_to_int_reg_point(value, point):
    point = -point

    if isinstance(value, (int, bool, float)) and isinstance(point, int):
        mag = 2 ** point
        return value * mag

    if isinstance(value, (int, bool, float)):
        mag = vtypes.Int(2) ** point
        return vtypes.Int(value) * mag

    signed = vtypes.get_signed(value)
    return shift_left(value, point, signed)


def fixed_to_int_low(value, point):
    if point < 0:
        return 0

    if point == 0:
        return 0

    if isinstance(value, (int, bool, float)) and isinstance(point, int):
        mag = 2 ** point
        return int(value % mag)

    return vtypes.And(value, vtypes.Repeat(vtypes.Int(1, 1), point))


def fixed_to_real(value, point):
    if point < 0:
        return vtypes.SystemTask('itor', fixed_to_int(value, point))

    if point == 0:
        return vtypes.SystemTask('itor', value)

    if isinstance(value, float):
        raise TypeError("value is already float.")

    if isinstance(value, (int, bool)) and isinstance(point, int):
        mag = 2 ** point
        return float(value) / mag

    signed = vtypes.get_signed(value)

    width = vtypes.get_width(value)
    msb = (value[width - 1] if isinstance(value, vtypes._Variable) else
           (value >> (width - 1)) & 0x1)

    v0 = (vtypes.SystemTask('itor', fixed_to_int(value, point)) +
          vtypes.SystemTask('itor', fixed_to_int_low(value, point)) /
          vtypes.SystemTask('itor', vtypes.Int(2) ** point))

    nv = vtypes.Unot(value) + 1
    v1 = ((vtypes.SystemTask('itor', fixed_to_int(nv, point)) +
           vtypes.SystemTask('itor', fixed_to_int_low(nv, point)) /
           vtypes.SystemTask('itor', vtypes.Int(2) ** point))) * vtypes.SystemTask('itor', -1)

    return vtypes.Mux(signed and msb == 0, v0, v1)


def to_signed(value):
    if isinstance(value, int):
        return vtypes.Int(value, signed=True)
    if isinstance(value, vtypes.Int):
        return vtypes.Int(value.value, signed=True)
    if vtypes.get_signed(value):
        return value
    data = vtypes.SystemTask('signed', value)
    point = value.point if hasattr(value, 'point') else 0
    return _FixedSkipUnaryOperator(data, point, True)


def adjust(left, right, lpoint, rpoint, signed=True):
    diff_lpoint = 0 if rpoint < lpoint else rpoint - lpoint
    diff_rpoint = 0 if lpoint < rpoint else lpoint - rpoint
    ldata = left if diff_lpoint == 0 else shift_left(left, diff_lpoint, signed)
    rdata = right if diff_rpoint == 0 else shift_left(right, diff_rpoint, signed)
    _ldata = to_signed(ldata) if signed and diff_lpoint != 0 else ldata
    _rdata = to_signed(rdata) if signed and diff_rpoint != 0 else rdata
    return _ldata, _rdata


class FixedConvert(object):
    """Result of a fixed-point requantization.

    ``value`` is the code that can be driven onto the destination, while the
    sideband flags describe the category of this conversion so a downstream
    consumer can tell exact, rounded and saturated samples apart.  The flags
    are mutually exclusive:

    * ``exact``     - no information was discarded and no clipping happened;
    * ``rounded``   - discarded bits carried information but the rounded value
                      still fits the destination range;
    * ``saturated`` - the rounded value was outside the destination range and
                      had to be clipped to the positive/negative endpoint.

    The object delegates ordinary expression access to its underlying
    ``value``, so existing call sites that only consume the converted code
    keep working unchanged.
    """

    def __init__(self, value, exact, rounded, saturated):
        self.value = value
        self.exact = exact
        self.rounded = rounded
        self.saturated = saturated

    @property
    def precision_lost(self):
        return vtypes.Ors(self.rounded, self.saturated)

    def get_width(self):
        return vtypes.get_width(self.value)

    def get_signed(self):
        return vtypes.get_signed(self.value)

    def __getattr__(self, name):
        return getattr(self.value, name)


def _convert_int(raw, diff, out_width, signed, round_mode):
    """Pure-python requantization used for constants and simulation models."""
    if diff <= 0:
        rounded = raw << (-diff)
        precision_lost = False
    elif signed:
        negative = raw < 0
        magnitude = -raw if negative else raw
        mainpart = magnitude >> diff
        fragment = magnitude & ((1 << diff) - 1)
        half = 1 << (diff - 1)
        precision_lost = fragment != 0
        if (round_mode == ROUND_EVEN and
                (fragment > half or (fragment == half and (mainpart & 1)))):
            mainpart += 1
        rounded = -mainpart if negative else mainpart
    else:
        mainpart = raw >> diff
        fragment = raw & ((1 << diff) - 1)
        half = 1 << (diff - 1)
        precision_lost = fragment != 0
        if (round_mode == ROUND_EVEN and
                (fragment > half or (fragment == half and (mainpart & 1)))):
            mainpart += 1
        rounded = mainpart

    if signed:
        minimum = -(1 << (out_width - 1))
        maximum = (1 << (out_width - 1)) - 1
    else:
        minimum = 0
        maximum = (1 << out_width) - 1

    saturated = rounded < minimum or rounded > maximum
    value = max(minimum, min(maximum, rounded))
    exact = (not precision_lost) and (not saturated)
    return value, exact, precision_lost and not saturated, saturated


def _convert_rtl(module, raw, width, diff, out_width, signed, round_mode):
    """Synthesizable requantization sharing each wide subexpression once."""
    # Normalize the source into a plain code of known width so that internal
    # arithmetic never inherits fixed-point binary-point adjustments.
    src = module.TmpWire(width, signed=signed, prefix='fixed_src')
    src_code = vtypes.Signed(raw) if signed else raw
    module.Assign(vtypes.Subst(src, src_code))

    if diff <= 0:
        # Widening or keeping the binary point: no bits are discarded.
        grow = -diff
        rounded_width = width + grow
        rounded = module.TmpWire(rounded_width, signed=signed,
                                 prefix='fixed_round')
        if grow:
            extended = module.TmpWire(rounded_width, signed=signed,
                                      prefix='fixed_ext')
            extended.assign(vtypes.Signed(src) if signed else src)
            rounded.assign(vtypes.Sll(extended, grow))
        else:
            rounded.assign(src)
        precision_lost = vtypes.Int(0, 1)
    else:
        if signed:
            sign = module.TmpWire(1, prefix='fixed_sign')
            sign.assign(vtypes.LessThan(src, vtypes.Int(0, signed=True)))
            magnitude = module.TmpWire(width, signed=True,
                                       prefix='fixed_mag')
            magnitude.assign(vtypes.Mux(
                sign,
                vtypes.Plus(vtypes.Unot(src),
                            vtypes.Int(1, signed=True)),
                src))
        else:
            sign = vtypes.Int(0, 1)
            magnitude = module.TmpWire(width, signed=False,
                                       prefix='fixed_mag')
            magnitude.assign(src)

        mainpart = module.TmpWire(width, signed=signed, prefix='fixed_main')
        mainpart.assign(vtypes.Sra(magnitude, diff) if signed
                        else vtypes.Srl(magnitude, diff))

        fragment = module.TmpWire(diff, signed=False, prefix='fixed_frag')
        fragment.assign(vtypes.And(
            magnitude, vtypes.Repeat(vtypes.Int(1, 1), diff)))

        precision_lost = module.TmpWire(1, prefix='fixed_lost')
        precision_lost.assign(vtypes.NotEq(fragment, vtypes.Int(0, diff)))

        half = 1 << (diff - 1)
        if round_mode == ROUND_EVEN:
            lsb = module.TmpWire(1, prefix='fixed_lsb')
            lsb.assign(vtypes.And(mainpart, vtypes.Int(1, 1)))
            round_up = module.TmpWire(1, prefix='fixed_up')
            round_up.assign(vtypes.Ors(
                vtypes.GreaterThan(fragment, vtypes.Int(half, diff)),
                vtypes.Ands(vtypes.Eq(fragment, vtypes.Int(half, diff)),
                            lsb)))
        else:
            round_up = vtypes.Int(0, 1)

        rounded_mag = module.TmpWire(width, signed=signed,
                                     prefix='fixed_rmag')
        rounded_mag.assign(vtypes.Plus(
            mainpart,
            vtypes.Mux(round_up, vtypes.Int(1, 1), vtypes.Int(0, 1))))

        rounded = module.TmpWire(width, signed=signed, prefix='fixed_round')
        if signed:
            rounded.assign(vtypes.Mux(
                sign,
                vtypes.Plus(vtypes.Unot(rounded_mag),
                            vtypes.Int(1, signed=True)),
                rounded_mag))
        else:
            rounded.assign(rounded_mag)

    if signed:
        minimum = -(1 << (out_width - 1))
        maximum = (1 << (out_width - 1)) - 1
        below = vtypes.LessThan(rounded, vtypes.Int(minimum, signed=True))
        above = vtypes.GreaterThan(rounded, vtypes.Int(maximum, signed=True))
        clipped = vtypes.Mux(
            below, vtypes.Int(minimum, out_width, signed=True),
            vtypes.Mux(above, vtypes.Int(maximum, out_width, signed=True),
                       rounded))
    else:
        minimum = 0
        maximum = (1 << out_width) - 1
        below = vtypes.Int(0, 1)
        above = vtypes.GreaterThan(rounded, vtypes.Int(maximum, out_width))
        clipped = vtypes.Mux(above, vtypes.Int(maximum, out_width), rounded)

    saturated = module.TmpWire(1, prefix='fixed_sat')
    saturated.assign(vtypes.Ors(below, above))

    value = module.TmpWire(out_width, signed=signed, prefix='fixed_out')
    value.assign(clipped)

    exact = module.TmpWire(1, prefix='fixed_exact')
    exact.assign(vtypes.Ands(vtypes.Not(precision_lost),
                             vtypes.Not(saturated)))
    rounded_flag = module.TmpWire(1, prefix='fixed_roundflag')
    rounded_flag.assign(vtypes.Ands(precision_lost, vtypes.Not(saturated)))

    return FixedConvert(value, exact, rounded_flag, saturated)


def requantize(value, point, width=None, round_mode=_DEFAULT_ROUND):
    """Convert ``value`` onto a fixed-point destination.

    ``point`` is the destination binary-point position and ``width`` its bit
    width.  When ``width`` is omitted the source width is reused, which keeps
    historical callers that only realign the binary point working unchanged.
    Returns a :class:`FixedConvert` carrying the converted value plus exact,
    rounded and saturated sideband flags that stay associated with this
    request even when several conversions are composed.
    """
    signed = vtypes.get_signed(value)
    if isinstance(value, _FixedBase):
        src_point = value.point
    else:
        src_point = 0

    diff = src_point - point
    src_width = vtypes.get_width(value)
    out_width = width if width is not None else src_width

    # An exact, in-range conversion that neither shifts the binary point nor
    # clips the width hands the original node back untouched, preserving its
    # type information (for example fixed-point constants) for downstream
    # optimization and rendering.  A width change still needs saturation even
    # when the binary point stays in place.
    if diff == 0 and out_width == src_width:
        exact = vtypes.Int(1, 1) if _is_rtl(value) else True
        rounded = vtypes.Int(0, 1) if _is_rtl(value) else False
        saturated = vtypes.Int(0, 1) if _is_rtl(value) else False
        return FixedConvert(value, exact, rounded, saturated)

    if isinstance(value, (int, bool, float)):
        result = _convert_int(int(value), diff, out_width, signed, round_mode)
        return FixedConvert(*result)

    # Fixed-point and plain integer constants are resolved at construction
    # time through the pure-python model.  The converted code is wrapped in a
    # typed Int to keep signed width rendering consistent with the source.
    if isinstance(value, (_FixedConstant, vtypes.Int, vtypes.Float)):
        converted, exact, rounded, saturated = _convert_int(
            int(value.value), diff, out_width, signed, round_mode)
        typed = vtypes.Int(converted, width=out_width, signed=signed)
        return FixedConvert(typed, exact, rounded, saturated)

    module = _resolve_module(value)
    if module is None:
        raise ValueError(
            "cannot resolve the owning module of the fixed-point value")
    return _convert_rtl(module, value, src_width, diff, out_width,
                        signed, round_mode)


def write_adjust(value, point):
    return requantize(value, point).value


def shift_left(value, size, signed=True):
    if isinstance(value, vtypes.Int):
        value = value.value

    if isinstance(value, vtypes.Float):
        value = value.value

    if isinstance(value, int) and isinstance(size, int):
        return value << size

    if isinstance(value, bool) and isinstance(size, int):
        return value << size

    if isinstance(value, float) and isinstance(size, int):
        return value * (2 ** size)

    return vtypes.Sll(value, size)


def shift_right(value, size, signed=True):
    if isinstance(value, vtypes.Int):
        value = value.value

    if isinstance(value, vtypes.Float):
        value = value.value

    if isinstance(value, int) and isinstance(size, int):
        return value >> size

    if isinstance(value, bool) and isinstance(size, int):
        return value >> size

    if isinstance(value, float) and isinstance(size, int):
        return value / (2 ** size)

    if signed:
        return vtypes.Sra(value, size)

    return vtypes.Srl(value, size)


def _max_mux(a, b):
    return vtypes.Mux(a > b, a, b)


def _min_mux(a, b):
    return vtypes.Mux(a < b, a, b)


class _FixedBase(object):
    ast_name = None

    @property
    def int_part(self):
        return vtypes.Sra(self, self.point)

    @property
    def dec_part(self):
        mask = vtypes.Mux(self.point == 0, 0, vtypes.Repeat(
            vtypes.Int(1, width=1), self.point))
        return self & mask

    def to_int(self):
        return self.int_part

    def _adjust(self, value):
        return requantize(value, self.point, width=self.width).value

    @property
    def raw(self):
        width = self.width if self.width is not None else 1
        return self[0:width]

    def __lt__(self, r):
        return _FixedLessThan(self, r)

    def __le__(self, r):
        return _FixedLessEq(self, r)

    def __eq__(self, r):
        return _FixedEq(self, r)

    def __ne__(self, r):
        return _FixedNotEq(self, r)

    def __ge__(self, r):
        return _FixedGreaterEq(self, r)

    def __gt__(self, r):
        return _FixedGreaterThan(self, r)

    def __add__(self, r):
        return _FixedPlus(self, r)

    def __sub__(self, r):
        return _FixedMinus(self, r)

    def __mul__(self, r):
        return _FixedTimes(self, r)

    def __div__(self, r):
        return _FixedDivide(self, r)

    def __truediv__(self, r):
        return _FixedDivide(self, r)

    def __lshift__(self, r):
        return _FixedSll(self, r)

    def __rshift__(self, r):
        return _FixedSra(self, r)

    def __neg__(self):
        return _FixedUminus(self)

    def __pos__(self):
        return _FixedUplus(self)


class _FixedVariable(_FixedBase, vtypes._Variable):
    ast_name = None
    __hash__ = vtypes._Variable.__hash__
    no_write_check = True

    def __init__(self, width=1, dims=None, signed=True, value=None, initval=None, name=None,
                 module=None, point=0):
        self.point = point
        if initval is not None and not isinstance(initval, _FixedConstant):
            initval = to_fixed(initval, point)
        vtypes._Variable.__init__(self, width, dims, signed, value, initval, name,
                                  module=module)

    def write(self, value, blk=False, ldelay=None, rdelay=None):
        v = self._adjust(value)
        return vtypes._Variable.write(self, v, blk=blk, ldelay=ldelay, rdelay=rdelay)

    def write_raw(self, value, blk=False, ldelay=None, rdelay=None):
        return vtypes._Variable.write(self, value, blk=blk, ldelay=ldelay, rdelay=rdelay)

    def assign(self, value):
        v = self._adjust(value)
        return vtypes._Variable.assign(self, v)

    def assign_raw(self, value):
        if self.module is None:
            raise ValueError(
                "Variable '%s' has no parent module information" % self.name)
        return self.module.Assign(self.write_raw(value))

    def connect(self, value):
        v = self._adjust(value)
        return vtypes._Variable.connect(self, v)


class _FixedInput(_FixedVariable, vtypes.Input):
    ast_name = 'Input'


class _FixedOutput(_FixedVariable, vtypes.Output):
    ast_name = 'Output'


class _FixedInout(_FixedVariable, vtypes.Inout):
    ast_name = 'Inout'


class _FixedReg(_FixedVariable, vtypes.Reg):
    ast_name = 'Reg'


class _FixedWire(_FixedVariable, vtypes.Wire):
    ast_name = 'Wire'


class _FixedBinaryOperator(_FixedBase, vtypes._BinaryOperator):
    ast_name = None
    overwrite_signed = False
    __hash__ = vtypes._BinaryOperator.__hash__

    def init(self, left, right):
        lpoint = left.point if isinstance(left, _FixedBase) else 0
        rpoint = right.point if isinstance(right, _FixedBase) else 0
        lsigned = vtypes.get_signed(left)
        rsigned = vtypes.get_signed(right)
        point = _max_mux(lpoint, rpoint)
        signed = lsigned and rsigned if not self.overwrite_signed else False
        ldata, rdata = adjust(left, right, lpoint, rpoint, signed)
        self.point = point
        return ldata, rdata


class _FixedBinaryShiftOperator(_FixedBinaryOperator):

    def init(self, left, right):
        lpoint = left.point if isinstance(left, _FixedBase) else 0
        rpoint = right.point if isinstance(right, _FixedBase) else 0
        if rpoint != 0:
            raise TypeError("shift amount must be int")
        point = lpoint
        ldata, rdata = left, right
        self.point = point
        return ldata, rdata


class _FixedUnaryOperator(_FixedBase, vtypes._UnaryOperator):
    ast_name = None
    __hash__ = vtypes._UnaryOperator.__hash__

    def __init__(self, right):
        vtypes._UnaryOperator.__init__(self, right)
        self.point = right.point if isinstance(right, _FixedBase) else 0


class _FixedSkipUnaryOperator(_FixedUnaryOperator, vtypes._SkipUnaryOperator):
    ast_name = '_SkipUnaryOperator'

    def __init__(self, right, point=None, signed=None):
        vtypes._SkipUnaryOperator.__init__(self, right)
        self.point = point if point is not None else 0
        self.signed = signed if signed is not None else True


class _FixedTimes(_FixedSkipUnaryOperator):
    ast_name = '_SkipUnaryOperator'
    overwrite_signed = False

    def __init__(self, left, right):
        lpoint = left.point if isinstance(left, _FixedBase) else 0
        rpoint = right.point if isinstance(right, _FixedBase) else 0
        lsigned = vtypes.get_signed(left)
        rsigned = vtypes.get_signed(right)
        point = _min_mux(_max_mux(lpoint, rpoint), lpoint + rpoint)
        signed = lsigned and rsigned if not self.overwrite_signed else False
        ldata = to_signed(left) if signed else left
        rdata = to_signed(right) if signed else right
        shift_size = lpoint + rpoint - point
        data = vtypes.Times(ldata, rdata)
        if signed:
            data = vtypes.Sra(data, shift_size)
        else:
            data = vtypes.Srl(data, shift_size)
        _FixedSkipUnaryOperator.__init__(self, data, point, signed)


class _FixedDivide(_FixedSkipUnaryOperator):
    ast_name = '_SkipUnaryOperator'
    overwrite_signed = False

    def __init__(self, left, right):
        lpoint = left.point if isinstance(left, _FixedBase) else 0
        rpoint = right.point if isinstance(right, _FixedBase) else 0
        lsigned = vtypes.get_signed(left)
        rsigned = vtypes.get_signed(right)
        point = _max_mux(lpoint, rpoint)
        signed = lsigned and rsigned if not self.overwrite_signed else False
        lwidth = vtypes.get_width(left)
        rwidth = vtypes.get_width(right)

        if lpoint <= rpoint:
            ldata, rdata = adjust(left, right, lpoint, rpoint, signed)
            shift_size = point
        else:
            ldata = left
            rdata = right
            shift_size = point - (lpoint - rpoint)

        try:
            lmsb = ldata[lwidth - 1]
        except:
            lmsb = (ldata >> (lwidth - 1) & vtypes.Int(1, 1, base=2))

        try:
            rmsb = rdata[rwidth - 1]
        except:
            rmsb = (rdata >> (rwidth - 1) & vtypes.Int(1, 1, base=2))

        abs_ldata = (ldata if not lsigned else
                     vtypes.Mux(vtypes.Ulnot(lmsb), ldata, vtypes.Unot(ldata) + 1))
        abs_rdata = (rdata if not rsigned else
                     vtypes.Mux(vtypes.Ulnot(rmsb), rdata, vtypes.Unot(rdata) + 1))
        abs_data = vtypes.Divide(abs_ldata, abs_rdata)
        data = (abs_data if not signed else
                vtypes.Mux(vtypes.Eq(lmsb, rmsb),
                           abs_data, vtypes.Unot(abs_data) + 1))

        if shift_size > 0:
            data = vtypes.Sll(data, shift_size)

        _FixedSkipUnaryOperator.__init__(self, data, point, signed)


class _FixedPlus(_FixedBinaryOperator, vtypes.Plus):
    ast_name = 'Plus'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.Plus.__init__(self, left, right)


class _FixedMinus(_FixedBinaryOperator, vtypes.Minus):
    ast_name = 'Minus'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.Minus.__init__(self, left, right)


class _FixedSll(_FixedBinaryShiftOperator, vtypes.Sll):
    ast_name = 'Sll'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.Sll.__init__(self, left, right)


class _FixedSrl(_FixedBinaryShiftOperator, vtypes.Srl):
    ast_name = 'Srl'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.Srl.__init__(self, left, right)


class _FixedSra(_FixedBinaryShiftOperator, vtypes.Sra):
    ast_name = 'Sra'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.Sra.__init__(self, left, right)


class _FixedLessThan(_FixedBinaryOperator, vtypes.LessThan):
    ast_name = 'LessThan'
    overwrite_signed = True

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.LessThan.__init__(self, left, right)


class _FixedGreaterThan(_FixedBinaryOperator, vtypes.GreaterThan):
    ast_name = 'GreaterThan'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.GreaterThan.__init__(self, left, right)


class _FixedLessEq(_FixedBinaryOperator, vtypes.LessEq):
    ast_name = 'LessEq'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.LessEq.__init__(self, left, right)


class _FixedGreaterEq(_FixedBinaryOperator, vtypes.GreaterEq):
    ast_name = 'GreaterEq'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.GreaterEq.__init__(self, left, right)


class _FixedEq(_FixedBinaryOperator, vtypes.Eq):
    ast_name = 'Eq'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.Eq.__init__(self, left, right)


class _FixedNotEq(_FixedBinaryOperator, vtypes.NotEq):
    ast_name = 'NotEq'

    def __init__(self, left, right):
        left, right = self.init(left, right)
        vtypes.NotEq.__init__(self, left, right)


class _FixedUplus(_FixedUnaryOperator, vtypes.Uplus):
    ast_name = 'Uplus'
    pass


class _FixedUminus(_FixedUnaryOperator, vtypes.Uminus):
    ast_name = 'Uminus'
    pass


class _FixedConstant(_FixedBase):

    def __init__(self, orig_value=None):
        self.orig_value = orig_value


class _FixedInt(_FixedConstant, vtypes.Int):
    ast_name = 'Int'
    __hash__ = vtypes.Int.__hash__

    def __init__(self, value, width=None, base=None, point=0, signed=True, raw=False):
        value = value if raw else to_fixed(value, point)
        _FixedConstant.__init__(self, None)
        vtypes.Int.__init__(self, value, width, base, signed)
        self.point = point

    @property
    def raw(self):
        return vtypes.Int(self.value, self.width, self.base, self.signed)
