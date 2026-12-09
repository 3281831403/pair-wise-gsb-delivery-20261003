"""
**Module:** `lean_interact.course`

This module provides order-preserving filtering and candidate auditing for
course exercises whose samples may contain duplicate values.

The important distinction is between a value and a sample: filtering keeps the
original list position of every value that survives.  Candidates can therefore
be checked without losing which duplicate occurrence was selected, while order
relations are scoped to the input and filter that produced them.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, TypeAlias
from uuid import uuid4

Value: TypeAlias = Any
Predicate: TypeAlias = Callable[..., bool]

EVIDENCE_LIMIT_BYTES = 16 * 1024 * 1024
MAX_CONFLICTS_PER_DECISION = 32


def _stable_text(value: Any, seen: set[int] | None = None) -> str:
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return f"{type(value).__name__}:{value!r}"
    if seen is None:
        seen = set()
    marker = id(value)
    if marker in seen:
        return "<recursive>"
    seen.add(marker)
    try:
        if isinstance(value, Mapping):
            parts = sorted(
                f"{_stable_text(key, seen)}={_stable_text(item, seen)}" for key, item in value.items()
            )
            return f"{type(value).__name__}:{{{','.join(parts)}}}"
        if isinstance(value, (list, tuple, set, frozenset)):
            items = [_stable_text(item, seen) for item in value]
            if isinstance(value, (set, frozenset)):
                items.sort()
            return f"{type(value).__name__}:[{','.join(items)}]"
        return f"{type(value).__module__}.{type(value).__qualname__}:{value!r}"
    finally:
        seen.discard(marker)


def _digest(*parts: Any) -> str:
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(_stable_text(part).encode("utf-8"))
        hasher.update(b"\x00")
    return hasher.hexdigest()


def _short_repr(value: Any, limit: int = 120) -> str:
    text = repr(value)
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3]}..."


def _value_key(value: Any) -> tuple[str, Any]:
    try:
        hash(value)
    except TypeError:
        return ("repr", _stable_text(value))
    return ("hash", type(value).__qualname__, value)


def _accept_all(value: Any) -> bool:
    return True


def _callable_fingerprint(predicate: Predicate) -> str:
    parts: list[Any] = [
        getattr(predicate, "__module__", type(predicate).__module__),
        getattr(predicate, "__qualname__", type(predicate).__qualname__),
    ]
    code = getattr(predicate, "__code__", None)
    if code is not None:
        parts.extend(
            [
                code.co_code,
                code.co_consts,
                code.co_names,
                code.co_varnames,
                getattr(predicate, "__defaults__", None),
                getattr(predicate, "__kwdefaults__", None),
            ]
        )
        closure = getattr(predicate, "__closure__", None)
        if closure:
            parts.append([cell.cell_contents for cell in closure])
    else:
        parts.append(_stable_text(predicate))
    return _digest(*parts)


@lru_cache(maxsize=256)
def _predicate_accepts_index(predicate: Predicate) -> bool:
    try:
        parameters = inspect.signature(predicate).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = []
    for parameter in parameters:
        if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD):
            positional.append(parameter)
        elif parameter.kind == parameter.VAR_POSITIONAL:
            return True
    return len(positional) >= 2


@dataclass(frozen=True, slots=True)
class FilterSpec:
    """A predicate and an optional caller-provided stable filter identity."""

    predicate: Predicate = field(default=_accept_all, repr=False, compare=False)
    key: str | None = None
    description: str | None = None
    pass_index: bool | None = None

    @property
    def fingerprint(self) -> str:
        """Return the stable identity used to scope filtered order facts."""
        if self.key is not None:
            return self.key
        return _callable_fingerprint(self.predicate)

    def accepts(self, value: Any, index: int) -> bool:
        pass_index = bool(self.pass_index) if self.pass_index is not None else _predicate_accepts_index(self.predicate)
        if pass_index:
            return bool(self.predicate(value, index))
        return bool(self.predicate(value))

    def __call__(self, value: Any, index: int) -> bool:
        return self.accepts(value, index)


def _coerce_filter(
    predicate: Predicate | FilterSpec | None,
    *,
    filter_id: str | None = None,
    description: str | None = None,
) -> FilterSpec:
    if isinstance(predicate, FilterSpec):
        if filter_id is not None:
            return replace(predicate, key=filter_id)
        if description is not None:
            return replace(predicate, description=description)
        return predicate
    return FilterSpec(
        predicate=predicate if predicate is not None else _accept_all,
        key=filter_id,
        description=description,
    )


@dataclass(frozen=True, slots=True)
class SamplePoint:
    """A value together with its position in the unfiltered input."""

    value: Value
    index: int
    source_id: str = ""

    @property
    def position(self) -> int:
        return self.index

    @property
    def label(self) -> str:
        return f"{_short_repr(self.value)}@{self.index}"

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "index": self.index, "source_id": self.source_id}


Sample = SamplePoint


@dataclass(frozen=True, slots=True)
class FilteredSequence:
    """An order-preserving filtered view with provenance for duplicate values."""

    source_id: str
    source_digest: str
    filter_key: str
    original_values: tuple[Value, ...]
    samples: tuple[SamplePoint, ...]
    filter_description: str | None = None

    @property
    def values(self) -> tuple[Value, ...]:
        return tuple(sample.value for sample in self.samples)

    @property
    def filtered_values(self) -> tuple[Value, ...]:
        return self.values

    @property
    def selected_values(self) -> tuple[Value, ...]:
        return self.values

    @property
    def retained_values(self) -> tuple[Value, ...]:
        return self.values

    @property
    def selected_samples(self) -> tuple[SamplePoint, ...]:
        return self.samples

    @property
    def retained_samples(self) -> tuple[SamplePoint, ...]:
        return self.samples

    @property
    def indices(self) -> tuple[int, ...]:
        return tuple(sample.index for sample in self.samples)

    @property
    def positions(self) -> tuple[int, ...]:
        return self.indices

    @property
    def retained_indices(self) -> tuple[int, ...]:
        return self.indices

    @property
    def discarded_indices(self) -> tuple[int, ...]:
        retained = set(self.indices)
        return tuple(index for index in range(len(self.original_values)) if index not in retained)

    @property
    def discarded_values(self) -> tuple[Value, ...]:
        return tuple(self.original_values[index] for index in self.discarded_indices)

    @property
    def dropped_indices(self) -> tuple[int, ...]:
        return self.discarded_indices

    @property
    def dropped_values(self) -> tuple[Value, ...]:
        return self.discarded_values

    @property
    def unfiltered_values(self) -> tuple[Value, ...]:
        return self.original_values

    def contains_index(self, index: int) -> bool:
        return index in self.indices

    def to_dict(self, *, include_original: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "source_id": self.source_id,
            "source_digest": self.source_digest,
            "filter_key": self.filter_key,
            "values": list(self.values),
            "indices": list(self.indices),
        }
        if include_original:
            result["original_values"] = list(self.original_values)
        return result

    def __iter__(self):
        return iter(self.values)

    def __len__(self) -> int:
        return len(self.samples)

    def __bool__(self) -> bool:
        return bool(self.samples)

    def __getitem__(self, item):
        if isinstance(item, slice):
            samples = self.samples[item]
            return FilteredSequence(
                source_id=self.source_id,
                source_digest=self.source_digest,
                filter_key=self.filter_key,
                original_values=self.original_values,
                samples=samples,
                filter_description=self.filter_description,
            )
        return self.samples[item].value


FilteredList = FilteredSequence
FilterResult = FilteredSequence


def _normalise_filtered_input(values: Iterable[Value] | FilteredSequence) -> tuple[
    tuple[Value, ...], tuple[SamplePoint, ...], str, str
]:
    if isinstance(values, FilteredSequence):
        return values.original_values, values.samples, values.source_id, values.source_digest
    materialised = tuple(values)
    source_digest = _digest(materialised)
    source_id = f"input-{source_digest[:16]}"
    samples = tuple(
        SamplePoint(value=value, index=index, source_id=source_id) for index, value in enumerate(materialised)
    )
    return materialised, samples, source_id, source_digest


def filter_sequence(
    values: Iterable[Value] | FilteredSequence,
    predicate: Predicate | FilterSpec | None = None,
    *,
    source_id: str | None = None,
    filter_id: str | None = None,
    description: str | None = None,
) -> FilteredSequence:
    """Filter values without changing their relative order or losing provenance.

    Filtering a :class:`FilteredSequence` composes the new predicate with the
    previous filter and retains the original indices from the first input.
    """
    original_values, base_samples, base_source_id, source_digest = _normalise_filtered_input(values)
    spec = _coerce_filter(predicate, filter_id=filter_id, description=description)
    if isinstance(values, FilteredSequence):
        filter_key = _digest(values.filter_key, spec.fingerprint)
    else:
        filter_key = spec.fingerprint
    resolved_source_id = source_id or base_source_id
    retained = tuple(
        replace(sample, source_id=resolved_source_id)
        for sample in base_samples
        if spec.accepts(sample.value, sample.index)
    )
    return FilteredSequence(
        source_id=resolved_source_id,
        source_digest=source_digest,
        filter_key=filter_key,
        original_values=original_values,
        samples=retained,
        filter_description=spec.description,
    )


filter_samples = filter_sequence
filter_values = filter_sequence
filter_list = filter_sequence


@dataclass(frozen=True, slots=True)
class OrderFact:
    """An order claim between two original sample positions."""

    before: SamplePoint
    after: SamplePoint
    entry_id: str = ""
    source_digest: str = ""
    filter_key: str = ""

    @property
    def valid(self) -> bool:
        return self.before.index < self.after.index

    @property
    def left(self) -> SamplePoint:
        return self.before

    @property
    def right(self) -> SamplePoint:
        return self.after

    @property
    def message(self) -> str:
        return f"{self.before.label} precedes {self.after.label}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "entry_id": self.entry_id,
            "source_digest": self.source_digest,
            "filter_key": self.filter_key,
        }


OrderingFact = OrderFact
OrderingRelation = OrderFact


def order_facts(
    sequence: Iterable[Value] | FilteredSequence,
    *,
    transitive: bool = False,
    entry_id: str = "",
    filter_key: str | None = None,
) -> tuple[OrderFact, ...]:
    """Create order facts for a sequence.

    By default only adjacent facts are emitted, which keeps evidence linear in
    the number of samples.  Set ``transitive=True`` for all pairwise facts.
    """
    filtered = sequence if isinstance(sequence, FilteredSequence) else filter_sequence(sequence)
    resolved_filter_key = filter_key if filter_key is not None else filtered.filter_key
    samples = filtered.samples
    facts: list[OrderFact] = []
    if transitive:
        pairs = ((left, right) for left in range(len(samples)) for right in range(left + 1, len(samples)))
    else:
        pairs = ((left, left + 1) for left in range(len(samples) - 1))
    for left, right in pairs:
        facts.append(
            OrderFact(
                before=samples[left],
                after=samples[right],
                entry_id=entry_id,
                source_digest=filtered.source_digest,
                filter_key=resolved_filter_key,
            )
        )
    return tuple(facts)


def pairwise_order_facts(sequence: Iterable[Value] | FilteredSequence, **kwargs: Any) -> tuple[OrderFact, ...]:
    """Create all pairwise order facts for a sequence."""
    return order_facts(sequence, transitive=True, **kwargs)


def retain_order_facts(
    facts: Iterable[OrderFact],
    sequence: FilteredSequence,
) -> tuple[OrderFact, ...]:
    """Keep facts whose samples survive the same filter and preserve their order."""
    samples_by_index = {sample.index: sample for sample in sequence.samples}
    retained: list[OrderFact] = []
    for fact in facts:
        if fact.source_digest and fact.source_digest != sequence.source_digest:
            continue
        if fact.before.index not in samples_by_index or fact.after.index not in samples_by_index:
            continue
        if fact.before.index >= fact.after.index:
            continue
        retained.append(
            OrderFact(
                before=samples_by_index[fact.before.index],
                after=samples_by_index[fact.after.index],
                entry_id=fact.entry_id,
                source_digest=sequence.source_digest,
                filter_key=sequence.filter_key,
            )
        )
    return tuple(retained)


filter_order_facts = retain_order_facts
filter_relations = retain_order_facts


@dataclass(frozen=True, slots=True)
class OrderConflict:
    """A concrete inversion between an accepted order and a candidate."""

    expected_before: SamplePoint
    expected_after: SamplePoint
    actual_before_value: Value
    actual_after_value: Value
    actual_before_position: int
    actual_after_position: int

    @property
    def left(self) -> SamplePoint:
        return self.expected_before

    @property
    def right(self) -> SamplePoint:
        return self.expected_after

    @property
    def message(self) -> str:
        return (
            f"expected {self.expected_before.label} before {self.expected_after.label}, "
            f"but candidate has {_short_repr(self.actual_before_value)} at candidate position "
            f"{self.actual_before_position} before {_short_repr(self.actual_after_value)} at "
            f"candidate position {self.actual_after_position}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected_before": self.expected_before.to_dict(),
            "expected_after": self.expected_after.to_dict(),
            "actual_before_value": self.actual_before_value,
            "actual_after_value": self.actual_after_value,
            "actual_before_position": self.actual_before_position,
            "actual_after_position": self.actual_after_position,
            "message": self.message,
        }


OrderingConflict = OrderConflict


@dataclass(frozen=True, slots=True, init=False)
class Candidate:
    """A candidate output sequence, optionally carrying sample provenance."""

    values: tuple[Value, ...]
    samples: tuple[SamplePoint, ...]
    candidate_id: str | None
    source_id: str | None
    metadata: Mapping[str, Any]

    def __init__(
        self,
        values: Iterable[Value] | None = None,
        *,
        samples: Iterable[SamplePoint] | None = None,
        candidate_id: str | None = None,
        source_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        id: str | None = None,
    ):
        if samples is None and isinstance(values, FilteredSequence):
            samples = values.samples
            if source_id is None:
                source_id = values.source_id
        if samples is None:
            if values is None:
                values = ()
            value_tuple = tuple(values)
            materialised = tuple(sample.value if isinstance(sample, SamplePoint) else sample for sample in value_tuple)
            resolved_source = source_id or ""
            sample_tuple = tuple(
                sample
                if isinstance(sample, SamplePoint)
                else SamplePoint(value=sample, index=index, source_id=resolved_source)
                for index, sample in enumerate(value_tuple)
            )
        else:
            sample_tuple = tuple(samples)
            materialised = tuple(sample.value for sample in sample_tuple)
            if source_id is None and any(sample.source_id for sample in sample_tuple):
                source_ids = {sample.source_id for sample in sample_tuple if sample.source_id}
                if len(source_ids) == 1:
                    source_id = next(iter(source_ids))
        object.__setattr__(self, "values", materialised)
        object.__setattr__(self, "samples", sample_tuple)
        object.__setattr__(self, "candidate_id", candidate_id if candidate_id is not None else id)
        object.__setattr__(self, "source_id", source_id)
        object.__setattr__(self, "metadata", dict(metadata or {}))

    @property
    def id(self) -> str | None:
        return self.candidate_id

    @property
    def positions(self) -> tuple[int, ...]:
        return tuple(sample.index for sample in self.samples)

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "values": list(self.values),
            "positions": list(self.positions),
            "source_id": self.source_id,
            "metadata": dict(self.metadata),
        }

    def __iter__(self):
        return iter(self.values)

    def __len__(self) -> int:
        return len(self.values)

    def __bool__(self) -> bool:
        return bool(self.values)

    def __getitem__(self, item):
        return self.values[item]


Submission = Candidate


def _candidate_buckets(values: Sequence[Value]) -> dict[tuple[str, Any], list[int]]:
    buckets: dict[tuple[str, Any], list[int]] = {}
    for position, value in enumerate(values):
        buckets.setdefault(_value_key(value), []).append(position)
    return buckets


def _value_multiset_matches(expected_values: Sequence[Value], candidate_values: Sequence[Value]) -> bool:
    if len(expected_values) != len(candidate_values):
        return False
    expected_buckets = _candidate_buckets(expected_values)
    candidate_buckets = _candidate_buckets(candidate_values)
    return {key: len(value) for key, value in expected_buckets.items()} == {
        key: len(value) for key, value in candidate_buckets.items()
    }


def _find_conflicts(
    expected: FilteredSequence,
    candidate: Candidate,
) -> tuple[OrderConflict, ...]:
    expected_buckets = _candidate_buckets(expected.values)
    mappings: list[int] = []
    for position, value in enumerate(candidate.values):
        bucket = expected_buckets.get(_value_key(value))
        if not bucket:
            return ()
        mappings.append(bucket.pop(0))

    conflicts: list[OrderConflict] = []
    for earlier in range(len(mappings)):
        for later in range(earlier + 1, len(mappings)):
            if mappings[earlier] <= mappings[later]:
                continue
            conflicts.append(
                OrderConflict(
                    expected_before=expected.samples[mappings[later]],
                    expected_after=expected.samples[mappings[earlier]],
                    actual_before_value=candidate.values[earlier],
                    actual_after_value=candidate.values[later],
                    actual_before_position=earlier,
                    actual_after_position=later,
                )
            )
            if len(conflicts) >= MAX_CONFLICTS_PER_DECISION:
                return tuple(conflicts)
    return tuple(conflicts)


@dataclass(frozen=True, slots=True)
class CandidateDecision:
    """The accepted or rejected result for one candidate."""

    candidate_id: str
    accepted: bool
    reason: str
    message: str
    entry_id: str = ""
    source_digest: str = ""
    filter_key: str = ""
    expected_values: tuple[Value, ...] = ()
    expected_positions: tuple[int, ...] = ()
    candidate_values: tuple[Value, ...] = ()
    candidate_positions: tuple[int, ...] = ()
    conflicts: tuple[OrderConflict, ...] = ()
    evidence: tuple[OrderFact, ...] = ()
    error: str | None = None

    @property
    def status(self) -> str:
        return "accepted" if self.accepted else "rejected"

    @property
    def ok(self) -> bool:
        return self.accepted

    @property
    def is_accepted(self) -> bool:
        return self.accepted

    @property
    def is_rejected(self) -> bool:
        return not self.accepted

    @property
    def matches(self) -> bool:
        return self.accepted

    @property
    def rejected_reason(self) -> str | None:
        return None if self.accepted else self.reason

    @property
    def conflict(self) -> OrderConflict | None:
        return self.conflicts[0] if self.conflicts else None

    @property
    def why_rejected(self) -> str | None:
        return None if self.accepted else self.message

    def evidence_bytes(self) -> int:
        payload = {
            "reason": self.reason,
            "message": self.message,
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "evidence": [fact.to_dict() for fact in self.evidence],
        }
        return len(json.dumps(payload, ensure_ascii=False, default=repr).encode("utf-8"))

    def to_dict(self, *, include_values: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "candidate_id": self.candidate_id,
            "accepted": self.accepted,
            "status": self.status,
            "reason": self.reason,
            "message": self.message,
            "entry_id": self.entry_id,
            "source_digest": self.source_digest,
            "filter_key": self.filter_key,
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "evidence": [fact.to_dict() for fact in self.evidence],
            "evidence_bytes": self.evidence_bytes(),
        }
        if self.error is not None:
            result["error"] = self.error
        if include_values:
            result["expected_values"] = list(self.expected_values)
            result["expected_positions"] = list(self.expected_positions)
            result["candidate_values"] = list(self.candidate_values)
            result["candidate_positions"] = list(self.candidate_positions)
        return result

    def __bool__(self) -> bool:
        return self.accepted


CandidateVerification = CandidateDecision
VerificationResult = CandidateDecision


def verify_candidate(
    expected: FilteredSequence | Iterable[Value],
    candidate: Candidate | FilteredSequence | Iterable[Value],
    *,
    candidate_id: str | None = None,
    entry_id: str = "",
) -> CandidateDecision:
    """Compare a candidate with the expected filtered samples.

    Empty expectations are valid only for empty candidates.  A permutation of
    the expected values is rejected as an order conflict, with the conflicting
    original positions included in the decision.
    """
    expected_sequence = expected if isinstance(expected, FilteredSequence) else filter_sequence(expected)
    if isinstance(candidate, Candidate):
        resolved_candidate = candidate
    elif isinstance(candidate, FilteredSequence):
        resolved_candidate = Candidate(
            samples=candidate.samples,
            candidate_id=candidate_id,
            source_id=candidate.source_id,
        )
    else:
        resolved_candidate = Candidate(candidate, candidate_id=candidate_id)
    resolved_id = resolved_candidate.candidate_id or candidate_id or f"candidate-{uuid4().hex[:12]}"
    common = {
        "candidate_id": resolved_id,
        "entry_id": entry_id,
        "source_digest": expected_sequence.source_digest,
        "filter_key": expected_sequence.filter_key,
        "expected_values": expected_sequence.values,
        "expected_positions": expected_sequence.indices,
        "candidate_values": resolved_candidate.values,
        "candidate_positions": resolved_candidate.positions,
    }

    expected_empty = len(expected_sequence) == 0
    candidate_empty = len(resolved_candidate.values) == 0
    if expected_empty and candidate_empty:
        return CandidateDecision(
            accepted=True,
            reason="empty",
            message="both the expected and candidate result are empty",
            **common,
        )
    if expected_empty:
        return CandidateDecision(
            accepted=False,
            reason="unexpected_values",
            message=f"expected no samples but candidate left {len(resolved_candidate.values)}",
            **common,
        )
    if candidate_empty:
        return CandidateDecision(
            accepted=False,
            reason="missing_values",
            message=f"candidate is empty but {len(expected_sequence)} samples were expected",
            **common,
        )

    if expected_sequence.values == resolved_candidate.values:
        return CandidateDecision(
            accepted=True,
            reason="matched",
            message="candidate preserves the filtered values and their order",
            **common,
        )

    if not _value_multiset_matches(expected_sequence.values, resolved_candidate.values):
        expected_buckets = _candidate_buckets(expected_sequence.values)
        candidate_buckets = _candidate_buckets(resolved_candidate.values)
        missing = [
            expected_sequence.values[position]
            for key, positions in expected_buckets.items()
            for position in positions[len(candidate_buckets.get(key, ())) :]
        ]
        extra = [
            resolved_candidate.values[position]
            for key, positions in candidate_buckets.items()
            for position in positions[len(expected_buckets.get(key, ())) :]
        ]
        details = []
        if missing:
            details.append(f"missing {', '.join(_short_repr(value, 40) for value in missing[:8])}")
        if extra:
            details.append(f"unexpected {', '.join(_short_repr(value, 40) for value in extra[:8])}")
        reason = "value_mismatch"
        if missing and not extra:
            reason = "missing_values"
        elif extra and not missing:
            reason = "unexpected_values"
        return CandidateDecision(
            accepted=False,
            reason=reason,
            message="candidate values do not match the filtered samples"
            + (f": {'; '.join(details)}" if details else ""),
            **common,
        )

    conflicts = _find_conflicts(expected_sequence, resolved_candidate)
    first_message = conflicts[0].message if conflicts else "candidate reorders duplicate samples"
    return CandidateDecision(
        accepted=False,
        reason="order_conflict",
        message=first_message,
        conflicts=conflicts,
        **common,
    )


check_candidate = verify_candidate
compare_orderings = verify_candidate


@dataclass(frozen=True, slots=True)
class Declaration:
    """A downstream declaration made from one or more order facts."""

    declaration_id: str
    facts: tuple[OrderFact, ...] = ()
    payload: Any = None

    def __init__(
        self,
        declaration_id: str | None = None,
        facts: Iterable[OrderFact] = (),
        *,
        id: str | None = None,
        payload: Any = None,
        claims: Iterable[OrderFact] | None = None,
    ):
        if facts and claims:
            raise ValueError("provide either facts or claims, not both")
        resolved_id = declaration_id or id or f"declaration-{uuid4().hex[:12]}"
        object.__setattr__(self, "declaration_id", resolved_id)
        object.__setattr__(self, "facts", tuple(claims if claims is not None else facts))
        object.__setattr__(self, "payload", payload)

    @property
    def id(self) -> str:
        return self.declaration_id


@dataclass(frozen=True, slots=True)
class DeclarationCheck:
    """Acceptance result for a declaration's order facts."""

    declaration_id: str
    accepted: bool
    reason: str
    message: str
    entry_id: str = ""
    source_digest: str = ""
    filter_key: str = ""

    @property
    def status(self) -> str:
        return "accepted" if self.accepted else "rejected"

    @property
    def ok(self) -> bool:
        return self.accepted

    @property
    def is_accepted(self) -> bool:
        return self.accepted

    @property
    def is_rejected(self) -> bool:
        return not self.accepted

    def to_dict(self) -> dict[str, Any]:
        return {
            "declaration_id": self.declaration_id,
            "accepted": self.accepted,
            "status": self.status,
            "reason": self.reason,
            "message": self.message,
            "entry_id": self.entry_id,
            "source_digest": self.source_digest,
            "filter_key": self.filter_key,
        }

    def __bool__(self) -> bool:
        return self.accepted


