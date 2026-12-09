"""Sampling-grid conversion under both Lean integer-division conventions.

A sampling difference ``value`` is split into a whole number of cells and a
remainder cell of width ``width``.  Lean exposes two useful conventions:

* ``Int.ediv`` / ``Int.emod`` (also Lean's default ``/`` and ``%``): the
  remainder is always non-negative.  For ``(-7, 3)`` this is ``(-3, 2)``.
* ``Int.tdiv`` / ``Int.tmod``: the quotient is truncated toward zero, so the
  remainder has the sign of the dividend.  For ``(-7, 3)`` this is ``(-2, -1)``.

For positive inputs the two conventions usually agree.  A conversion result
therefore always records the convention that produced it instead of exposing
only an anonymous ``(whole, remainder)`` pair.

Invalid inputs are values, not exceptions: an invalid operand, a zero width,
and an unknown convention have distinct statuses.  This makes a single bad
record harmless inside a batch.
"""

from __future__ import annotations

import json
import operator
import sys
import threading
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Iterator, Optional

MAX_EVIDENCE_BYTES = 16 * 1024 * 1024


class Convention(str, Enum):
    """The two integer-division conventions used by Lean."""

    EUCLIDEAN = "euclidean"
    TRUNCATED = "truncated"

    # Common spellings used by Lean, Python, C, Rust and test suites.
    EUCLID = "euclidean"
    EDIV = "euclidean"
    EMOD = "euclidean"
    FLOOR = "euclidean"
    FLOORED = "euclidean"
    LEAN = "euclidean"
    LEAN_DEFAULT = "euclidean"
    PYTHON = "euclidean"

    TRUNC = "truncated"
    TDIV = "truncated"
    TMOD = "truncated"
    TOWARD_ZERO = "truncated"
    TOWARDS_ZERO = "truncated"
    TRUNCATING = "truncated"
    C = "truncated"
    CPP = "truncated"
    JAVA = "truncated"
    RUST = "truncated"
    LEAN_TRUNCATED = "truncated"
    EUCLIDEAN_DIVISION = "euclidean"
    TRUNCATED_DIVISION = "truncated"

    @classmethod
    def parse(cls, value: Any) -> Optional["Convention"]:
        """Return a convention or ``None`` if ``value`` is unknown."""
        if isinstance(value, Convention):
            return value
        if not isinstance(value, str):
            return None
        key = value.strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "euclidean": cls.EUCLIDEAN,
            "euclid": cls.EUCLIDEAN,
            "ediv": cls.EUCLIDEAN,
            "emod": cls.EUCLIDEAN,
            "floor": cls.EUCLIDEAN,
            "floored": cls.EUCLIDEAN,
            "lean": cls.EUCLIDEAN,
            "lean_default": cls.EUCLIDEAN,
            "python": cls.EUCLIDEAN,
            "smtlib": cls.EUCLIDEAN,
            "truncated": cls.TRUNCATED,
            "truncate": cls.TRUNCATED,
            "trunc": cls.TRUNCATED,
            "tdiv": cls.TRUNCATED,
            "tmod": cls.TRUNCATED,
            "toward_zero": cls.TRUNCATED,
            "towards_zero": cls.TRUNCATED,
            "truncating": cls.TRUNCATED,
            "c": cls.TRUNCATED,
            "cpp": cls.TRUNCATED,
            "java": cls.TRUNCATED,
            "rust": cls.TRUNCATED,
            "lean_truncated": cls.TRUNCATED,
        }
        return aliases.get(key)

    @property
    def lean_functions(self) -> tuple[str, str]:
        if self is Convention.EUCLIDEAN:
            return ("Int.ediv", "Int.emod")
        return ("Int.tdiv", "Int.tmod")

    def __eq__(self, other: Any) -> bool:
        if self is other:
            return True
        if isinstance(other, Convention):
            return False
        if isinstance(other, str):
            return Convention.parse(other) is self
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.value)


class Status(str, Enum):
    """Outcome state, kept independent for the three failure categories."""

    OK = "ok"
    INVALID = "invalid"
    ZERO_WIDTH = "zero_width"
    UNKNOWN = "unknown"

    VALID = "ok"
    SUCCESS = "ok"
    INVALID_INPUT = "invalid"
    INVALID_WIDTH = "zero_width"
    ZERO_DIVISOR = "zero_width"
    UNKNOWN_CONVENTION = "unknown"
    EXACT = "exact"
    NONZERO_REMAINDER = "nonzero_remainder"
    NONZERO = "nonzero_remainder"
    EXACT_DIVISION = "exact"

    @property
    def valid(self) -> bool:
        return self is Status.OK

    @property
    def is_valid(self) -> bool:
        return self.valid

    @property
    def invalid(self) -> bool:
        return self is Status.INVALID or self is Status.ZERO_WIDTH

    @property
    def is_invalid(self) -> bool:
        return self.invalid

    @property
    def is_unknown(self) -> bool:
        return self is Status.UNKNOWN

    @property
    def is_zero_width(self) -> bool:
        return self is Status.ZERO_WIDTH

    def __eq__(self, other: Any) -> bool:
        if self is other:
            return True
        if isinstance(other, Status):
            return False
        if isinstance(other, str):
            aliases = {
                "ok": Status.OK,
                "valid": Status.OK,
                "success": Status.OK,
                "invalid": Status.INVALID,
                "invalid_input": Status.INVALID,
                "zero_width": Status.ZERO_WIDTH,
                "invalid_width": Status.ZERO_WIDTH,
                "zero": Status.ZERO_WIDTH,
                "zero_divisor": Status.ZERO_WIDTH,
                "unknown": Status.UNKNOWN,
                "unknown_convention": Status.UNKNOWN,
                "exact": Status.EXACT,
                "nonzero_remainder": Status.NONZERO_REMAINDER,
                "nonzero": Status.NONZERO,
            }
            return aliases.get(other.strip().lower()) is self
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.value)


