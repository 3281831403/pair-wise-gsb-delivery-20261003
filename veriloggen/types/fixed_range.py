from __future__ import absolute_import
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union


DEFAULT_ROUNDING = "ROUND_HALF_UP"


class RoundingMode(str, enum.Enum):
    ROUND_DOWN = "ROUND_DOWN"
    ROUND_FLOOR = "ROUND_FLOOR"
    ROUND_UP = "ROUND_UP"
    ROUND_HALF_UP = "ROUND_HALF_UP"
    ROUND_HALF_DOWN = "ROUND_HALF_DOWN"
    ROUND_HALF_EVEN = "ROUND_HALF_EVEN"
    ROUND_CEILING = "ROUND_CEILING"

    TRUNCATE = "ROUND_DOWN"
    NEAREST = "ROUND_HALF_UP"
    HALF_UP = "ROUND_HALF_UP"
    HALF_EVEN = "ROUND_HALF_EVEN"


ROUND_DOWN = RoundingMode.ROUND_DOWN
ROUND_FLOOR = RoundingMode.ROUND_FLOOR
ROUND_UP = RoundingMode.ROUND_UP
ROUND_HALF_UP = RoundingMode.ROUND_HALF_UP
ROUND_HALF_DOWN = RoundingMode.ROUND_HALF_DOWN
ROUND_HALF_EVEN = RoundingMode.ROUND_HALF_EVEN
ROUND_CEILING = RoundingMode.ROUND_CEILING
TRUNCATE = ROUND_DOWN


class ConversionStatus(str, enum.Enum):
    ACCEPTED = "accepted"
    COMPLETED = "completed"
    EXACT = "exact"
    ROUNDED = "rounded"
    PRECISION_LOSS = "precision_loss"
    SATURATED = "saturated"
    SATURATED_POSITIVE = "saturated_positive"
    SATURATED_NEGATIVE = "saturated_negative"


class StatusFlags(enum.IntFlag):
    ACCEPTED = 1
    COMPLETED = 2
    EXACT = 4
    ROUNDED = 8
    PRECISION_LOSS = 16
    SATURATED = 32
    OVERFLOW = 64
    UNDERFLOW = 128
    SATURATED_POSITIVE = 256
    SATURATED_NEGATIVE = 512


_ROUNDING_ALIASES = {
    "truncate": RoundingMode.ROUND_DOWN,
    "trunc": RoundingMode.ROUND_DOWN,
    "toward_zero": RoundingMode.ROUND_DOWN,
    "down": RoundingMode.ROUND_DOWN,
    "floor": RoundingMode.ROUND_FLOOR,
    "toward_negative_infinity": RoundingMode.ROUND_FLOOR,
    "up": RoundingMode.ROUND_UP,
    "away_from_zero": RoundingMode.ROUND_UP,
    "ceiling": RoundingMode.ROUND_CEILING,
    "ceil": RoundingMode.ROUND_CEILING,
    "half_up": RoundingMode.ROUND_HALF_UP,
    "halfup": RoundingMode.ROUND_HALF_UP,
    "round_half_up": RoundingMode.ROUND_HALF_UP,
    "half_down": RoundingMode.ROUND_HALF_DOWN,
    "halfdown": RoundingMode.ROUND_HALF_DOWN,
    "round_half_down": RoundingMode.ROUND_HALF_DOWN,
    "half_even": RoundingMode.ROUND_HALF_EVEN,
    "halfeven": RoundingMode.ROUND_HALF_EVEN,
    "bankers": RoundingMode.ROUND_HALF_EVEN,
    "round_half_even": RoundingMode.ROUND_HALF_EVEN,
    "nearest": RoundingMode.ROUND_HALF_UP,
    "round": RoundingMode.ROUND_HALF_UP,
}


def normalize_rounding(rounding: Any = None) -> Union[RoundingMode, Callable[..., int]]:
    if rounding is None:
        return RoundingMode(DEFAULT_ROUNDING)
    if isinstance(rounding, RoundingMode):
        return rounding
    if callable(rounding):
        return rounding
    if isinstance(rounding, Decimal):
        rounding = str(rounding)
    if isinstance(rounding, str):
        text = rounding.strip().lower()
        if text in _ROUNDING_ALIASES:
            return _ROUNDING_ALIASES[text]
        if text in RoundingMode._value2member_map_:
            return RoundingMode(text)
        normalized = text.replace("-", "_")
        if normalized in RoundingMode._value2member_map_:
            return RoundingMode(normalized)
        if normalized in _ROUNDING_ALIASES:
            return _ROUNDING_ALIASES[normalized]
    raise ValueError("Unsupported rounding mode: %r" % (rounding,))