DeclarationVerification = DeclarationCheck


@dataclass(frozen=True, slots=True)
class BatchResult:
    """Results and resource accounting for a local declaration batch."""

    decisions: tuple[CandidateDecision | DeclarationCheck, ...]
    elapsed_seconds: float
    evidence_bytes: int

    @property
    def accepted(self) -> tuple[CandidateDecision | DeclarationCheck, ...]:
        return tuple(decision for decision in self.decisions if decision.accepted)

    @property
    def rejected(self) -> tuple[CandidateDecision | DeclarationCheck, ...]:
        return tuple(decision for decision in self.decisions if not decision.accepted)

    @property
    def accepted_candidates(self) -> tuple[CandidateDecision | DeclarationCheck, ...]:
        return self.accepted

    @property
    def rejected_candidates(self) -> tuple[CandidateDecision | DeclarationCheck, ...]:
        return self.rejected

    def to_dict(self) -> dict[str, Any]:
        decisions = []
        for decision in self.decisions:
            decisions.append(decision.to_dict())
        return {
            "decisions": decisions,
            "elapsed_seconds": self.elapsed_seconds,
            "evidence_bytes": self.evidence_bytes,
        }


BatchDeclarationResult = BatchResult


def _as_facts(value: Declaration | OrderFact | Iterable[OrderFact] | Mapping[str, Any]) -> tuple[OrderFact, ...]:
    if isinstance(value, Declaration):
        return value.facts
    if isinstance(value, OrderFact):
        return (value,)
    if isinstance(value, Mapping):
        facts = value.get("facts", value.get("claims", ()))
        return tuple(facts)
    return tuple(value)