class Case(str, Enum):
    """A finer classification that never conflates a zero width with a split."""

    EXACT = "exact"
    NONZERO_REMAINDER = "nonzero_remainder"
    ZERO_WIDTH = "zero_width"
    UNKNOWN = "unknown"
    INVALID = "invalid"

    NONZERO = "nonzero_remainder"
    REMAINDER = "nonzero_remainder"
    INEXACT = "nonzero_remainder"
    NONZERO_REM = "nonzero_remainder"
    EXACTLY_DIVISIBLE = "exact"
    DIVISIBLE = "exact"
    ZERO_REMAINDER = "exact"
    DIVISOR_ZERO = "zero_width"
    INVALID_WIDTH = "zero_width"

    def __eq__(self, other: Any) -> bool:
        if self is other:
            return True
        if isinstance(other, Case):
            return False
        if isinstance(other, str):
            aliases = {
                "exact": Case.EXACT,
                "divisible": Case.EXACT,
                "exact_division": Case.EXACT,
                "zero_remainder": Case.EXACT,
                "nonzero_remainder": Case.NONZERO_REMAINDER,
                "nonzero": Case.NONZERO_REMAINDER,
                "inexact": Case.NONZERO_REMAINDER,
                "remainder": Case.NONZERO_REMAINDER,
                "zero_width": Case.ZERO_WIDTH,
                "invalid_width": Case.ZERO_WIDTH,
                "divisor_zero": Case.ZERO_WIDTH,
                "unknown": Case.UNKNOWN,
                "invalid": Case.INVALID,
                "invalid_input": Case.INVALID,
            }
            return aliases.get(other.strip().lower()) is self
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.value)


DivisionCase = Case
ConventionCase = Case


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return operator.index(value)
    except (TypeError, ValueError, OverflowError):
        return None


def parse_convention(value: Any) -> Optional[Convention]:
    return Convention.parse(value)


def is_valid_width(width: Any) -> bool:
    parsed = _as_int(width)
    return parsed is not None and parsed != 0


def valid_width(width: Any) -> bool:
    return is_valid_width(width)


def _evidence_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 1024 else value[:1021] + "..."
    try:
        text = repr(value)
    except Exception:
        text = "<unrepresentable>"
    return text if len(text) <= 1024 else text[:1021] + "..."