@dataclass(frozen=True)
class FixedFormat:
    width: int = 32
    point: int = 0
    signed: bool = True
    name: str = ""
    range_min: Optional[Union[int, Fraction, str]] = None
    range_max: Optional[Union[int, Fraction, str]] = None

    def __post_init__(self) -> None:
        if isinstance(self.width, bool) or not isinstance(self.width, int):
            raise TypeError("width must be an integer")
        if self.width <= 0:
            raise ValueError("width must be positive")
        if isinstance(self.point, bool) or not isinstance(self.point, int):
            raise TypeError("point must be an integer")

    @property
    def step(self) -> Fraction:
        return Fraction(1) / (Fraction(2) ** self.point)

    @property
    def lsb(self) -> Fraction:
        return self.step

    @property
    def raw_min(self) -> int:
        return -(1 << (self.width - 1)) if self.signed else 0

    @property
    def raw_max(self) -> int:
        return (1 << (self.width - 1)) - 1 if self.signed else (1 << self.width) - 1

    @property
    def natural_minimum(self) -> Fraction:
        return Fraction(self.raw_min) * self.step

    @property
    def natural_maximum(self) -> Fraction:
        return Fraction(self.raw_max) * self.step

    @property
    def minimum(self) -> Fraction:
        if self.range_min is None:
            return self.natural_minimum
        return _as_fraction(self.range_min)

    @property
    def maximum(self) -> Fraction:
        if self.range_max is None:
            return self.natural_maximum
        return _as_fraction(self.range_max)

    def raw_to_value(self, raw: int) -> Fraction:
        return Fraction(int(raw)) * self.step

    def value_to_coordinate(self, value: Union[int, Fraction, Decimal, float]) -> Fraction:
        return _as_fraction(value) / self.step

    def with_name(self, name: str) -> "FixedFormat":
        return FixedFormat(self.width, self.point, self.signed, name,
                           self.range_min, self.range_max)


FixedRange = FixedFormat
FixedPointFormat = FixedFormat


@dataclass(frozen=True)
class FixedScale:
    width: int
    step: Union[int, Fraction, str] = 1
    signed: bool = True
    offset: Union[int, Fraction, str] = 0
    name: str = ""

    def __post_init__(self) -> None:
        if self.width <= 0:
            raise ValueError("width must be positive")
        object.__setattr__(self, "step", _as_fraction(self.step))
        object.__setattr__(self, "offset", _as_fraction(self.offset))

    @property
    def raw_min(self) -> int:
        return -(1 << (self.width - 1)) if self.signed else 0

    @property
    def raw_max(self) -> int:
        return (1 << (self.width - 1)) - 1 if self.signed else (1 << self.width) - 1

    @property
    def minimum(self) -> Fraction:
        return self.offset + Fraction(self.raw_min) * self.step

    @property
    def maximum(self) -> Fraction:
        return self.offset + Fraction(self.raw_max) * self.step

    def raw_to_value(self, raw: int) -> Fraction:
        return self.offset + Fraction(int(raw)) * self.step

    def value_to_coordinate(self, value: Any) -> Fraction:
        return (_as_fraction(value) - self.offset) / self.step


FormatLike = Union[FixedFormat, FixedScale]


def _as_fraction(value: Any) -> Fraction:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, Decimal):
        return Fraction(value)
    if isinstance(value, bool):
        return Fraction(int(value))
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(value)
    if isinstance(value, str):
        return Fraction(value.strip())
    if hasattr(value, "as_fraction"):
        return _as_fraction(value.as_fraction())
    raise TypeError("Cannot convert %r to an exact rational value" % (value,))