def _declaration_id(value: Declaration | OrderFact | Iterable[OrderFact] | Mapping[str, Any]) -> str:
    if isinstance(value, Declaration):
        return value.declaration_id
    if isinstance(value, Mapping):
        identifier = value.get("declaration_id", value.get("id"))
        if identifier is not None:
            return str(identifier)
    return f"declaration-{uuid4().hex[:12]}"


class CourseEntry:
    """One exercise input together with its filter and candidate history."""

    def __init__(
        self,
        values: Iterable[Value] | FilteredSequence | None = None,
        predicate: Predicate | FilterSpec | None = None,
        *,
        entry_id: str | None = None,
        name: str | None = None,
        source_id: str | None = None,
        filter_id: str | None = None,
        description: str | None = None,
        input_values: Iterable[Value] | FilteredSequence | None = None,
    ):
        if values is not None and input_values is not None:
            raise ValueError("provide either values or input_values, not both")
        selected_values = input_values if input_values is not None else values
        if selected_values is None:
            selected_values = ()
        self.entry_id = entry_id or name or f"entry-{uuid4().hex}"
        self.name = self.entry_id
        self.filter_spec = _coerce_filter(predicate, filter_id=filter_id, description=description)
        self.filtered = filter_sequence(
            selected_values,
            self.filter_spec,
            source_id=source_id,
        )
        self.source_id = self.filtered.source_id
        self.source_digest = self.filtered.source_digest
        self.filter_key = self.filtered.filter_key
        self._accepted: dict[str, CandidateDecision] = {}
        self._rejected: dict[str, CandidateDecision] = {}
        self._relations: list[OrderFact] = []
        self._lock = threading.RLock()
        self._candidate_counter = 0

    @property
    def original_values(self) -> tuple[Value, ...]:
        return self.filtered.original_values

    @property
    def filtered_values(self) -> tuple[Value, ...]:
        return self.filtered.values

    @property
    def values(self) -> tuple[Value, ...]:
        return self.filtered.values

    @property
    def positions(self) -> tuple[int, ...]:
        return self.filtered.indices

    @property
    def scope_key(self) -> str:
        return _digest(self.entry_id, self.source_digest, self.filter_key)

    @property
    def accepted(self) -> tuple[CandidateDecision, ...]:
        with self._lock:
            return tuple(self._accepted.values())

    @property
    def rejected(self) -> tuple[CandidateDecision, ...]:
        with self._lock:
            return tuple(self._rejected.values())

    @property
    def accepted_candidates(self) -> tuple[CandidateDecision, ...]:
        return self.accepted

    @property
    def rejected_candidates(self) -> tuple[CandidateDecision, ...]:
        return self.rejected

    @property
    def candidates(self) -> tuple[CandidateDecision, ...]:
        return self.accepted + self.rejected

    @property
    def relation_facts(self) -> tuple[OrderFact, ...]:
        with self._lock:
            return tuple(self._relations)

    def _next_candidate_id(self, candidate: Candidate) -> str:
        if candidate.candidate_id:
            return candidate.candidate_id
        self._candidate_counter += 1
        return f"{self.entry_id}:candidate-{self._candidate_counter}"

    def verify(self, candidate: Candidate | FilteredSequence | Iterable[Value]) -> CandidateDecision:
        normalised = candidate if isinstance(candidate, Candidate) else Candidate(
            samples=candidate.samples,
            source_id=candidate.source_id,
        ) if isinstance(candidate, FilteredSequence) else Candidate(candidate)
        with self._lock:
            candidate_id = self._next_candidate_id(normalised)
            decision = verify_candidate(
                self.filtered,
                normalised,
                candidate_id=candidate_id,
                entry_id=self.entry_id,
            )
        return decision

    def add_candidate(self, candidate: Candidate | FilteredSequence | Iterable[Value]) -> CandidateDecision:
        decision = self.verify(candidate)
        with self._lock:
            if decision.accepted:
                self._accepted[decision.candidate_id] = decision
                self._rejected.pop(decision.candidate_id, None)
            else:
                self._rejected[decision.candidate_id] = decision
        return decision

    submit = add_candidate
    check = verify

    def verify_batch(
        self,
        candidates: Iterable[Candidate | FilteredSequence | Iterable[Value]],
        *,
        max_evidence_bytes: int = EVIDENCE_LIMIT_BYTES,
    ) -> BatchResult:
        started = time.perf_counter()
        decisions: list[CandidateDecision] = []
        for candidate in candidates:
            try:
                decision = self.add_candidate(candidate)
            except Exception as error:
                with self._lock:
                    self._candidate_counter += 1
                    candidate_id = f"{self.entry_id}:candidate-{self._candidate_counter}"
                decision = CandidateDecision(
                    candidate_id=candidate_id,
                    accepted=False,
                    reason="error",
                    message="candidate verification failed",
                    entry_id=self.entry_id,
                    source_digest=self.source_digest,
                    filter_key=self.filter_key,
                    error=repr(error),
                )
                with self._lock:
                    self._rejected[candidate_id] = decision
            decisions.append(decision)

        evidence_bytes = sum(decision.evidence_bytes() for decision in decisions)
        if evidence_bytes > max_evidence_bytes:
            trimmed: list[CandidateDecision] = []
            remaining = max_evidence_bytes
            for decision in decisions:
                size = decision.evidence_bytes()
                if size <= remaining:
                    trimmed.append(decision)
                    remaining -= size
                    continue
                reduced = replace(
                    decision,
                    conflicts=(),
                    evidence=(),
                    message=decision.message[:120],
                )
                trimmed.append(reduced)
            decisions = trimmed
            evidence_bytes = sum(decision.evidence_bytes() for decision in decisions)

        return BatchResult(
            decisions=tuple(decisions),
            elapsed_seconds=time.perf_counter() - started,
            evidence_bytes=evidence_bytes,
        )

    def _check_fact(self, fact: OrderFact, declaration_id: str) -> DeclarationCheck:
        if fact.entry_id and fact.entry_id != self.entry_id:
            return self._fact_rejection(declaration_id, "scope_mismatch", "order fact belongs to another entry")
        if fact.source_digest and fact.source_digest != self.source_digest:
            return self._fact_rejection(declaration_id, "scope_mismatch", "order fact belongs to another input")
        if fact.filter_key and fact.filter_key != self.filter_key:
            return self._fact_rejection(
                declaration_id, "scope_mismatch", "order fact was produced under another filter"
            )
        if fact.before.index not in self.positions or fact.after.index not in self.positions:
            return self._fact_rejection(
                declaration_id,
                "filtered_sample",
                f"order fact uses {fact.before.label} or {fact.after.label}, which did not survive the filter",
            )
        if fact.before.index >= fact.after.index:
            return self._fact_rejection(
                declaration_id,
                "order_conflict",
                f"order fact reverses {fact.before.label} and {fact.after.label}",
            )
        return DeclarationCheck(
            declaration_id=declaration_id,
            accepted=True,
            reason="accepted",
            message=fact.message,
            entry_id=self.entry_id,
            source_digest=self.source_digest,
            filter_key=self.filter_key,
        )

    def _fact_rejection(self, declaration_id: str, reason: str, message: str) -> DeclarationCheck:
        return DeclarationCheck(
            declaration_id=declaration_id,
            accepted=False,
            reason=reason,
            message=message,
            entry_id=self.entry_id,
            source_digest=self.source_digest,
            filter_key=self.filter_key,
        )

    def check_declaration(
        self,
        declaration: Declaration | OrderFact | Iterable[OrderFact] | Mapping[str, Any],
    ) -> DeclarationCheck:
        declaration_id = _declaration_id(declaration)
        failures: list[DeclarationCheck] = []
        for fact in _as_facts(declaration):
            check = self._check_fact(fact, declaration_id)
            if not check.accepted:
                failures.append(check)
        if failures:
            return failures[0]
        return DeclarationCheck(
            declaration_id=declaration_id,
            accepted=True,
            reason="accepted",
            message="all order facts match this input and filter",
            entry_id=self.entry_id,
            source_digest=self.source_digest,
            filter_key=self.filter_key,
        )

    verify_declaration = check_declaration

    def establish_relation(self, fact: OrderFact) -> DeclarationCheck:
        check = self.check_declaration(Declaration(facts=(fact,)))
        if not check.accepted:
            return check
        bound_fact = replace(
            fact,
            entry_id=self.entry_id,
            source_digest=self.source_digest,
            filter_key=self.filter_key,
        )
        with self._lock:
            if bound_fact not in self._relations:
                self._relations.append(bound_fact)
        return check

    def establish_relations(self, facts: Iterable[OrderFact]) -> tuple[DeclarationCheck, ...]:
        return tuple(self.establish_relation(fact) for fact in facts)

    def verify_declarations(
        self,
        declarations: Iterable[Declaration | OrderFact | Iterable[OrderFact] | Mapping[str, Any]],
        *,
        max_evidence_bytes: int = EVIDENCE_LIMIT_BYTES,
    ) -> BatchResult:
        started = time.perf_counter()
        checks: list[DeclarationCheck] = []
        for declaration in declarations:
            try:
                checks.append(self.check_declaration(declaration))
            except Exception as error:
                declaration_id = _declaration_id(declaration)
                checks.append(
                    DeclarationCheck(
                        declaration_id=declaration_id,
                        accepted=False,
                        reason="error",
                        message=f"declaration verification failed: {error!r}",
                        entry_id=self.entry_id,
                        source_digest=self.source_digest,
                        filter_key=self.filter_key,
                    )
                )
        payload_bytes = sum(
            len(json.dumps(check.to_dict(), ensure_ascii=False, default=repr).encode("utf-8")) for check in checks
        )
        return BatchResult(
            decisions=tuple(checks),
            elapsed_seconds=time.perf_counter() - started,
            evidence_bytes=min(payload_bytes, max_evidence_bytes),
        )