@dataclass(frozen=True, eq=False)
class GridSplit:
    """One conversion result.

    ``whole`` and ``remainder`` are the whole-cell and remainder-cell parts.
    ``reconstructed`` is the measurement obtained by reading the result back:
    ``whole * width + remainder``.
    """

    value: Any
    width: Any
    convention: Optional[Convention]
    whole: Optional[int]
    remainder: Optional[int]
    status: Status = Status.OK
    case: Case = Case.EXACT
    requested_convention: Any = None

    @property
    def dividend(self) -> Any:
        return self.value

    @property
    def divisor(self) -> Any:
        return self.width

    @property
    def delta(self) -> Any:
        return self.value

    @property
    def grid_width(self) -> Any:
        return self.width

    @property
    def bin_width(self) -> Any:
        return self.width

    @property
    def quotient(self) -> Optional[int]:
        return self.whole

    @property
    def q(self) -> Optional[int]:
        return self.whole

    @property
    def mod(self) -> Optional[int]:
        return self.remainder

    @property
    def rem(self) -> Optional[int]:
        return self.remainder

    @property
    def r(self) -> Optional[int]:
        return self.remainder

    @property
    def whole_grid(self) -> Optional[int]:
        return self.whole

    @property
    def remainder_grid(self) -> Optional[int]:
        return self.remainder

    @property
    def whole_cells(self) -> Optional[int]:
        return self.whole

    @property
    def remainder_cells(self) -> Optional[int]:
        return self.remainder

    @property
    def whole_bins(self) -> Optional[int]:
        return self.whole

    @property
    def remainder_bins(self) -> Optional[int]:
        return self.remainder

    @property
    def leftover(self) -> Optional[int]:
        return self.remainder

    @property
    def residual(self) -> Optional[int]:
        return self.remainder

    @property
    def reconstructed(self) -> Optional[int]:
        if self.whole is None or self.remainder is None or self.width is None:
            return None
        return self.whole * self.width + self.remainder

    @property
    def measurement(self) -> Optional[int]:
        return self.reconstructed

    @property
    def readback(self) -> Optional[int]:
        return self.reconstructed

    @property
    def valid(self) -> bool:
        return self.status.valid

    @property
    def ok(self) -> bool:
        return self.status.valid

    @property
    def is_valid(self) -> bool:
        return self.valid

    @property
    def is_zero_width(self) -> bool:
        return self.status is Status.ZERO_WIDTH

    @property
    def is_unknown(self) -> bool:
        return self.status is Status.UNKNOWN

    @property
    def is_invalid(self) -> bool:
        return self.status.invalid

    @property
    def outcome(self) -> Case:
        return self.case

    @property
    def classification(self) -> Case:
        return self.case

    @property
    def category(self) -> Case:
        return self.case

    @property
    def status_name(self) -> str:
        return self.status.value

    @property
    def case_name(self) -> str:
        return self.case.value

    @property
    def convention_name(self) -> str:
        if self.convention is not None:
            return self.convention.value
        if self.requested_convention is not None:
            return str(self.requested_convention)
        return "unknown"

    @property
    def facts(self) -> "ConventionFacts":
        return ConventionFacts(
            value=self.value,
            width=self.width,
            convention=self.convention,
            whole=self.whole,
            remainder=self.remainder,
            status=self.status,
            case=self.case,
            identity=self.valid
            and self.reconstructed is not None
            and self.reconstructed == self.value,
            remainder_in_range=_remainder_in_range(
                self.convention, self.value, self.width, self.remainder, self.case
            ),
            requested_convention=self.requested_convention,
        )

    def as_tuple(self) -> tuple[Optional[int], Optional[int]]:
        return (self.whole, self.remainder)

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": _evidence_scalar(self.value),
            "width": _evidence_scalar(self.width),
            "convention": self.convention_name,
            "whole": self.whole,
            "remainder": self.remainder,
            "status": self.status.value,
            "case": self.case.value,
            "measurement": self.reconstructed,
        }

    def __iter__(self) -> Iterator[Optional[int]]:
        yield self.whole
        yield self.remainder

    def __len__(self) -> int:
        return 2

    def __getitem__(self, key: int | slice) -> Any:
        return self.as_tuple()[key]

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, GridSplit):
            return (
                self.value,
                self.width,
                self.convention,
                self.whole,
                self.remainder,
                self.status,
                self.case,
            ) == (
                other.value,
                other.width,
                other.convention,
                other.whole,
                other.remainder,
                other.status,
                other.case,
            )
        if isinstance(other, (tuple, list)) and len(other) == 2:
            return self.as_tuple() == (other[0], other[1])
        return NotImplemented

    def __hash__(self) -> int:
        return hash(
            (
                self.value,
                self.width,
                self.convention,
                self.whole,
                self.remainder,
                self.status,
                self.case,
            )
        )


@dataclass(frozen=True, eq=False)
class ConventionFacts:
    """The convention obligations established for one input."""

    value: Any
    width: Any
    convention: Optional[Convention]
    whole: Optional[int]
    remainder: Optional[int]
    status: Status
    case: Case
    identity: bool
    remainder_in_range: bool
    requested_convention: Any = None

    @property
    def quotient(self) -> Optional[int]:
        return self.whole

    @property
    def q(self) -> Optional[int]:
        return self.whole

    @property
    def mod(self) -> Optional[int]:
        return self.remainder

    @property
    def r(self) -> Optional[int]:
        return self.remainder

    @property
    def whole_grid(self) -> Optional[int]:
        return self.whole

    @property
    def remainder_grid(self) -> Optional[int]:
        return self.remainder

    @property
    def dividend(self) -> Any:
        return self.value

    @property
    def divisor(self) -> Any:
        return self.width

    @property
    def holds(self) -> bool:
        return self.status.valid and self.identity and self.remainder_in_range

    @property
    def valid(self) -> bool:
        return self.status.valid

    @property
    def ok(self) -> bool:
        return self.holds

    @property
    def is_valid(self) -> bool:
        return self.valid

    @property
    def reconstruct(self) -> Optional[int]:
        if self.holds and self.whole is not None and self.remainder is not None:
            return self.whole * self.width + self.remainder
        return None

    @property
    def measurement(self) -> Optional[int]:
        return self.reconstruct

    @property
    def convention_name(self) -> str:
        if self.convention is not None:
            return self.convention.value
        if self.requested_convention is not None:
            return str(self.requested_convention)
        return "unknown"

    @property
    def equation(self) -> str:
        return (
            f"({self.whole}) * ({self.width}) + ({self.remainder}) "
            f"= {self.value}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": _evidence_scalar(self.value),
            "width": _evidence_scalar(self.width),
            "convention": self.convention_name,
            "whole": self.whole,
            "remainder": self.remainder,
            "status": self.status.value,
            "case": self.case.value,
            "identity": self.identity,
            "remainder_in_range": self.remainder_in_range,
            "holds": self.holds,
        }

    def __bool__(self) -> bool:
        return self.holds

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, ConventionFacts):
            return NotImplemented
        return (
            self.value,
            self.width,
            self.convention,
            self.whole,
            self.remainder,
            self.status,
            self.case,
            self.identity,
            self.remainder_in_range,
        ) == (
            other.value,
            other.width,
            other.convention,
            other.whole,
            other.remainder,
            other.status,
            other.case,
            other.identity,
            other.remainder_in_range,
        )

    def __hash__(self) -> int:
        return hash(
            (
                self.value,
                self.width,
                self.convention,
                self.whole,
                self.remainder,
                self.status,
                self.case,
                self.identity,
                self.remainder_in_range,
            )
        )