def _round_coordinate(coordinate: Fraction, rounding: Any) -> int:
    mode = normalize_rounding(rounding)
    if callable(mode) and not isinstance(mode, RoundingMode):
        result = mode(coordinate)
        if isinstance(result, Fraction):
            if result.denominator != 1:
                raise ValueError("custom rounding must return an integer raw coordinate")
            return result.numerator
        return int(result)

    numerator = coordinate.numerator
    denominator = coordinate.denominator
    floor_value = numerator // denominator
    remainder = numerator - floor_value * denominator
    remainder_twice = 2 * remainder

    if mode is RoundingMode.ROUND_DOWN:
        return floor_value if numerator >= 0 else -((-numerator) // denominator)
    if mode is RoundingMode.ROUND_FLOOR:
        return floor_value
    if mode is RoundingMode.ROUND_CEILING:
        return floor_value + (1 if remainder else 0)
    if mode is RoundingMode.ROUND_UP:
        if numerator >= 0:
            return (numerator + denominator - 1) // denominator
        return -((-numerator + denominator - 1) // denominator)
    if mode is RoundingMode.ROUND_HALF_UP:
        if remainder_twice < denominator:
            return floor_value
        if remainder_twice > denominator:
            return floor_value + 1
        return floor_value + 1 if numerator >= 0 else floor_value
    if mode is RoundingMode.ROUND_HALF_DOWN:
        if remainder_twice < denominator:
            return floor_value
        if remainder_twice > denominator:
            return floor_value + 1
        return floor_value if numerator >= 0 else floor_value + 1
    if mode is RoundingMode.ROUND_HALF_EVEN:
        if remainder_twice < denominator:
            return floor_value
        if remainder_twice > denominator:
            return floor_value + 1
        lower_even = floor_value if floor_value % 2 == 0 else floor_value + 1
        upper_even = floor_value + 1 if (floor_value + 1) % 2 == 0 else floor_value
        return lower_even if floor_value % 2 == 0 else upper_even
    raise ValueError("Unsupported rounding mode: %r" % (rounding,))


@dataclass(frozen=True)
class ConversionResult:
    raw: int
    value: Fraction
    sign: int
    exact_input: Fraction
    target_format: FormatLike
    rounding: RoundingMode
    exact_conversion: bool
    rounded: bool
    precision_loss: bool
    saturated: bool
    saturation_direction: int
    overflow: bool
    underflow: bool
    status: ConversionStatus
    source_format: Optional[FormatLike] = None
    request_id: Optional[int] = None
    stage: str = "final"
    completed: bool = True

    @property
    def code(self) -> int:
        return self.raw

    @property
    def done(self) -> bool:
        return self.completed

    @property
    def finished(self) -> bool:
        return self.completed

    @property
    def rounding_mode(self) -> Any:
        return self.rounding

    @property
    def mode(self) -> Any:
        return self.rounding

    @property
    def data(self) -> int:
        return self.raw

    @property
    def output(self) -> Fraction:
        return self.value

    @property
    def is_exact(self) -> bool:
        return self.status is ConversionStatus.EXACT

    @property
    def is_rounded(self) -> bool:
        return self.rounded

    @property
    def is_saturated(self) -> bool:
        return self.saturated

    @property
    def is_overflow(self) -> bool:
        return self.overflow

    @property
    def is_underflow(self) -> bool:
        return self.underflow

    @property
    def category(self) -> str:
        return self.status.value

    @property
    def flags(self) -> StatusFlags:
        flags = StatusFlags.COMPLETED
        if self.request_id is not None:
            flags |= StatusFlags.ACCEPTED
        if self.exact_conversion and not self.saturated:
            flags |= StatusFlags.EXACT
        if self.precision_loss:
            flags |= StatusFlags.ROUNDED | StatusFlags.PRECISION_LOSS
        if self.overflow:
            flags |= StatusFlags.SATURATED | StatusFlags.OVERFLOW | StatusFlags.SATURATED_POSITIVE
        if self.underflow:
            flags |= StatusFlags.SATURATED | StatusFlags.UNDERFLOW | StatusFlags.SATURATED_NEGATIVE
        return flags

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "stage": self.stage,
            "raw": self.raw,
            "code": self.raw,
            "value": str(self.value),
            "numeric_value": float(self.value),
            "sign": self.sign,
            "rounding": self.rounding.value if isinstance(self.rounding, RoundingMode) else str(self.rounding),
            "exact": self.exact_conversion,
            "rounded": self.rounded,
            "precision_loss": self.precision_loss,
            "saturated": self.saturated,
            "saturation_direction": self.saturation_direction,
            "overflow": self.overflow,
            "underflow": self.underflow,
            "status": self.status.value,
            "flags": int(self.flags),
            "completed": self.completed,
        }

    def __getitem__(self, key: str) -> Any:
        data = self.to_dict()
        if key in data:
            return data[key]
        if hasattr(self, key):
            return getattr(self, key)
        raise KeyError(key)


@dataclass(frozen=True)
class SampleRecord:
    value: Any
    format: Optional[FormatLike] = None
    request_id: Optional[int] = None
    rounding: Any = DEFAULT_ROUNDING
    sequence: Optional[int] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    raw: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "rounding", normalize_rounding(self.rounding))

    @property
    def exact_value(self) -> Fraction:
        exact, _ = normalize_input(self.value, self.format, raw=self.raw)
        return exact


