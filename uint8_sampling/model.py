"""Pure domain model for eight-bit addition and wrap state."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

WIDTH = 8
MODULUS = 1 << WIDTH
MAX_VALUE = MODULUS - 1
CASE_COUNT = 160
TIME_BUDGET_SECONDS = 12.0
ARCHIVE_LIMIT_BYTES = 16 * 1024 * 1024
SCHEMA_VERSION = "uint8-sampling-wrap-report/v1"


class Region(str, Enum):
    """The three mutually exclusive report regions."""

    ORDINARY_SMALL = "ordinary_small"
    MAX_REPRESENTABLE = "max_representable"
    ROLLOVER = "rollover"


REGION_CODES: Mapping[Region, int] = {
    Region.ORDINARY_SMALL: 0,
    Region.MAX_REPRESENTABLE: 1,
    Region.ROLLOVER: 2,
}

REGION_LABELS_ZH: Mapping[Region, str] = {
    Region.ORDINARY_SMALL: "普通小输入",
    Region.MAX_REPRESENTABLE: "最大可表示值",
    Region.ROLLOVER: "进位回卷",
}


class Uint8DomainError(ValueError):
    """Raised when an input or observation violates the eight-bit domain."""


def validate_byte(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Uint8DomainError(f"{name} must be an integer, got {type(value).__name__}")
    if not 0 <= value <= MAX_VALUE:
        raise Uint8DomainError(f"{name} must be in [0, {MAX_VALUE}], got {value}")
    return value


@dataclass(frozen=True)
class Observation:
    """Independent meanings of one eight-bit addition."""

    a: int
    b: int
    reading: int
    total: int
    carry: bool
    region: Region
    boundary_tag: str

    @property
    def carry_count(self) -> int:
        return int(self.carry)

    @property
    def reading_hex(self) -> str:
        return f"0x{self.reading:02X}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "a": self.a,
            "b": self.b,
            "reading": self.reading,
            "reading_hex": self.reading_hex,
            "total": self.total,
            "carry": self.carry,
            "carry_count": self.carry_count,
            "region": self.region.value,
            "region_zh": REGION_LABELS_ZH[self.region],
            "boundary_tag": self.boundary_tag,
        }


def classify_region(reading: int, carry: bool) -> Region:
    if carry:
        return Region.ROLLOVER
    if reading == MAX_VALUE:
        return Region.MAX_REPRESENTABLE
    return Region.ORDINARY_SMALL


def boundary_tag_for(reading: int, total: int, carry: bool, region: Region) -> str:
    if carry and reading == 0 and total == MODULUS:
        return "exact_rollover_zero"
    if region is Region.MAX_REPRESENTABLE:
        return "max_representable_reading"
    if carry:
        return "nonzero_wrap"
    return "ordinary_no_carry"


def observe(a: int, b: int) -> Observation:
    """Compute the device reading, carry flag, and original natural total."""

    left = validate_byte("a", a)
    right = validate_byte("b", b)
    total = left + right
    reading = total % MODULUS
    carry = total >= MODULUS
    region = classify_region(reading, carry)
    return Observation(
        a=left,
        b=right,
        reading=reading,
        total=total,
        carry=carry,
        region=region,
        boundary_tag=boundary_tag_for(reading, total, carry, region),
    )


def verify_observation_invariants(observation: Observation) -> dict[str, bool]:
    """Independently check the three-channel decomposition."""

    validate_byte("observation.a", observation.a)
    validate_byte("observation.b", observation.b)
    checks = {
        "modular_reading": observation.reading == observation.total % MODULUS,
        "reading_in_uint8": 0 <= observation.reading <= MAX_VALUE,
        "carry_threshold": observation.carry == (observation.total >= MODULUS),
        "carry_is_binary": observation.carry_count in (0, 1),
        "total_reconstruction": (
            observation.total
            == observation.reading + MODULUS * observation.carry_count
        ),
        "region_classification": (
            observation.region
            is classify_region(observation.reading, observation.carry)
        ),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise Uint8DomainError(f"observation invariants failed: {', '.join(failed)}")
    return checks


def exhaustive_model_check() -> dict[str, Any]:
    """Check all 65,536 ordered UInt8 pairs with the pure Python oracle."""

    pair_count = 0
    reading_carry_values: dict[int, set[bool]] = {r: set() for r in range(MODULUS)}
    for a in range(MODULUS):
        for b in range(MODULUS):
            pair_count += 1
            total = a + b
            reading = total % MODULUS
            carry = total >= MODULUS
            assert reading == total % MODULUS
            assert total == reading + MODULUS * int(carry)
            assert classify_region(reading, carry) == observe(a, b).region
            reading_carry_values[reading].add(carry)

    ambiguous_readings = [
        reading
        for reading, carries in reading_carry_values.items()
        if carries == {False, True}
    ]
    max_reading_carries = reading_carry_values[MAX_VALUE]
    return {
        "status": "verified",
        "ordered_pairs": pair_count,
        "ambiguous_reading_count": len(ambiguous_readings),
        "ambiguous_readings": ambiguous_readings,
        "max_representable_reading_carry_values": sorted(
            value for value in max_reading_carries
        ),
        "same_reading_state_map": {
            str(reading): {
                "no_carry_total": reading,
                "carry_total": reading + MODULUS
                if reading <= MAX_VALUE - 1
                else None,
                "carry_possible": reading <= MAX_VALUE - 1,
            }
            for reading in range(MODULUS)
        },
    }
