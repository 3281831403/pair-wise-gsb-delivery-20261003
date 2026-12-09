"""Pure-Python multiplicity oracle and value-set-only diagnosis.

The oracle is intentionally independent of Lean: it gives the expected
classification and per-point counts that the Pantograph/Lean checks must
confirm.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from typing import Iterable

from .dataset import Group

ACCEPTED = "accepted"
REJECTED = "rejected"

CLASS_NORMAL = "normal"
CLASS_REJECTED = "rejected"

KIND_PERMUTATION = "permutation"
KIND_MULTIPLICITY_MISMATCH = "multiplicity_mismatch_same_set"
KIND_VALUE_SET_MISMATCH = "value_set_mismatch"

DIAGNOSIS_INCOMPLETE = "incomplete"
DIAGNOSIS_REJECTED = "rejected"


@dataclass(frozen=True)
class PointVerdict:
    value: int
    count_a: int
    count_b: int
    absent_a: bool
    absent_b: bool

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Verdict:
    group_id: str
    status: str
    kind: str
    set_equal: bool
    counts_equal: bool
    points: tuple[PointVerdict, ...]

    @property
    def result_class(self) -> str:
        return CLASS_NORMAL if self.status == ACCEPTED else CLASS_REJECTED

    def differing_points(self) -> tuple[PointVerdict, ...]:
        return tuple(p for p in self.points if p.count_a != p.count_b)


def evaluate(group: Group) -> Verdict:
    counts_a = Counter(group.a)
    counts_b = Counter(group.b)
    set_a = set(group.a)
    set_b = set(group.b)
    counts_equal = counts_a == counts_b
    set_equal = set_a == set_b

    if counts_equal:
        status = ACCEPTED
        kind = KIND_PERMUTATION
    elif set_equal:
        status = REJECTED
        kind = KIND_MULTIPLICITY_MISMATCH
    else:
        status = REJECTED
        kind = KIND_VALUE_SET_MISMATCH

    points = tuple(
        PointVerdict(
            value=value,
            count_a=counts_a.get(value, 0),
            count_b=counts_b.get(value, 0),
            absent_a=value not in set_a,
            absent_b=value not in set_b,
        )
        for value in group.probes
    )
    return Verdict(group.group_id, status, kind, set_equal, counts_equal, points)


@dataclass(frozen=True)
class SetOnlyDiagnosis:
    status: str
    code: str
    conclusion: str
    set_a: tuple[int, ...]
    set_b: tuple[int, ...]
    witness: dict | None
    required_information: tuple[str, ...]

    def to_dict(self) -> dict:
        return asdict(self)


def diagnose_set_only(set_a: Iterable[int], set_b: Iterable[int]) -> SetOnlyDiagnosis:
    """Diagnose a request that only provides the two value sets.

    Different sets are a sound rejection (permutations preserve membership).
    Equal sets are insufficient: multiplicities may differ, so the answer is
    an explicit ``incomplete`` diagnosis with the 2/5 witness and the extra
    information required.
    """
    left = tuple(sorted(set(set_a)))
    right = tuple(sorted(set(set_b)))
    if set(left) != set(right):
        return SetOnlyDiagnosis(
            status=DIAGNOSIS_REJECTED,
            code="SET_MISMATCH_SUFFICIENT",
            conclusion=(
                "The value sets differ. Every positional rearrangement "
                "preserves membership, so the lists cannot be rearrangements."
            ),
            set_a=left,
            set_b=right,
            witness=None,
            required_information=(),
        )
    return SetOnlyDiagnosis(
        status=DIAGNOSIS_INCOMPLETE,
        code="SET_ONLY_EQUAL_INSUFFICIENT",
        conclusion=(
            "The value sets are equal, but value-set information does not "
            "determine duplicate multiplicities. The rearrangement step "
            "cannot be decided from this input alone."
        ),
        set_a=left,
        set_b=right,
        witness={
            "value_set": [2, 5],
            "list_a": [2, 5],
            "list_b": [2, 5, 5],
            "multiplicity_at_5": {"list_a": 1, "list_b": 2},
            "result": "not a rearrangement",
        },
        required_information=(
            "the full lists (order irrelevant to the check)",
            "or a per-value multiplicity/count map for both lists",
        ),
    )