Sample = SampleRecord
SampleRequest = SampleRecord


@dataclass(frozen=True)
class FormatStage:
    name: str
    format: FormatLike
    result: ConversionResult


@dataclass
class TransferTrace:
    original: SampleRecord
    path: Tuple[FormatLike, ...]
    stages: List[ConversionResult]
    request_id: Optional[int] = None

    @property
    def final(self) -> ConversionResult:
        if not self.stages:
            raise ValueError("Transfer path is empty")
        return self.stages[-1]

    @property
    def intermediate(self) -> Optional[ConversionResult]:
        return self.stages[0] if len(self.stages) > 1 else None

    def results(self) -> List[ConversionResult]:
        return list(self.stages)


@dataclass(frozen=True)
class StoredSample:
    original: SampleRecord
    display_format: FormatLike
    display: ConversionResult
    cycle: int = 0

    def deliver(self, target: FormatLike, rounding: Any = None,
                request_id: Optional[int] = None) -> ConversionResult:
        mode = normalize_rounding(self.original.rounding if rounding is None else rounding)
        return convert_fixed(
            self.original.exact_value,
            target=target,
            source=self.original.format,
            rounding=mode,
            request_id=request_id if request_id is not None else self.original.request_id,
            stage="narrow_delivery",
        )


class DisplayStore:
    def __init__(self) -> None:
        self._items: List[StoredSample] = []

    def save(self, record: SampleRecord, display_format: FormatLike,
             cycle: int = 0) -> StoredSample:
        display = convert_fixed(
            record.exact_value,
            target=display_format,
            source=record.format,
            rounding=record.rounding,
            request_id=record.request_id,
            stage="display_storage",
        )
        stored = StoredSample(record, display_format, display, cycle)
        self._items.append(stored)
        return stored

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    def latest(self) -> Optional[StoredSample]:
        return self._items[-1] if self._items else None


def normalize_input(value: Any,
                    source: Optional[FormatLike] = None,
                    raw: bool = False) -> Tuple[Fraction, Optional[FormatLike]]:
    if isinstance(value, SampleRecord):
        return value.exact_value, value.format
    if isinstance(value, ConversionResult):
        return value.exact_input, value.source_format
    if isinstance(value, StoredSample):
        return value.original.exact_value, value.original.format

    if isinstance(value, FixedFormat) or isinstance(value, FixedScale):
        raise TypeError("A format was supplied as the sample value")

    if isinstance(value, (Fraction, Decimal, float, int, str)):
        exact = _as_fraction(value)
        if raw and isinstance(value, int) and source is not None and not isinstance(value, bool):
            exact = Fraction(value) * source.step
        return exact, source

    raw_value = getattr(value, "value", None)
    point = getattr(value, "point", None)
    if raw_value is not None and point is not None:
        raw = int(raw_value)
        source_format = source
        if source_format is None:
            width = getattr(value, "width", None)
            width = int(width) if isinstance(width, int) and width > 0 else 32
            signed = bool(getattr(value, "signed", True))
            source_format = FixedFormat(width=width, point=int(point), signed=signed,
                                        name=getattr(value, "name", "") or "fixed_const")
        exact = Fraction(raw) * (Fraction(2) ** int(point))
        return exact, source_format

    if isinstance(value, (tuple, list)) and len(value) == 2:
        raw, format_like = value
        if not isinstance(format_like, (FixedFormat, FixedScale)):
            raise TypeError("Tuple input must be (raw_integer, format)")
        return Fraction(int(raw)) * format_like.step, format_like

    if hasattr(value, "to_fraction"):
        return _as_fraction(value.to_fraction()), source

    raise TypeError("Unsupported fixed-point sample: %r" % (value,))