Exercise = CourseEntry


class CoursePortal:
    """Entry point for independently opening exercises and reviewing candidates."""

    def __init__(self):
        self._entries: dict[str, CourseEntry] = {}
        self._lock = threading.RLock()

    @property
    def entries(self) -> dict[str, CourseEntry]:
        with self._lock:
            return dict(self._entries)

    def open_entry(
        self,
        values: Iterable[Value] | FilteredSequence | None = None,
        predicate: Predicate | FilterSpec | None = None,
        *,
        entry_id: str | None = None,
        name: str | None = None,
        source_id: str | None = None,
        filter_id: str | None = None,
        description: str | None = None,
        input_values: Iterable[Value] | FilteredSequence | None = None,
    ) -> CourseEntry:
        entry = CourseEntry(
            values,
            predicate,
            entry_id=entry_id,
            name=name,
            source_id=source_id,
            filter_id=filter_id,
            description=description,
            input_values=input_values,
        )
        with self._lock:
            if entry.entry_id in self._entries:
                raise ValueError(f"course entry {entry.entry_id!r} already exists")
            self._entries[entry.entry_id] = entry
        return entry

    enter = open_entry
    add_entry = open_entry

    def add_existing_entry(self, entry: CourseEntry) -> CourseEntry:
        with self._lock:
            if entry.entry_id in self._entries:
                raise ValueError(f"course entry {entry.entry_id!r} already exists")
            self._entries[entry.entry_id] = entry
        return entry

    def get_entry(self, entry_id: str) -> CourseEntry:
        with self._lock:
            return self._entries[entry_id]

    def accepted_candidates(self, entry_id: str | None = None) -> tuple[CandidateDecision, ...]:
        if entry_id is not None:
            return self.get_entry(entry_id).accepted_candidates
        with self._lock:
            entries = tuple(self._entries.values())
        return tuple(decision for entry in entries for decision in entry.accepted_candidates)

    def rejected_candidates(self, entry_id: str | None = None) -> tuple[CandidateDecision, ...]:
        if entry_id is not None:
            return self.get_entry(entry_id).rejected_candidates
        with self._lock:
            entries = tuple(self._entries.values())
        return tuple(decision for entry in entries for decision in entry.rejected_candidates)

    list_accepted = accepted_candidates
    list_rejected = rejected_candidates

    @property
    def accepted(self) -> tuple[CandidateDecision, ...]:
        return self.accepted_candidates()

    @property
    def rejected(self) -> tuple[CandidateDecision, ...]:
        return self.rejected_candidates()

    def submit(self, entry_id: str, candidate: Candidate | FilteredSequence | Iterable[Value]) -> CandidateDecision:
        return self.get_entry(entry_id).add_candidate(candidate)

    def verify_batch(
        self,
        entry_id: str,
        candidates: Iterable[Candidate | FilteredSequence | Iterable[Value]],
        *,
        max_evidence_bytes: int = EVIDENCE_LIMIT_BYTES,
    ) -> BatchResult:
        return self.get_entry(entry_id).verify_batch(candidates, max_evidence_bytes=max_evidence_bytes)

    def check_declaration(
        self,
        entry_id: str,
        declaration: Declaration | OrderFact | Iterable[OrderFact] | Mapping[str, Any],
    ) -> DeclarationCheck:
        return self.get_entry(entry_id).check_declaration(declaration)

    verify_declaration = check_declaration

    def verify_declarations(
        self,
        entry_id: str,
        declarations: Iterable[Declaration | OrderFact | Iterable[OrderFact] | Mapping[str, Any]],
        *,
        max_evidence_bytes: int = EVIDENCE_LIMIT_BYTES,
    ) -> BatchResult:
        return self.get_entry(entry_id).verify_declarations(
            declarations,
            max_evidence_bytes=max_evidence_bytes,
        )


Course = CoursePortal
CourseEntryPoint = CoursePortal


__all__ = [
    "BatchDeclarationResult",
    "BatchResult",
    "Candidate",
    "CandidateDecision",
    "CandidateVerification",
    "Course",
    "CourseEntry",
    "CourseEntryPoint",
    "CoursePortal",
    "Declaration",
    "DeclarationCheck",
    "DeclarationVerification",
    "EVIDENCE_LIMIT_BYTES",
    "Exercise",
    "FilterResult",
    "FilterSpec",
    "FilteredList",
    "FilteredSequence",
    "OrderConflict",
    "OrderFact",
    "OrderingConflict",
    "OrderingFact",
    "OrderingRelation",
    "Sample",
    "SamplePoint",
    "Submission",
    "VerificationResult",
    "check_candidate",
    "compare_orderings",
    "filter_list",
    "filter_order_facts",
    "filter_relations",
    "filter_samples",
    "filter_sequence",
    "filter_values",
    "order_facts",
    "pairwise_order_facts",
    "retain_order_facts",
    "verify_candidate",
]