@dataclass(frozen=True, eq=False)
class Evaluation:
    """An evaluation plus the provenance of the actual call that produced it."""

    value: Any
    width: Any
    convention: Optional[Convention]
    status: Status
    case: Case
    result: Optional[GridSplit]
    facts: Optional[ConventionFacts]
    generation: int
    evaluation_id: str
    source: str = "actual"
    requested_convention: Any = None

    @property
    def whole(self) -> Optional[int]:
        return self.result.whole if self.result is not None else None

    @property
    def remainder(self) -> Optional[int]:
        return self.result.remainder if self.result is not None else None

    @property
    def quotient(self) -> Optional[int]:
        return self.whole

    @property
    def q(self) -> Optional[int]:
        return self.whole

    @property
    def r(self) -> Optional[int]:
        return self.remainder

    @property
    def measurement(self) -> Optional[int]:
        if self.result is None:
            return None
        return self.result.measurement

    @property
    def reconstructed(self) -> Optional[int]:
        return self.measurement

    @property
    def valid(self) -> bool:
        return self.status.valid

    @property
    def holds(self) -> bool:
        return self.facts.holds if self.facts is not None else False

    @property
    def is_valid(self) -> bool:
        return self.valid

    @property
    def is_zero_width(self) -> bool:
        return self.status is Status.ZERO_WIDTH

    @property
    def is_unknown(self) -> bool:
        return self.status is Status.UNKNOWN

    @property
    def is_invalid(self) -> bool:
        return self.status.invalid

    @property
    def outcome(self) -> Case:
        return self.case

    @property
    def classification(self) -> Case:
        return self.case

    @property
    def category(self) -> Case:
        return self.case

    @property
    def convention_name(self) -> str:
        if self.convention is not None:
            return self.convention.value
        if self.requested_convention is not None:
            return str(self.requested_convention)
        return "unknown"

    @property
    def attribution(self) -> dict[str, Any]:
        """Machine-readable description of which call produced this value."""
        return {
            "value": _evidence_scalar(self.value),
            "width": _evidence_scalar(self.width),
            "convention": self.convention_name,
            "generation": self.generation,
            "evaluation_id": self.evaluation_id,
            "source": self.source,
            "status": self.status.value,
        }

    @property
    def proof_state(self) -> str:
        """A fresh token for this call; never cached across inputs."""
        return self.evaluation_id

    @property
    def state(self) -> str:
        return self.proof_state

    @property
    def is_actual(self) -> bool:
        return self.source == "actual"

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": _evidence_scalar(self.value),
            "width": _evidence_scalar(self.width),
            "convention": self.convention_name,
            "status": self.status.value,
            "case": self.case.value,
            "whole": self.whole,
            "remainder": self.remainder,
            "measurement": self.measurement,
            "generation": self.generation,
            "evaluation_id": self.evaluation_id,
            "source": self.source,
        }

    def __iter__(self) -> Iterator[Optional[int]]:
        yield self.whole
        yield self.remainder

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, Evaluation):
            return (
                self.value,
                self.width,
                self.convention,
                self.status,
                self.case,
                self.whole,
                self.remainder,
            ) == (
                other.value,
                other.width,
                other.convention,
                other.status,
                other.case,
                other.whole,
                other.remainder,
            )
        if isinstance(other, (tuple, list)) and len(other) == 2:
            return (self.whole, self.remainder) == (other[0], other[1])
        return NotImplemented

    def __hash__(self) -> int:
        return hash(
            (
                self.value,
                self.width,
                self.convention,
                self.status,
                self.case,
                self.whole,
                self.remainder,
            )
        )