def convert_fixed(value: Any,
                  target: Optional[FormatLike] = None,
                  source: Optional[FormatLike] = None,
                  rounding: Any = DEFAULT_ROUNDING,
                  *,
                  rounding_mode: Any = None,
                  mode: Any = None,
                  request_id: Optional[int] = None,
                  stage: str = "final",
                  raw: bool = False,
                  width: Optional[int] = None,
                  point: Optional[int] = None,
                  signed: Optional[bool] = None) -> ConversionResult:
    if rounding_mode is not None:
        rounding = rounding_mode
    elif mode is not None:
        rounding = mode
    if target is None:
        target = FixedFormat(
            width=int(width) if width is not None else 32,
            point=int(point) if point is not None else 0,
            signed=bool(signed) if signed is not None else True,
        )
    elif width is not None or point is not None or signed is not None:
        if not isinstance(target, FixedFormat):
            raise ValueError("Width/point/signed options require a FixedFormat target")
        target = FixedFormat(
            width=int(width) if width is not None else target.width,
            point=int(point) if point is not None else target.point,
            signed=target.signed if signed is None else bool(signed),
            name=target.name,
            range_min=target.range_min,
            range_max=target.range_max,
        )
    if not isinstance(target, (FixedFormat, FixedScale)):
        raise TypeError("target must be FixedFormat or FixedScale")

    exact, source_format = normalize_input(value, source, raw=raw)
    mode = normalize_rounding(rounding)

    lower = target.minimum
    upper = target.maximum

    if exact > upper:
        raw = target.raw_max
        result_value = target.raw_to_value(raw)
        return ConversionResult(
            raw=raw, value=result_value, sign=1 if result_value >= 0 else -1,
            exact_input=exact, target_format=target, rounding=mode,
            exact_conversion=False, rounded=False, precision_loss=False,
            saturated=True, saturation_direction=1, overflow=True, underflow=False,
            status=ConversionStatus.SATURATED_POSITIVE,
            source_format=source_format, request_id=request_id, stage=stage,
        )

    if exact < lower:
        raw = target.raw_min
        result_value = target.raw_to_value(raw)
        return ConversionResult(
            raw=raw, value=result_value, sign=-1,
            exact_input=exact, target_format=target, rounding=mode,
            exact_conversion=False, rounded=False, precision_loss=False,
            saturated=True, saturation_direction=-1, overflow=False, underflow=True,
            status=ConversionStatus.SATURATED_NEGATIVE,
            source_format=source_format, request_id=request_id, stage=stage,
        )

    coordinate = target.value_to_coordinate(exact)
    rounded_raw = _round_coordinate(coordinate, mode)

    if rounded_raw > target.raw_max:
        raw = target.raw_max
        saturated, direction, overflow, underflow = True, 1, True, False
        status = ConversionStatus.SATURATED_POSITIVE
    elif rounded_raw < target.raw_min:
        raw = target.raw_min
        saturated, direction, overflow, underflow = True, -1, False, True
        status = ConversionStatus.SATURATED_NEGATIVE
    else:
        raw = rounded_raw
        saturated = overflow = underflow = False
        direction = 0
        exact_grid = coordinate.denominator == 1 and coordinate.numerator == raw
        if exact_grid:
            status = ConversionStatus.EXACT
        else:
            status = ConversionStatus.ROUNDED

    result_value = target.raw_to_value(raw)
    exact_grid = coordinate.denominator == 1
    precision_loss = not exact_grid and not saturated
    rounded = precision_loss
    sign = 1 if result_value > 0 else (-1 if result_value < 0 else 0)

    return ConversionResult(
        raw=raw, value=result_value, sign=sign, exact_input=exact,
        target_format=target, rounding=mode,
        exact_conversion=exact_grid and not saturated,
        rounded=rounded, precision_loss=precision_loss,
        saturated=saturated, saturation_direction=direction,
        overflow=overflow, underflow=underflow, status=status,
        source_format=source_format, request_id=request_id, stage=stage,
    )


convert_range = convert_fixed
convert_between = convert_fixed
cast_fixed = convert_fixed
fixed_convert = convert_fixed
convert_sample = convert_fixed


def convert_physical(value: Any,
                      target: FormatLike,
                      source: Optional[FormatLike] = None,
                      rounding: Any = DEFAULT_ROUNDING,
                      **kwargs: Any) -> ConversionResult:
    return convert_fixed(value, target=target, source=source, rounding=rounding,
                        raw=False, **kwargs)


def convert_raw(raw_value: int,
                 source: FormatLike,
                 target: FormatLike,
                 rounding: Any = DEFAULT_ROUNDING,
                 **kwargs: Any) -> ConversionResult:
    return convert_fixed(raw_value, target=target, source=source, rounding=rounding,
                         raw=True, **kwargs)


def convert_points(value: Any,
                   source_point: int,
                   target_point: int,
                   source_width: int = 32,
                   target_width: int = 8,
                   signed: bool = True,
                   rounding: Any = DEFAULT_ROUNDING,
                   raw: bool = True) -> ConversionResult:
    source = FixedFormat(source_width, source_point, signed, "source_point")
    target = FixedFormat(target_width, target_point, signed, "target_point")
    return convert_fixed(value, target=target, source=source, rounding=rounding, raw=raw)


