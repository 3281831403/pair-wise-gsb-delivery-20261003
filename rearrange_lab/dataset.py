"""Deterministic local dataset for the rearrangement check.

The canonical batch contains exactly 200 input groups. Every group carries
duplicate-bearing lists (the distinct-only demo from the lecture missed the
defect), and the first eight groups are curated ``2``/``5`` regression and
name-collision cases. The remaining groups are generated with a fixed seed
and balanced across the four coverage families.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Sequence

CURATED_SEED = 20261210

VALUE_POOL: tuple[int, ...] = (2, 5, 7, 11, 13)
OTHER_VALUE_POOL: tuple[int, ...] = (17, 19, 23)
ABSENT_VALUE_POOL: tuple[int, ...] = (11, 13, 17)
ABSENT_SENTINELS: tuple[int, ...] = (97, 99)


@dataclass(frozen=True)
class Group:
    """One input group: two lists that share the element namespace locally."""

    group_id: str
    family: str
    a: tuple[int, ...]
    b: tuple[int, ...]
    probes: tuple[int, ...]
    tags: tuple[str, ...] = ()
    note: str = ""


def group_id(index: int) -> str:
    return f"G{index:04d}"


def namespace_for(group: Group) -> str:
    return f"Group_{int(group.group_id[1:]):04d}"


def lean_list(values: Sequence[int]) -> str:
    return "[" + ", ".join(str(int(v)) for v in values) + "]"


def _shuffled(rng: random.Random, values: Sequence[int]) -> tuple[int, ...]:
    result = list(values)
    rng.shuffle(result)
    return tuple(result)


CURATED_GROUPS: tuple[Group, ...] = (
    Group(
        "G0001",
        "demo_two_five_drop_duplicate",
        (2, 5),
        (2, 5, 5),
        (2, 5, 97),
        ("headline", "same_set", "duplicate_omitted", "rejected"),
        "[2,5] vs [2,5,5]: same value set {2,5}, counts of 5 are 1 and 2",
    ),
    Group(
        "G0002",
        "demo_two_five_balanced",
        (2, 5, 2),
        (2, 2, 5),
        (2, 5, 97),
        ("headline", "duplicates_preserved", "accepted"),
        "[2,5,2] vs [2,2,5]: identical multiplicities, shuffled positions",
    ),
    Group(
        "G0003",
        "demo_two_five_four_copies",
        (2, 5, 2, 5),
        (5, 2, 5, 2),
        (2, 5),
        ("headline", "duplicates_preserved", "accepted"),
        "four copies of 2 and 5 in both lists, different positions",
    ),
    Group(
        "G0004",
        "name_collision_beta",
        (2, 5),
        (2, 5, 5),
        (2, 5),
        ("name_collision", "same_set", "rejected"),
        "Reuses local names left/right and values 2/5 exactly like G0001; "
        "results must stay attributed to G0004",
    ),
    Group(
        "G0005",
        "name_collision_alpha",
        (2, 5, 2),
        (2, 2, 5),
        (2, 5),
        ("name_collision", "accepted"),
        "Reuses local names left/right and values 2/5 exactly like G0002; "
        "results must stay attributed to G0005",
    ),
    Group(
        "G0006",
        "target_missing_everywhere",
        (11, 13, 17, 13),
        (17, 13, 11, 13),
        (2, 5, 99),
        ("absent_target", "accepted"),
        "Lists use 11/13/17 with a duplicated 13; probes 2, 5 and 99 are absent (count 0)",
    ),
    Group(
        "G0007",
        "value_set_mismatch",
        (2, 5),
        (2, 3, 2),
        (2, 5, 3, 97),
        ("set_mismatch", "duplicate", "rejected"),
        "Value sets {2,5} and {2,3} differ; B also duplicates 2",
    ),
    Group(
        "G0008",
        "same_set_three_values",
        (2, 5, 7),
        (7, 5, 5, 2),
        (2, 5, 7),
        ("same_set", "multiplicity_mismatch", "rejected"),
        "Same set {2,5,7}; count of 5 changes from 1 to 2",
    ),
)


def _build_permutation(index: int, rng: random.Random) -> Group:
    length = rng.randint(4, 9)
    left = [rng.choice(VALUE_POOL) for _ in range(length)]
    left[1] = left[0]  # guarantee a repeated occurrence
    left = _shuffled(rng, left)
    right = _shuffled(rng, left)
    present = sorted(set(left))
    probes = tuple(present[:3]) + (ABSENT_SENTINELS[0],)
    return Group(
        group_id(index),
        "perm_duplicates",
        left,
        right,
        probes,
        ("duplicates", "accepted"),
        "Right list is a position permutation preserving every multiplicity",
    )


def _build_multiplicity_mismatch(index: int, rng: random.Random) -> Group:
    values = rng.sample([2, 5, 7, 11], rng.randint(2, 4))
    counts = {value: rng.randint(1, 3) for value in values}
    if all(count == 1 for count in counts.values()):
        counts[values[0]] = 2  # guarantee a duplicate-bearing side
    left: list[int] = []
    for value in values:
        left.extend([value] * counts[value])
    changed = rng.randrange(len(values))
    target = values[changed]
    right_counts = dict(counts)
    if counts[target] >= 2 and rng.random() < 0.7:
        right_counts[target] = counts[target] - 1  # drop one duplicate item
    else:
        right_counts[target] = counts[target] + rng.randint(1, 2)
    right: list[int] = []
    for value in values:
        right.extend([value] * right_counts[value])
    return Group(
        group_id(index),
        "multiplicity_mismatch_same_set",
        _shuffled(rng, left),
        _shuffled(rng, right),
        tuple(values),
        ("same_set", "multiplicity_mismatch", "rejected"),
        "Same value set; one duplicate occurrence is dropped or added",
    )


def _build_value_set_mismatch(index: int, rng: random.Random) -> Group:
    left_values = rng.sample(VALUE_POOL, rng.randint(2, 3))
    right_values = list(left_values)
    replace_at = rng.randrange(len(right_values))
    replacement = rng.choice(
        [value for value in OTHER_VALUE_POOL if value not in right_values]
    )
    right_values[replace_at] = replacement

    def expand(values: list[int]) -> tuple[int, ...]:
        counts = {value: rng.randint(1, 3) for value in values}
        counts[values[0]] = max(2, counts[values[0]])
        expanded: list[int] = []
        for value in values:
            expanded.extend([value] * counts[value])
        return _shuffled(rng, expanded)

    left = expand(left_values)
    right = expand(right_values)
    union = sorted(set(left) | set(right))
    return Group(
        group_id(index),
        "value_set_mismatch",
        left,
        right,
        tuple(union[:4]),
        ("set_mismatch", "rejected"),
        "The two value sets differ, so rearrangement is impossible",
    )


def _build_absent_target(index: int, rng: random.Random) -> Group:
    length = rng.randint(4, 8)
    left = [rng.choice(ABSENT_VALUE_POOL) for _ in range(length)]
    left[1] = left[0]
    left = _shuffled(rng, left)
    right = _shuffled(rng, left)
    return Group(
        group_id(index),
        "target_absent",
        left,
        right,
        (2, 5, 99),
        ("absent_target", "accepted"),
        "Lists use 11/13/17; probe targets 2, 5, 99 are unobtainable (count 0)",
    )

_RANDOM_BUILDERS = (
    _build_permutation,
    _build_multiplicity_mismatch,
    _build_value_set_mismatch,
    _build_absent_target,
)


def generate_random_groups(count: int, start_index: int,
                           seed: int = CURATED_SEED) -> list[Group]:
    rng = random.Random(seed)
    groups: list[Group] = []
    for offset in range(count):
        index = start_index + offset
        builder = _RANDOM_BUILDERS[offset % len(_RANDOM_BUILDERS)]
        groups.append(builder(index, rng))
    return groups


def build_dataset(size: int = 200, seed: int = CURATED_SEED) -> list[Group]:
    """Build ``size`` deterministic groups.

    Sizes up to the curated count return a stable prefix of the curated
    regression cases; the canonical size 200 appends 192 generated groups
    (48 per coverage family).
    """
    if size <= 0:
        return []
    if size <= len(CURATED_GROUPS):
        return list(CURATED_GROUPS[:size])
    groups = list(CURATED_GROUPS)
    groups.extend(
        generate_random_groups(
            size - len(CURATED_GROUPS),
            start_index=len(CURATED_GROUPS) + 1,
            seed=seed,
        )
    )
    return groups


def duplicate_bearing(group: Group) -> bool:
    return any(count >= 2 for count in _counts(group.a).values()) or \
        any(count >= 2 for count in _counts(group.b).values())


def _counts(values: Sequence[int]) -> dict[int, int]:
    result: dict[int, int] = {}
    for value in values:
        result[value] = result.get(value, 0) + 1
    return result