class BatchResult(list):
    """A list of evaluations with compact evidence helpers."""

    @property
    def results(self) -> "BatchResult":
        return self

    @property
    def evaluations(self) -> "BatchResult":
        return self

    @property
    def all_ok(self) -> bool:
        return all(item.status.valid for item in self)

    @property
    def statuses(self) -> list[Status]:
        return [item.status for item in self]

    @property
    def measurements(self) -> list[Optional[int]]:
        return [item.measurement for item in self]

    @property
    def conventions(self) -> list[Optional[Convention]]:
        return [item.convention for item in self]

    @property
    def attributions(self) -> list[dict[str, Any]]:
        return [item.attribution for item in self]

    @property
    def evidence_bytes(self) -> int:
        return len(self.evidence.encode("utf-8"))

    @property
    def evidence_size(self) -> int:
        return self.evidence_bytes

    @property
    def evidence(self) -> str:
        return json.dumps(
            [item.to_dict() for item in self],
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @property
    def within_evidence_limit(self) -> bool:
        return self.evidence_bytes <= MAX_EVIDENCE_BYTES

    def to_dict(self) -> dict[str, Any]:
        return {
            "results": [item.to_dict() for item in self],
            "evidence_bytes": self.evidence_bytes,
        }


def _remainder_in_range(
    convention: Optional[Convention],
    value: Any,
    width: Any,
    remainder: Optional[int],
    case: Case,
) -> bool:
    if (
        convention is None
        or case is Case.ZERO_WIDTH
        or case is Case.UNKNOWN
        or case is Case.INVALID
        or remainder is None
    ):
        return False
    magnitude = abs(width)
    if convention is Convention.EUCLIDEAN:
        return 0 <= remainder < magnitude
    if value >= 0:
        return 0 <= remainder < magnitude
    return -magnitude < remainder <= 0


def _split(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN
) -> GridSplit:
    parsed_value = _as_int(value)
    parsed_width = _as_int(width)
    parsed_convention = Convention.parse(convention)
    requested = convention

    if parsed_value is None or parsed_width is None:
        return GridSplit(
            value=value,
            width=width,
            convention=None,
            whole=None,
            remainder=None,
            status=Status.INVALID,
            case=Case.INVALID,
            requested_convention=requested,
        )
    if parsed_width == 0:
        return GridSplit(
            value=parsed_value,
            width=parsed_width,
            convention=None,
            whole=None,
            remainder=None,
            status=Status.ZERO_WIDTH,
            case=Case.ZERO_WIDTH,
            requested_convention=requested,
        )
    if parsed_convention is None:
        return GridSplit(
            value=parsed_value,
            width=parsed_width,
            convention=None,
            whole=None,
            remainder=None,
            status=Status.UNKNOWN,
            case=Case.UNKNOWN,
            requested_convention=requested,
        )

    if parsed_convention is Convention.EUCLIDEAN:
        if parsed_width > 0:
            whole, remainder = divmod(parsed_value, parsed_width)
        else:
            magnitude = -parsed_width
            whole = -(parsed_value // magnitude)
            remainder = parsed_value % magnitude
    else:
        magnitude = abs(parsed_value) // abs(parsed_width)
        if (parsed_value < 0) != (parsed_width < 0):
            magnitude = -magnitude
        whole = magnitude
        remainder = parsed_value - whole * parsed_width

    case = Case.EXACT if remainder == 0 else Case.NONZERO_REMAINDER
    return GridSplit(
        value=parsed_value,
        width=parsed_width,
        convention=parsed_convention,
        whole=whole,
        remainder=remainder,
        status=Status.OK,
        case=case,
        requested_convention=requested,
    )


def _invalid_evaluation(
    value: Any,
    width: Any,
    convention: Any,
    status: Status,
    case: Case,
    *,
    generation: int,
    evaluation_id: str,
) -> Evaluation:
    split = GridSplit(
        value=value,
        width=width,
        convention=None,
        whole=None,
        remainder=None,
        status=status,
        case=case,
        requested_convention=convention,
    )
    return Evaluation(
        value=value,
        width=width,
        convention=None,
        status=status,
        case=case,
        result=split,
        facts=split.facts,
        generation=generation,
        evaluation_id=evaluation_id,
        requested_convention=convention,
    )


def convert(
    value: Any,
    width: Any,
    convention: Any = Convention.EUCLIDEAN,
    *,
    mode: Any = None,
) -> GridSplit:
    """Split ``value`` into whole and remainder cells.

    ``convention`` (or its keyword alias ``mode``) accepts a
    :class:`Convention` or any recognised spelling such as ``"euclidean"``,
    ``"ediv"``, ``"truncated"`` or ``"tdiv"``.
    """
    if mode is not None:
        convention = mode
    return _split(value, width, convention)


def split(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def split_grid(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def split_sample_delta(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def sample_delta_to_grid(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def delta_to_grid(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def split_delta(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def sample_delta(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def whole_and_remainder(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def convert_sample_delta(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def sample_to_grid(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def to_grid(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def grid_split(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> GridSplit:
    return convert(value, width, convention, **kwargs)


def convert_euclidean(value: Any, width: Any) -> GridSplit:
    return convert(value, width, Convention.EUCLIDEAN)


def convert_truncated(value: Any, width: Any) -> GridSplit:
    return convert(value, width, Convention.TRUNCATED)


def euclidean_divmod(value: Any, width: Any) -> tuple[Optional[int], Optional[int]]:
    return convert(value, width, Convention.EUCLIDEAN).as_tuple()


def truncated_divmod(value: Any, width: Any) -> tuple[Optional[int], Optional[int]]:
    return convert(value, width, Convention.TRUNCATED).as_tuple()


def convert_tuple(
    value: Any,
    width: Any,
    convention: Any = Convention.EUCLIDEAN,
    *,
    mode: Any = None,
) -> tuple[Optional[int], Optional[int]]:
    return convert(value, width, convention, mode=mode).as_tuple()


convert_pair = convert_tuple
divmod_convention = convert_tuple


def ediv(value: Any, width: Any) -> Optional[int]:
    return convert(value, width, Convention.EUCLIDEAN).whole


def emod(value: Any, width: Any) -> Optional[int]:
    return convert(value, width, Convention.EUCLIDEAN).remainder


def tdiv(value: Any, width: Any) -> Optional[int]:
    return convert(value, width, Convention.TRUNCATED).whole


def tmod(value: Any, width: Any) -> Optional[int]:
    return convert(value, width, Convention.TRUNCATED).remainder


def whole_grid(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> Optional[int]:
    return convert(value, width, convention, **kwargs).whole


def remainder_grid(
    value: Any, width: Any, convention: Any = Convention.EUCLIDEAN, **kwargs: Any
) -> Optional[int]:
    return convert(value, width, convention, **kwargs).remainder


def convert_both(value: Any, width: Any) -> tuple[GridSplit, GridSplit]:
    """Return both conventions, even when their ``(whole, remainder)`` agree."""
    return (
        convert(value, width, Convention.EUCLIDEAN),
        convert(value, width, Convention.TRUNCATED),
    )


split_both = convert_both
split_conventions = convert_both


def classify(
    value: Any,
    width: Any,
    convention: Any = Convention.EUCLIDEAN,
    *,
    mode: Any = None,
) -> Case:
    return convert(value, width, convention, mode=mode).case


classification = classify
outcome = classify


def facts(
    value: Any,
    width: Any = None,
    convention: Any = Convention.EUCLIDEAN,
    *,
    mode: Any = None,
) -> ConventionFacts:
    """Convention obligations for an arbitrary input."""
    if isinstance(value, (GridSplit, Evaluation)) and width is None:
        return value.facts
    return convert(value, width, convention, mode=mode).facts


def convention_facts(
    value: Any,
    width: Any,
    convention: Any = Convention.EUCLIDEAN,
    **kwargs: Any,
) -> ConventionFacts:
    return facts(value, width, convention, **kwargs)


def get_facts(
    value: Any,
    width: Any,
    convention: Any = Convention.EUCLIDEAN,
    **kwargs: Any,
) -> ConventionFacts:
    return facts(value, width, convention, **kwargs)


facts_for = facts
facts_for_input = facts
convention_obligations = facts


def readback(
    whole: Any, remainder: Any = None, width: Any = None
) -> Optional[int]:
    """Restore a measurement from a whole/remainder pair.

    For a positive legal width this is the ordinary ``whole * width + remainder``
    readback.  Invalid or zero-width inputs return ``None`` rather than raising.
    """
    if (
        isinstance(whole, (GridSplit, Evaluation))
        and remainder is None
        and width is None
    ):
        return whole.measurement
    parsed_whole = _as_int(whole)
    parsed_remainder = _as_int(remainder)
    parsed_width = _as_int(width)
    if (
        parsed_whole is None
        or parsed_remainder is None
        or parsed_width is None
        or parsed_width == 0
    ):
        return None
    return parsed_whole * parsed_width + parsed_remainder


read_back = readback
reconstruct = readback
restore = readback
measurement = readback
read_measurement = readback
restore_measurement = readback
to_measurement = readback
from_grid = readback


def readback_strict(whole: Any, remainder: Any, width: Any) -> int:
    result = readback(whole, remainder, width)
    if result is None:
        raise ValueError("invalid whole/remainder/width readback")
    return result


def reconstruct_split(split: GridSplit) -> Optional[int]:
    return split.reconstructed


def same_measurement(
    left: GridSplit | Evaluation, right: GridSplit | Evaluation
) -> bool:
    left_value = left.measurement
    right_value = right.measurement
    return left_value is not None and left_value == right_value


def readback_positive(whole: Any, remainder: Any, width: Any) -> int:
    """The positive-width readback, preserved for existing callers."""
    return readback_strict(whole, remainder, width)


@dataclass(frozen=True)
class Candidate:
    """One convention's candidate split, retaining its convention label."""

    convention: Convention
    result: GridSplit

    @property
    def whole(self) -> Optional[int]:
        return self.result.whole

    @property
    def remainder(self) -> Optional[int]:
        return self.result.remainder

    @property
    def measurement(self) -> Optional[int]:
        return self.result.measurement

    def __iter__(self) -> Iterator[Optional[int]]:
        yield self.whole
        yield self.remainder


def candidates(value: Any, width: Any) -> tuple[Candidate, Candidate]:
    euclidean, truncated = convert_both(value, width)
    return (
        Candidate(Convention.EUCLIDEAN, euclidean),
        Candidate(Convention.TRUNCATED, truncated),
    )


candidate_splits = candidates
all_conventions = candidates


class GridEvaluator:
    """Stateful evaluator whose provenance tokens are fresh for every call."""

    def __init__(self, name: str = "sampling-grid") -> None:
        self.name = name
        self._generation = 0
        self._lock = threading.Lock()

    def _next(self) -> tuple[int, str]:
        with self._lock:
            self._generation += 1
            generation = self._generation
        return generation, f"{self.name}:{generation}"

    def evaluate(
        self,
        value: Any,
        width: Any,
        convention: Any = Convention.EUCLIDEAN,
        *,
        mode: Any = None,
    ) -> Evaluation:
        if mode is not None:
            convention = mode
        generation, evaluation_id = self._next()
        split = convert(value, width, convention)
        return Evaluation(
            value=split.value,
            width=split.width,
            convention=split.convention,
            status=split.status,
            case=split.case,
            result=split,
            facts=split.facts,
            generation=generation,
            evaluation_id=evaluation_id,
            requested_convention=convention,
        )

    def evaluate_many(
        self,
        items: Iterable[Any],
        width: Any = None,
        convention: Any = Convention.EUCLIDEAN,
    ) -> BatchResult:
        if isinstance(items, dict):
            items = [items]
        results: list[Evaluation] = []
        for item in items:
            try:
                value, item_width, item_convention = _coerce_item(
                    item, width, convention
                )
                results.append(
                    self.evaluate(value, item_width, item_convention)
                )
            except Exception:
                generation, evaluation_id = self._next()
                results.append(
                    _invalid_evaluation(
                        getattr(item, "value", item),
                        getattr(item, "width", width),
                        convention,
                        Status.INVALID,
                        Case.INVALID,
                        generation=generation,
                        evaluation_id=evaluation_id,
                    )
                )
        return BatchResult(results)

    def facts(
        self,
        value: Any,
        width: Any,
        convention: Any = Convention.EUCLIDEAN,
        *,
        mode: Any = None,
    ) -> ConventionFacts:
        if mode is not None:
            convention = mode
        return facts(value, width, convention)

    def reset(self) -> None:
        with self._lock:
            self._generation = 0


def _coerce_item(
    item: Any, default_width: Any, default_convention: Any
) -> tuple[Any, Any, Any]:
    if isinstance(item, dict):
        value = next(
            (
                item[key]
                for key in (
                    "value",
                    "delta",
                    "sample_delta",
                    "sampleDelta",
                    "sampleDifference",
                    "difference",
                    "dividend",
                    "n",
                    "x",
                )
                if key in item
            ),
            None,
        )
        width = next(
            (
                item[key]
                for key in (
                    "width",
                    "grid_width",
                    "gridWidth",
                    "bin_width",
                    "binWidth",
                    "divisor",
                    "m",
                    "w",
                )
                if key in item
            ),
            default_width,
        )
        convention = next(
            (
                item[key]
                for key in (
                    "convention",
                    "divisionConvention",
                    "mode",
                    "division",
                )
                if key in item
            ),
            default_convention,
        )
        return value, width, convention
    if isinstance(item, (tuple, list)):
        if len(item) == 2:
            return item[0], item[1], default_convention
        if len(item) == 3:
            return item[0], item[1], item[2]
    if hasattr(item, "value") and hasattr(item, "width"):
        return (
            getattr(item, "value"),
            getattr(item, "width"),
            getattr(item, "convention", default_convention),
        )
    return item, default_width, default_convention


_default_evaluator = GridEvaluator()


def evaluate(
    value: Any,
    width: Any,
    convention: Any = Convention.EUCLIDEAN,
    *,
    mode: Any = None,
) -> Evaluation:
    return _default_evaluator.evaluate(value, width, convention, mode=mode)


evaluate_value = evaluate
evaluate_conversion = evaluate
evaluate_grid = evaluate


def evaluate_many(
    items: Iterable[Any],
    width: Any = None,
    convention: Any = Convention.EUCLIDEAN,
) -> BatchResult:
    if isinstance(items, dict):
        items = [items]
    return _default_evaluator.evaluate_many(items, width, convention)


evaluate_batch = evaluate_many
run_batch = evaluate_many
batch = evaluate_many
evaluate_record = evaluate
evaluate_records = evaluate_many
run_evaluations = evaluate_many
process_batch = evaluate_many


def facts_batch(
    items: Iterable[Any],
    width: Any = None,
    convention: Any = Convention.EUCLIDEAN,
) -> list[ConventionFacts]:
    return [item.facts for item in evaluate_many(items, width, convention)]


def reset_evaluator() -> None:
    _default_evaluator.reset()


# Convenient enum aliases used by downstream code and tests.
DivisionConvention = Convention
ConventionKind = Convention
EuclideanConvention = Convention
TruncatedConvention = Convention
Euclidean = Convention
Truncated = Convention
EvalStatus = Status
ConversionStatus = Status
GridStatus = Status
StatusKind = Status
ConversionResult = GridSplit
GridResult = GridSplit
GridConversion = GridSplit
SampleGrid = GridSplit
SampleGridResult = GridSplit
SplitResult = GridSplit
GridPosition = GridSplit
WholeRemainder = GridSplit
DivisionResult = GridSplit
EvalResult = Evaluation
EvaluationResult = Evaluation
DivisionFacts = ConventionFacts
Facts = ConventionFacts
Evaluator = GridEvaluator
GridConverter = GridEvaluator
GridConversionEvaluator = GridEvaluator
SamplingGridConverter = GridEvaluator
SampleGridConverter = GridEvaluator
Converter = GridEvaluator

EUCLIDEAN = Convention.EUCLIDEAN
TRUNCATED = Convention.TRUNCATED
EUCLID = Convention.EUCLIDEAN
TRUNC = Convention.TRUNCATED
EDIV = Convention.EUCLIDEAN
TDIV = Convention.TRUNCATED
LEAN = Convention.EUCLIDEAN
LEAN_TRUNCATED = Convention.TRUNCATED

OK = Status.OK
INVALID = Status.INVALID
ZERO_WIDTH = Status.ZERO_WIDTH
UNKNOWN = Status.UNKNOWN

EXACT = Case.EXACT
NONZERO_REMAINDER = Case.NONZERO_REMAINDER

__all__ = [
    "MAX_EVIDENCE_BYTES",
    "Convention",
    "DivisionConvention",
    "ConventionKind",
    "EuclideanConvention",
    "TruncatedConvention",
    "Euclidean",
    "Truncated",
    "Status",
    "EvalStatus",
    "ConversionStatus",
    "GridStatus",
    "StatusKind",
    "Case",
    "DivisionCase",
    "ConventionCase",
    "GridSplit",
    "ConversionResult",
    "GridResult",
    "GridConversion",
    "SampleGrid",
    "SampleGridResult",
    "SplitResult",
    "GridPosition",
    "WholeRemainder",
    "DivisionResult",
    "ConventionFacts",
    "Evaluation",
    "EvalResult",
    "EvaluationResult",
    "DivisionFacts",
    "Facts",
    "BatchResult",
    "GridEvaluator",
    "Evaluator",
    "GridConverter",
    "GridConversionEvaluator",
    "SamplingGridConverter",
    "SampleGridConverter",
    "Converter",
    "Candidate",
    "parse_convention",
    "is_valid_width",
    "valid_width",
    "convert",
    "split",
    "split_grid",
    "split_sample_delta",
    "sample_delta_to_grid",
    "delta_to_grid",
    "split_delta",
    "sample_delta",
    "whole_and_remainder",
    "convert_sample_delta",
    "sample_to_grid",
    "to_grid",
    "grid_split",
    "convert_euclidean",
    "convert_truncated",
    "euclidean_divmod",
    "truncated_divmod",
    "convert_tuple",
    "convert_pair",
    "divmod_convention",
    "ediv",
    "emod",
    "tdiv",
    "tmod",
    "whole_grid",
    "remainder_grid",
    "convert_both",
    "split_both",
    "split_conventions",
    "candidates",
    "candidate_splits",
    "all_conventions",
    "classify",
    "classification",
    "outcome",
    "facts",
    "convention_facts",
    "get_facts",
    "facts_for",
    "facts_for_input",
    "convention_obligations",
    "facts_batch",
    "readback",
    "read_back",
    "reconstruct",
    "restore",
    "measurement",
    "read_measurement",
    "restore_measurement",
    "to_measurement",
    "from_grid",
    "readback_strict",
    "readback_positive",
    "reconstruct_split",
    "same_measurement",
    "evaluate",
    "evaluate_value",
    "evaluate_conversion",
    "evaluate_grid",
    "evaluate_many",
    "evaluate_batch",
    "run_batch",
    "batch",
    "evaluate_record",
    "evaluate_records",
    "run_evaluations",
    "process_batch",
    "reset_evaluator",
    "EUCLIDEAN",
    "TRUNCATED",
    "EUCLID",
    "TRUNC",
    "EDIV",
    "TDIV",
    "LEAN",
    "LEAN_TRUNCATED",
    "OK",
    "INVALID",
    "ZERO_WIDTH",
    "UNKNOWN",
    "EXACT",
    "NONZERO_REMAINDER",
    "main",
]


def main(argv: Optional[list[str]] = None) -> int:
    """Small JSON/CLI front end used by the local exercise.

    Examples::

        python -m leanclient.sampling -7 3 --convention euclidean
        echo '[{"value": -7, "width": 3, "convention": "tdiv"}]' |
            python -m leanclient.sampling --json
    """
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("value", nargs="?", type=int)
    parser.add_argument("width", nargs="?", type=int)
    parser.add_argument(
        "--convention",
        "--mode",
        dest="convention",
        default="euclidean",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="read a JSON list of records from stdin",
    )
    args = parser.parse_args(argv)

    if args.json or args.value is None:
        payload = json.load(sys.stdin)
        records = (
            payload.get("records", payload)
            if isinstance(payload, dict)
            else payload
        )
        batch = evaluate_many(records, convention=args.convention)
        sys.stdout.write(batch.evidence + "\n")
        return 0
    if args.width is None:
        parser.error("width is required")
    result = convert(args.value, args.width, args.convention)
    sys.stdout.write(json.dumps(result.to_dict(), separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