def transfer_through_formats(value: Any = None,
                             path: Sequence[FormatLike] = (),
                             source: Optional[FormatLike] = None,
                             rounding: Any = None,
                             sample: Optional[SampleRecord] = None,
                             request_id: Optional[int] = None,
                             raw: bool = False) -> TransferTrace:
    if sample is None:
        if value is None:
            raise ValueError("Either sample or value must be provided")
        sample = SampleRecord(value=value, format=source, request_id=request_id,
                              rounding=DEFAULT_ROUNDING if rounding is None else rounding,
                              raw=raw)
    elif rounding is not None:
        sample = SampleRecord(
            value=sample.value, format=sample.format,
            request_id=sample.request_id if request_id is None else request_id,
            rounding=rounding, sequence=sample.sequence, metadata=dict(sample.metadata),
        )

    mode = normalize_rounding(sample.rounding)
    stages: List[ConversionResult] = []
    for index, format_like in enumerate(path):
        stage_name = "stage_%d" % index
        stages.append(convert_fixed(
            sample.exact_value,
            target=format_like,
            source=sample.format,
            rounding=mode,
            request_id=sample.request_id,
            stage=stage_name,
        ))

    return TransferTrace(
        original=sample,
        path=tuple(path),
        stages=stages,
        request_id=sample.request_id,
    )


def transfer_sample(record: SampleRecord, path: Sequence[FormatLike]) -> TransferTrace:
    return transfer_through_formats(sample=record, path=path)


@dataclass
class CycleTick:
    cycle: int
    input_ready: bool
    accepted: Optional[ConversionResult]
    output: Optional[ConversionResult]
    output_valid: bool
    consumed: Optional[ConversionResult]
    stalled: bool = False


