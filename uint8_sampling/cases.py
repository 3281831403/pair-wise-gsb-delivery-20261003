"""Deterministic local case plan and independent provenance witnesses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .model import CASE_COUNT, MODULUS

DEFAULT_WINDOW_START = 245
DEFAULT_ADDEND = 10


@dataclass(frozen=True)
class CaseSpec:
    case_id: str
    sequence: int
    a: int
    b: int
    group: str
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "sequence": self.sequence,
            "a": self.a,
            "b": self.b,
            "group": self.group,
            "description": self.description,
        }


@dataclass(frozen=True)
class WitnessSpec:
    witness_id: str
    a: int
    b: int
    role: str
    provenance: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "witness_id": self.witness_id,
            "a": self.a,
            "b": self.b,
            "role": self.role,
            "provenance": self.provenance,
        }


def _case_description(a: int, b: int) -> str:
    if (a, b) == (7, 10):
        return "Prompt ordinary calculation: 7 + 10 agrees with natural addition."
    if (a, b) == (245, 10):
        return "Maximum representable reading: 245 + 10 = 255."
    if (a, b) == (246, 10):
        return "Exact first rollover: 246 + 10 = 256 reads zero and carries."
    if (a, b) == (250, 10):
        return "Prompt wrap: 250 + 10 = 260 reads four and carries."
    if a == 255 and b == 10:
        return "High-byte crossing in the consecutive window."
    return f"Consecutive eight-bit window input: {a} + {b}."


def generate_case_plan(
    count: int = CASE_COUNT,
    start: int = DEFAULT_WINDOW_START,
    addend: int = DEFAULT_ADDEND,
) -> list[CaseSpec]:
    """Generate ordered consecutive UInt8 window cases.

    The default 160-case circular window starts at 245 and advances through
    255, wraps modulo 256, and ends at 148.  It therefore contains 7 + 10,
    the 255 reading boundary, the 256 exact-rollover boundary, and the
    250 + 10 -> 4 prompt case in one deterministic sequence.
    """

    if isinstance(count, bool) or not isinstance(count, int):
        raise TypeError("count must be an integer")
    if count <= 0:
        raise ValueError("count must be positive")
    if not 0 <= start < MODULUS:
        raise ValueError("start must be a UInt8 value")
    if not 0 <= addend < MODULUS:
        raise ValueError("addend must be a UInt8 value")

    return [
        CaseSpec(
            case_id=f"case-{index + 1:03d}",
            sequence=index,
            a=(start + index) % MODULUS,
            b=addend,
            group="consecutive-u8-window",
            description=_case_description((start + index) % MODULUS, addend),
        )
        for index in range(count)
    ]


def canonical_witnesses() -> list[WitnessSpec]:
    """Fixed independent sources used by public dual-provenance reports."""

    return [
        WitnessSpec(
            "witness-raw-four-4-0",
            4,
            0,
            "legitimate_raw_reading",
            "The device directly receives or produces the legal raw eight-bit value 4; no addition crossed 256.",
        ),
        WitnessSpec(
            "witness-raw-four-2-2",
            2,
            2,
            "alternative_no_carry_origin",
            "Another natural source 2 + 2 = 4 whose finite-width reading is also 4.",
        ),
        WitnessSpec(
            "witness-zero-0-0",
            0,
            0,
            "legitimate_raw_zero",
            "The raw reading zero has a no-carry origin 0 + 0.",
        ),
        WitnessSpec(
            "witness-max-byte-255-0",
            255,
            0,
            "maximum_uint8_value",
            "The maximum representable UInt8 reading 255 is available without a carry.",
        ),
        WitnessSpec(
            "witness-raw-seventeen-16-1",
            16,
            1,
            "ordinary_natural_result",
            "A second no-carry origin for reading 17 besides the prompt's 7 + 10.",
        ),
        WitnessSpec(
            "witness-wrap-seventeen-246-27",
            246,
            27,
            "carry_origin_same_low_reading",
            "246 + 27 = 273; the low byte is 17 while the carry flag is set.",
        ),
        WitnessSpec(
            "witness-raw-residue-254-254-0",
            254,
            0,
            "high_no_carry_reading",
            "Reading 254 has a direct no-carry source 254 + 0.",
        ),
        WitnessSpec(
            "witness-max-sum-255-255",
            255,
            255,
            "maximum_two_uint8_sum",
            "255 + 255 = 510; the device reads 254 and the carry total is maximal.",
        ),
    ]


def dual_group_definitions() -> list[dict[str, Any]]:
    """Declarative groups pairing equal readings with different carry state."""

    return [
        {
            "group_id": "reading-0-exact-rollover",
            "kind": "carry_ambiguity",
            "reading": 0,
            "title_zh": "读数 0：原始零与恰好回卷",
            "description_zh": "同一读数 0 可来自原始 0 + 0（无进位，总量 0），也可来自 246 + 10 = 256（有进位，总量 256，低字节为 0）。",
            "source_refs": [
                {"collection": "witnesses", "id": "witness-zero-0-0"},
                {"collection": "cases", "id": "case-002"},
            ],
        },
        {
            "group_id": "reading-4-prompt-ambiguity",
            "kind": "carry_ambiguity",
            "reading": 4,
            "title_zh": "读数 4：合法原始四与 250+10 回卷",
            "description_zh": "同一读数 4 可来自合法原始值 4 + 0（无进位，总量 4），也可来自 250 + 10 = 260（有进位，总量 260，低字节为 4）。",
            "source_refs": [
                {"collection": "witnesses", "id": "witness-raw-four-4-0"},
                {"collection": "cases", "id": "case-006"},
            ],
        },
        {
            "group_id": "reading-17-natural-and-wrap",
            "kind": "carry_ambiguity",
            "reading": 17,
            "title_zh": "读数 17：7+10 与另一组进位来路",
            "description_zh": "读数 17 的普通来路是提示中的 7 + 10；246 + 27 = 273 则以进位方式得到相同低字节 17。",
            "source_refs": [
                {"collection": "cases", "id": "case-019"},
                {"collection": "witnesses", "id": "witness-wrap-seventeen-246-27"},
            ],
        },
        {
            "group_id": "reading-254-high-residue",
            "kind": "carry_ambiguity",
            "reading": 254,
            "title_zh": "读数 254：高位普通值与最大和回卷",
            "description_zh": "读数 254 可来自 254 + 0；255 + 255 = 510 发生进位后，机器低字节同样是 254。",
            "source_refs": [
                {"collection": "witnesses", "id": "witness-raw-residue-254-254-0"},
                {"collection": "witnesses", "id": "witness-max-sum-255-255"},
            ],
        },
        {
            "group_id": "reading-255-maximum-unique",
            "kind": "boundary_uniqueness",
            "reading": 255,
            "title_zh": "读数 255：最大可表示值的边界唯一性",
            "description_zh": "两个 UInt8 相加的进位总量只可能是 256..510，对应低字节 0..254；因此读数 255 只能由无进位的最大可表示结果产生。",
            "source_refs": [
                {"collection": "cases", "id": "case-001"},
                {"collection": "witnesses", "id": "witness-max-byte-255-0"},
            ],
        },
    ]