class FixedRangeBridge:
    """One-result-at-a-time fixed-point transfer with request-scoped settings."""

    def __init__(self,
                 source_format: Optional[FormatLike] = None,
                 middle_format: Optional[FormatLike] = None,
                 target_format: Optional[FormatLike] = None,
                 rounding: Any = DEFAULT_ROUNDING,
                 path: Optional[Sequence[FormatLike]] = None,
                 name: str = "fixed_range_bridge",
                 input_is_raw: bool = True,
                 rounding_mode: Any = None,
                 mode: Any = None):
        self.name = name
        self.source_format = source_format or FixedFormat(32, 16, True, "source")
        self.input_is_raw = bool(input_is_raw)
        if rounding_mode is not None:
            rounding = rounding_mode
        elif mode is not None:
            rounding = mode
        self.rounding = normalize_rounding(rounding)
        if path is None:
            path = []
            if middle_format is not None:
                path.append(middle_format)
            if target_format is not None:
                path.append(target_format)
        self.path: Tuple[FormatLike, ...] = tuple(path)
        if not self.path:
            self.path = (target_format or FixedFormat(8, 0, True, "narrow"),)
            if target_format is None:
                self.target_format = self.path[0]
        else:
            self.target_format = self.path[-1]
            self.middle_format = self.path[0] if len(self.path) > 1 else None

        self.cycle = 0
        self._next_request_id = 1
        self._output: Optional[ConversionResult] = None
        self._output_request_id: Optional[int] = None
        self.accepted: List[ConversionResult] = []
        self.completed: List[ConversionResult] = []
        self.stalled_inputs: List[Any] = []
        self.trace_log: List[TransferTrace] = []

    def configure(self,
                  rounding: Any = None,
                  target_format: Optional[FormatLike] = None,
                  path: Optional[Sequence[FormatLike]] = None) -> None:
        if rounding is not None:
            self.rounding = normalize_rounding(rounding)
        if path is not None:
            self.path = tuple(path)
            self.target_format = self.path[-1]
            self.middle_format = self.path[0] if len(self.path) > 1 else None
        elif target_format is not None:
            self.path = (target_format,) if len(self.path) == 1 else self.path[:-1] + (target_format,)
            self.target_format = target_format

    @property
    def output_valid(self) -> bool:
        return self._output is not None

    @property
    def input_ready(self) -> bool:
        return self._output is None

    def _make_request(self, value: Any, rounding: Any = None,
                      request_id: Optional[int] = None) -> SampleRecord:
        request_id = request_id if request_id is not None else self._next_request_id
        if request_id == self._next_request_id:
            self._next_request_id += 1
        mode = self.rounding if rounding is None else normalize_rounding(rounding)
        return SampleRecord(value=value, format=self.source_format,
                             request_id=request_id, rounding=mode,
                             sequence=len(self.accepted) + 1,
                             raw=self.input_is_raw)

    def convert(self, value: Any, rounding: Any = None,
                 path: Optional[Sequence[FormatLike]] = None,
                 request_id: Optional[int] = None) -> ConversionResult:
        record = self._make_request(value, rounding, request_id)
        trace = transfer_through_formats(sample=record,
                                          path=path or self.path)
        self.trace_log.append(trace)
        return trace.final

    def transfer(self, value: Any, rounding: Any = None,
                 request_id: Optional[int] = None) -> ConversionResult:
        return self.convert(value, rounding=rounding, request_id=request_id)

    def __call__(self, value: Any, rounding: Any = None) -> ConversionResult:
        return self.convert(value, rounding=rounding)

    def submit(self, value: Any, rounding: Any = None,
               request_id: Optional[int] = None) -> int:
        record = self._make_request(value, rounding, request_id)
        result = self.convert(record.value, rounding=record.rounding,
                              request_id=record.request_id)
        self._output = result
        self._output_request_id = record.request_id
        self.accepted.append(result)
        return record.request_id

    def step(self,
             in_valid: bool = False,
             in_value: Any = None,
             out_ready: bool = True,
             rounding: Any = None,
             **kwargs: Any) -> CycleTick:
        return self.tick(in_valid=in_valid, in_value=in_value,
                         out_ready=out_ready, rounding=rounding, **kwargs)

    def tick(self,
             in_valid: bool = False,
             in_value: Any = None,
             out_ready: bool = True,
             rounding: Any = None,
             rounding_mode: Any = None,
             mode: Any = None) -> CycleTick:
        self.cycle += 1
        if rounding_mode is not None:
            rounding = rounding_mode
        elif mode is not None:
            rounding = mode
        if rounding is not None:
            self.rounding = normalize_rounding(rounding)

        consumed: Optional[ConversionResult] = None
        if self._output is not None and out_ready:
            consumed = self._output
            self.completed.append(consumed)
            self._output = None
            self._output_request_id = None

        accepted: Optional[ConversionResult] = None
        stalled = False
        input_ready = self._output is None

        if in_valid:
            if input_ready:
                request = self._make_request(in_value)
                trace = transfer_through_formats(sample=request, path=self.path)
                result = trace.final
                self.trace_log.append(trace)
                self._output = result
                self._output_request_id = request.request_id
                self.accepted.append(result)
                accepted = result
            else:
                stalled = True
                self.stalled_inputs.append(in_value)

        return CycleTick(
            cycle=self.cycle,
            input_ready=self._output is None,
            accepted=accepted,
            output=self._output,
            output_valid=self._output is not None,
            consumed=consumed,
            stalled=stalled,
        )

    def run(self,
            items: Sequence[Any],
            out_ready: Union[bool, Sequence[bool], Callable[[int, int, "FixedRangeBridge"], bool]] = True,
            rounding_schedule: Optional[Sequence[Any]] = None) -> List[ConversionResult]:
        pending = list(items)
        index = 0
        outputs: List[ConversionResult] = []
        cycle = 0

        def ready_for(current_cycle: int, current_index: int) -> bool:
            if callable(out_ready):
                return bool(out_ready(current_cycle, current_index, self))
            if isinstance(out_ready, Sequence) and not isinstance(out_ready, (str, bytes)):
                return bool(out_ready[min(current_cycle - 1, len(out_ready) - 1)])
            return bool(out_ready)

        while index < len(pending) or self._output is not None:
            cycle += 1
            in_valid = index < len(pending)
            in_value = pending[index] if in_valid else None
            mode = None
            if rounding_schedule is not None:
                mode = rounding_schedule[min(cycle - 1, len(rounding_schedule) - 1)]
            tick_result = self.tick(
                in_valid=in_valid,
                in_value=in_value,
                out_ready=ready_for(cycle, index),
                rounding=mode,
            )
            if tick_result.accepted is not None:
                index += 1
            if tick_result.consumed is not None:
                outputs.append(tick_result.consumed)

        return outputs


FixedRangeTransfer = FixedRangeBridge
SampleTransfer = FixedRangeBridge
RangeBridge = FixedRangeBridge
FixedPointBridge = FixedRangeBridge
FixedRangePipeline = FixedRangeBridge


class FixedPointRangeConverter:
    """Width/point-first facade for a source, optional middle, and narrow format."""

    def __init__(self,
                 source_width: int = 32,
                 source_point: int = 16,
                 target_width: int = 8,
                 target_point: int = 0,
                 middle_width: Optional[int] = None,
                 middle_point: Optional[int] = None,
                 rounding: Any = DEFAULT_ROUNDING,
                 signed: bool = True,
                 source_signed: Optional[bool] = None,
                 middle_signed: Optional[bool] = None,
                 target_signed: Optional[bool] = None,
                 input_is_raw: bool = True):
        self.source_format = FixedFormat(
            source_width, source_point,
            bool(signed if source_signed is None else source_signed), "source",
        )
        self.target_format = FixedFormat(
            target_width, target_point,
            bool(signed if target_signed is None else target_signed), "narrow",
        )
        path: List[FormatLike] = []
        if middle_width is not None or middle_point is not None:
            self.middle_format = FixedFormat(
                middle_width if middle_width is not None else source_width,
                0 if middle_point is None else middle_point,
                bool(signed if middle_signed is None else middle_signed), "middle",
            )
            path.append(self.middle_format)
        else:
            self.middle_format = None
        path.append(self.target_format)
        self.bridge = FixedRangeBridge(
            source_format=self.source_format,
            path=path,
            rounding=rounding,
            input_is_raw=input_is_raw,
        )

    @property
    def cycle(self) -> int:
        return self.bridge.cycle

    @property
    def output_valid(self) -> bool:
        return self.bridge.output_valid

    @property
    def input_ready(self) -> bool:
        return self.bridge.input_ready

    def configure(self, rounding: Any = None, **kwargs: Any) -> None:
        self.bridge.configure(rounding=rounding, **kwargs)

    def convert(self, value: Any, rounding: Any = None,
                request_id: Optional[int] = None) -> ConversionResult:
        return self.bridge.convert(value, rounding=rounding, request_id=request_id)

    def tick(self, **kwargs: Any) -> CycleTick:
        return self.bridge.tick(**kwargs)

    def step(self, **kwargs: Any) -> CycleTick:
        return self.bridge.step(**kwargs)

    def run(self, items: Sequence[Any], **kwargs: Any) -> List[ConversionResult]:
        return self.bridge.run(items, **kwargs)

    def __call__(self, value: Any, rounding: Any = None) -> ConversionResult:
        return self.convert(value, rounding=rounding)


FixedRangeConverter = FixedPointRangeConverter
FixedPointConverter = FixedPointRangeConverter


def run_transfer(items: Sequence[Any],
                 source_format: Optional[FormatLike] = None,
                 middle_format: Optional[FormatLike] = None,
                 target_format: Optional[FormatLike] = None,
                 rounding: Any = DEFAULT_ROUNDING,
                 out_ready: Union[bool, Sequence[bool], Callable[..., bool]] = True) -> List[ConversionResult]:
    bridge = FixedRangeBridge(source_format, middle_format, target_format, rounding)
    return bridge.run(items, out_ready=out_ready)


__all__ = [
    "DEFAULT_ROUNDING",
    "RoundingMode",
    "ROUND_DOWN",
    "ROUND_FLOOR",
    "ROUND_UP",
    "ROUND_HALF_UP",
    "ROUND_HALF_DOWN",
    "ROUND_HALF_EVEN",
    "ROUND_CEILING",
    "TRUNCATE",
    "ConversionStatus",
    "StatusFlags",
    "normalize_rounding",
    "FixedFormat",
    "FixedRange",
    "FixedPointFormat",
    "FixedScale",
    "ConversionResult",
    "SampleRecord",
    "Sample",
    "SampleRequest",
    "FormatStage",
    "TransferTrace",
    "StoredSample",
    "DisplayStore",
    "normalize_input",
    "convert_fixed",
    "convert_range",
    "convert_between",
    "cast_fixed",
    "fixed_convert",
    "convert_sample",
    "convert_physical",
    "convert_raw",
    "convert_points",
    "transfer_through_formats",
    "transfer_sample",
    "CycleTick",
    "FixedRangeBridge",
    "FixedRangeTransfer",
    "SampleTransfer",
    "RangeBridge",
    "FixedPointBridge",
    "FixedRangePipeline",
    "FixedPointRangeConverter",
    "FixedRangeConverter",
    "FixedPointConverter",
    "run_transfer",
]
