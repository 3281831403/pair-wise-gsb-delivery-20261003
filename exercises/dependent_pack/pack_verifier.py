"""Replayable verification of proof-carrying sample segments.

The course fixture ``pack`` stores only a declared length together with the
proof that it is the length of an input list.  That is enough for length
arithmetic, but it does not retain the samples: two different lists with the
same length collapse to the same dependent pair.  A downstream consumer that
needs both the exact values and the length evidence therefore needs the richer
``Segment`` record used by :mod:`exercises.dependent_pack.Exercise`.

This module mirrors that contract on the Python side.  A :class:`PackedSegment`
retains values, declared length and a verified length proof.  Positions are
resolved by valid indices, never by value equality at a boundary.  A lookup is
either readable (and carries the exact segment/local position/value) or
explicitly out of bounds.  Confirmed evidence is keyed by a content digest, so
a different record that happens to have the same declared length cannot replace
it.

The report keeps only compact declarations, boundary observations and
diagnoses; it never stores every prefix of the merged sample list.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Generic, Mapping, Sequence, TypeVar

T = TypeVar("T")

SIDE_LEFT = "left"
SIDE_RIGHT = "right"
SIDE_SEGMENT = "segment"
SIDE_OUT_OF_BOUNDS = "out_of_bounds"

SCHEMA_VERSION = "gsb.dependent-pack.report/1"
MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
MAX_PROCESSING_SECONDS = 12.0

_SCALAR_TYPES = (int, float, str, bool, bytes, type(None))


class PackVerificationError(ValueError):
    """Base error for malformed packed-segment material."""


class EvidenceConflict(PackVerificationError):
    """Raised when a different record tries to replace confirmed evidence."""


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=repr,
    )


def _content_key(segment_id: str, values: Sequence[Any], declared_length: int) -> str:
    payload = {
        "segment_id": segment_id,
        "values": list(values),
        "declared_length": declared_length,
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _validate_values(values: object) -> tuple[tuple[Any, ...] | None, str]:
    if not isinstance(values, (list, tuple)):
        return None, f"values must be a list or tuple, got {type(values).__name__}"
    normalized = tuple(values)
    if any(not isinstance(value, _SCALAR_TYPES) for value in normalized):
        return None, "every packed sample must be a scalar value"
    return normalized, ""


@dataclass(frozen=True)
class PackedSegment(Generic[T]):
    """A valid proof-carrying segment: values, declared length and proof."""

    segment_id: str
    values: tuple[T, ...]
    declared_length: int

    def __post_init__(self) -> None:
        if not isinstance(self.segment_id, str) or not self.segment_id:
            raise PackVerificationError("segment id must be a non-empty string")
        if not isinstance(self.values, tuple):
            object.__setattr__(self, "values", tuple(self.values))
        if isinstance(self.declared_length, bool) or not isinstance(self.declared_length, int):
            raise PackVerificationError("declared length must be an integer")
        if self.declared_length < 0:
            raise PackVerificationError("declared length must be non-negative")
        if self.declared_length != len(self.values):
            raise PackVerificationError(
                f"declared length {self.declared_length} does not match "
                f"{len(self.values)} actual sample(s)"
            )

    @property
    def observed_length(self) -> int:
        return len(self.values)

    @property
    def length_proof_verified(self) -> bool:
        return self.declared_length == self.observed_length

    @property
    def content_key(self) -> str:
        return _content_key(self.segment_id, self.values, self.declared_length)

    @property
    def is_empty(self) -> bool:
        return len(self.values) == 0


@dataclass(frozen=True)
class SegmentVerdict(Generic[T]):
    """The declaration-level verdict for one submitted segment.

    ``length_verified`` only says that the declared length and the observed
    samples agree.  Boundary observations are reported separately by
    :class:`AggregateReport`, because a valid length proof does not by itself
    show that a consumer can read a particular position.
    """

    segment_id: str
    declared_length: int | None
    observed_length: int | None
    length_verified: bool
    content_key: str | None = None
    diagnosis: str = ""

    @property
    def verified(self) -> bool:
        return self.length_verified

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LookupResult(Generic[T]):
    """A readable position or an explicit out-of-bounds result."""

    index: int
    status: str
    readable: bool
    segment_id: str | None = None
    local_index: int | None = None
    value: T | None = None

    @property
    def out_of_bounds(self) -> bool:
        return not self.readable

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BoundaryCheck:
    """One compact observation tying a global index to a segment position."""

    index: int
    kind: str
    expected_segment_id: str | None
    expected_local_index: int | None
    expected_readable: bool
    expected_value: object | None
    observed_segment_id: str | None
    observed_local_index: int | None
    observed_readable: bool
    observed_value: object | None
    verified: bool
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PackVerifier:
    """Accumulate valid segments and compact boundary observations."""

    def __init__(self) -> None:
        self._verdicts: list[SegmentVerdict[Any]] = []
        self._segments: list[PackedSegment[Any]] = []
        self._starts: list[int] = []
        self._merged: list[Any] = []
        self._total = 0
        self._seen_ids: set[str] = set()
        self._started = time.perf_counter()

    def add_segment(
        self,
        segment_id: str,
        values: object,
        declared_length: int | None = None,
    ) -> SegmentVerdict[Any]:
        """Validate and add one candidate segment.

        A malformed candidate receives its own diagnosis and is excluded from
        the merged samples.  Valid neighbours are unaffected.
        """
        if not isinstance(segment_id, str) or not segment_id:
            verdict = SegmentVerdict(
                segment_id=str(segment_id),
                declared_length=declared_length,
                observed_length=None,
                length_verified=False,
                diagnosis="segment id must be a non-empty string",
            )
            self._verdicts.append(verdict)
            return verdict

        if segment_id in self._seen_ids:
            verdict = SegmentVerdict(
                segment_id=segment_id,
                declared_length=declared_length,
                observed_length=None,
                length_verified=False,
                diagnosis=f"segment id {segment_id!r} is already registered",
            )
            self._verdicts.append(verdict)
            return verdict
        self._seen_ids.add(segment_id)

        normalized, value_error = _validate_values(values)
        if normalized is None:
            verdict = SegmentVerdict(
                segment_id=segment_id,
                declared_length=declared_length,
                observed_length=None,
                length_verified=False,
                diagnosis=value_error,
            )
            self._verdicts.append(verdict)
            return verdict

        observed = len(normalized)
        if declared_length is None:
            declared_length = observed
        if isinstance(declared_length, bool) or not isinstance(declared_length, int):
            verdict = SegmentVerdict(
                segment_id=segment_id,
                declared_length=None,
                observed_length=observed,
                length_verified=False,
                diagnosis="declared length must be an integer",
            )
            self._verdicts.append(verdict)
            return verdict
        if declared_length < 0:
            verdict = SegmentVerdict(
                segment_id=segment_id,
                declared_length=declared_length,
                observed_length=observed,
                length_verified=False,
                diagnosis="declared length must be non-negative",
            )
            self._verdicts.append(verdict)
            return verdict
        if declared_length != observed:
            verdict = SegmentVerdict(
                segment_id=segment_id,
                declared_length=declared_length,
                observed_length=observed,
                length_verified=False,
                diagnosis=(
                    f"declared length {declared_length} does not match "
                    f"{observed} actual sample(s)"
                ),
            )
            self._verdicts.append(verdict)
            return verdict

        record = PackedSegment(
            segment_id=segment_id,
            values=normalized,  # type: ignore[arg-type]
            declared_length=declared_length,
        )
        verdict = SegmentVerdict(
            segment_id=segment_id,
            declared_length=declared_length,
            observed_length=observed,
            length_verified=True,
            content_key=record.content_key,
        )
        self._segments.append(record)
        self._starts.append(self._total)
        self._merged.extend(record.values)
        self._total += observed
        self._verdicts.append(verdict)
        return verdict

    def lookup(self, index: int) -> LookupResult[Any]:
        """Resolve an index by valid position, not by boundary values."""
        if isinstance(index, bool) or not isinstance(index, int):
            return LookupResult(index=-1, status=SIDE_OUT_OF_BOUNDS, readable=False)
        if index < 0 or index >= self._total or not self._segments:
            return LookupResult(index=index, status=SIDE_OUT_OF_BOUNDS, readable=False)

        position = bisect.bisect_right(self._starts, index) - 1
        if position < 0:
            return LookupResult(index=index, status=SIDE_OUT_OF_BOUNDS, readable=False)
        segment = self._segments[position]
        start = self._starts[position]
        local = index - start
        if local < 0 or local >= segment.observed_length:
            return LookupResult(index=index, status=SIDE_OUT_OF_BOUNDS, readable=False)

        if len(self._segments) == 2:
            status = SIDE_LEFT if position == 0 else SIDE_RIGHT
        else:
            status = SIDE_SEGMENT
        return LookupResult(
            index=index,
            status=status,
            readable=True,
            segment_id=segment.segment_id,
            local_index=local,
            value=segment.values[local],
        )

    def _next_nonempty(self, start: int) -> int | None:
        for position in range(start, len(self._segments)):
            if not self._segments[position].is_empty:
                return position
        return None

    def _observe(
        self,
        *,
        kind: str,
        index: int,
        expected_segment_id: str | None,
        expected_local_index: int | None,
        expected_value: object | None,
        note: str = "",
    ) -> BoundaryCheck:
        expected_readable = expected_segment_id is not None
        observed = self.lookup(index)
        verified = (
            observed.readable == expected_readable
            and observed.segment_id == expected_segment_id
            and observed.local_index == expected_local_index
            and (not expected_readable or observed.value == expected_value)
        )
        return BoundaryCheck(
            index=index,
            kind=kind,
            expected_segment_id=expected_segment_id,
            expected_local_index=expected_local_index,
            expected_readable=expected_readable,
            expected_value=expected_value,
            observed_segment_id=observed.segment_id,
            observed_local_index=observed.local_index,
            observed_readable=observed.readable,
            observed_value=observed.value,
            verified=verified,
            note=note,
        )

    def _observe_boundaries(self) -> list[BoundaryCheck]:
        checks: list[BoundaryCheck] = []
        for position, segment in enumerate(self._segments):
            start = self._starts[position]
            if segment.observed_length > 0:
                checks.append(
                    self._observe(
                        kind="first",
                        index=start,
                        expected_segment_id=segment.segment_id,
                        expected_local_index=0,
                        expected_value=segment.values[0],
                    )
                )
                checks.append(
                    self._observe(
                        kind="last",
                        index=start + segment.observed_length - 1,
                        expected_segment_id=segment.segment_id,
                        expected_local_index=segment.observed_length - 1,
                        expected_value=segment.values[-1],
                    )
                )
            else:
                next_position = self._next_nonempty(position + 1)
                if start < self._total and next_position is not None:
                    next_segment = self._segments[next_position]
                    checks.append(
                        self._observe(
                            kind="empty-carries-position",
                            index=start,
                            expected_segment_id=next_segment.segment_id,
                            expected_local_index=0,
                            expected_value=next_segment.values[0],
                            note="an empty segment does not consume a legal index",
                        )
                    )
                else:
                    checks.append(
                        self._observe(
                            kind="empty-tail",
                            index=start,
                            expected_segment_id=None,
                            expected_local_index=None,
                            expected_value=None,
                            note="the empty tail has no readable position",
                        )
                    )

            if position + 1 < len(self._segments):
                boundary = self._starts[position + 1]
                next_position = self._next_nonempty(position + 1)
                if next_position is None:
                    checks.append(
                        self._observe(
                            kind="boundary",
                            index=boundary,
                            expected_segment_id=None,
                            expected_local_index=None,
                            expected_value=None,
                            note="the right side is empty",
                        )
                    )
                else:
                    next_segment = self._segments[next_position]
                    checks.append(
                        self._observe(
                            kind="boundary",
                            index=boundary,
                            expected_segment_id=next_segment.segment_id,
                            expected_local_index=0,
                            expected_value=next_segment.values[0],
                            note="the boundary belongs to the right side when it is readable",
                        )
                    )

        checks.append(
            self._observe(
                kind="end",
                index=self._total,
                expected_segment_id=None,
                expected_local_index=None,
                expected_value=None,
                note="the first index past the merged record is out of bounds",
            )
        )
        return checks

    def report(self) -> "AggregateReport[Any]":
        checks = self._observe_boundaries()
        elapsed = time.perf_counter() - self._started
        declared_total = sum(
            verdict.declared_length or 0
            for verdict in self._verdicts
            if verdict.length_verified
        )
        return AggregateReport(
            segments=tuple(self._segments),
            starts=tuple(self._starts),
            verdicts=tuple(self._verdicts),
            merged_values=tuple(self._merged),
            total_length=self._total,
            declared_total=declared_total,
            boundary_checks=tuple(checks),
            elapsed_seconds=elapsed,
        )


@dataclass
class AggregateReport(Generic[T]):
    """Compact, replayable result of a whole batch of segments."""

    segments: tuple[PackedSegment[T], ...]
    starts: tuple[int, ...]
    verdicts: tuple[SegmentVerdict[T], ...]
    merged_values: tuple[T, ...]
    total_length: int
    declared_total: int
    boundary_checks: tuple[BoundaryCheck, ...]
    elapsed_seconds: float = 0.0

    def verdict_for(self, segment_id: str) -> SegmentVerdict[T]:
        """Return the verdict owned by ``segment_id``, never by equal values."""
        for verdict in self.verdicts:
            if verdict.segment_id == segment_id:
                return verdict
        raise KeyError(f"No verdict registered for segment id {segment_id!r}")

    def lookup(self, index: int) -> LookupResult[T]:
        """Resolve a global index using the recorded segment boundaries."""
        if isinstance(index, bool) or not isinstance(index, int):
            return LookupResult(index=-1, status=SIDE_OUT_OF_BOUNDS, readable=False)
        if index < 0 or index >= self.total_length or not self.segments:
            return LookupResult(index=index, status=SIDE_OUT_OF_BOUNDS, readable=False)
        position = bisect.bisect_right(self.starts, index) - 1
        if position < 0:
            return LookupResult(index=index, status=SIDE_OUT_OF_BOUNDS, readable=False)
        segment = self.segments[position]
        local = index - self.starts[position]
        if local < 0 or local >= segment.observed_length:
            return LookupResult(index=index, status=SIDE_OUT_OF_BOUNDS, readable=False)
        if len(self.segments) == 2:
            status = SIDE_LEFT if position == 0 else SIDE_RIGHT
        else:
            status = SIDE_SEGMENT
        return LookupResult(
            index=index,
            status=status,
            readable=True,
            segment_id=segment.segment_id,
            local_index=local,
            value=segment.values[local],
        )

    def side_at(self, index: int) -> str:
        """Return the side for a two-segment report, or out-of-bounds."""
        return self.lookup(index).status

    @property
    def invalid_verdicts(self) -> tuple[SegmentVerdict[T], ...]:
        return tuple(verdict for verdict in self.verdicts if not verdict.verified)

    @property
    def length_consistent(self) -> bool:
        return self.total_length == self.declared_total and all(
            verdict.length_verified for verdict in self.verdicts
        )

    @property
    def positions_verified(self) -> bool:
        return all(check.verified for check in self.boundary_checks)

    @property
    def identity_verified(self) -> bool:
        keys = {verdict.content_key for verdict in self.verdicts if verdict.verified}
        return len(keys) == len([verdict for verdict in self.verdicts if verdict.verified])

    @property
    def same_length_distinct(self) -> bool:
        by_length: dict[int, list[str]] = {}
        for verdict in self.verdicts:
            if not verdict.verified or verdict.declared_length is None or verdict.content_key is None:
                continue
            by_length.setdefault(verdict.declared_length, []).append(verdict.content_key)
        for keys in by_length.values():
            if len(set(keys)) != len(keys):
                return False
        return True

    @property
    def failure_isolated(self) -> bool:
        if not self.invalid_verdicts:
            return True
        successful = [verdict for verdict in self.verdicts if verdict.verified]
        return bool(successful) and self.positions_verified

    @property
    def all_verified(self) -> bool:
        return (
            self.length_consistent
            and self.positions_verified
            and self.identity_verified
            and not self.invalid_verdicts
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "segments": [verdict.to_dict() for verdict in self.verdicts],
            "merged_values": list(self.merged_values),
            "total_length": self.total_length,
            "declared_total": self.declared_total,
            "boundary_checks": [check.to_dict() for check in self.boundary_checks],
            "summary": {
                "all_verified": self.all_verified,
                "length_consistent": self.length_consistent,
                "positions_verified": self.positions_verified,
                "identity_verified": self.identity_verified,
                "same_length_distinct": self.same_length_distinct,
                "failure_isolated": self.failure_isolated,
                "missing_declaration_count": len(self.invalid_verdicts),
                "elapsed_seconds": round(self.elapsed_seconds, 6),
            },
        }

    def evidence_json(self) -> str:
        return json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            separators=(",", ":"),
            default=repr,
        )

    @property
    def evidence_bytes(self) -> int:
        return len(self.evidence_json().encode("utf-8"))


class EvidenceLedger:
    """Confirmed evidence keyed by segment id and content digest.

    A lookup by segment id returns only the evidence that belongs to that id.
    If a caller supplies the content key of a different record with the same
    declared length, recall refuses to substitute it.
    """

    def __init__(self) -> None:
        self._entries: dict[str, SegmentVerdict[Any]] = {}

    def confirm(self, verdict: SegmentVerdict[Any]) -> SegmentVerdict[Any]:
        if not verdict.verified or verdict.content_key is None:
            raise EvidenceConflict(f"cannot confirm unverified segment {verdict.segment_id!r}")
        existing = self._entries.get(verdict.segment_id)
        if existing is not None:
            if existing.content_key == verdict.content_key:
                return existing
            raise EvidenceConflict(
                f"segment {verdict.segment_id!r} already has different confirmed evidence"
            )
        self._entries[verdict.segment_id] = verdict
        return verdict

    def recall(self, segment_id: str, content_key: str | None = None) -> SegmentVerdict[Any]:
        try:
            verdict = self._entries[segment_id]
        except KeyError as error:
            raise KeyError(f"No confirmed evidence for segment id {segment_id!r}") from error
        if content_key is not None and verdict.content_key != content_key:
            raise EvidenceConflict(
                f"content key for segment {segment_id!r} does not match confirmed evidence"
            )
        return verdict

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self._entries)


def verify_segments(
    segments: Sequence[tuple[str, object]] | Sequence[PackedSegment[Any]],
    *,
    declared_lengths: Mapping[str, int | None] | None = None,
) -> AggregateReport[Any]:
    """Validate a batch of labelled segments in submission order.

    Args:
        segments: ``(segment_id, values)`` pairs.  ``PackedSegment`` objects are
            accepted as already-valid records.
        declared_lengths: Optional per-id declared lengths.  A mismatch is
            reported on the owning segment and excluded from the merged samples.
    """
    verifier = PackVerifier()
    declared = dict(declared_lengths or {})
    for item in segments:
        if isinstance(item, PackedSegment):
            verifier.add_segment(item.segment_id, item.values, item.declared_length)
            continue
        segment_id, values = item
        verifier.add_segment(segment_id, values, declared.get(segment_id))
    return verifier.report()


def same_length_identity_probe() -> dict[str, Any]:
    """Show that equal declared lengths do not identify two input records."""
    report = verify_segments(
        [
            ("left", [7, 7, 0, 9]),
            ("right", [7, 7, 0, 8]),
        ]
    )
    left = report.verdict_for("left")
    right = report.verdict_for("right")
    left_key = left.content_key
    right_key = right.content_key
    ledger = EvidenceLedger()
    ledger.confirm(left)
    ledger.confirm(right)

    conflict = False
    try:
        ledger.recall("left", right_key)
    except EvidenceConflict:
        conflict = True

    left_first = report.lookup(0)
    right_first = report.lookup(4)
    end_lookup = report.lookup(report.total_length)
    return {
        "same_declared_length": left.declared_length == right.declared_length,
        "different_content_keys": left_key != right_key,
        "left_lookup": left_first.to_dict(),
        "right_lookup": right_first.to_dict(),
        "end_out_of_bounds": end_lookup.out_of_bounds,
        "cross_record_recall_rejected": conflict,
        "ledger_keys": list(ledger.keys),
    }


def build_benchmark_segments(count: int = 200) -> list[tuple[str, list[int]]]:
    """Build short labelled segments without retaining any prefix history."""
    return [
        (f"seg-{position:03d}", [position % 7, position % 5, 0, position % 3])
        for position in range(count)
    ]


def run_performance_probe(count: int = 200) -> dict[str, Any]:
    """Measure the 200-segment time and serialized evidence budgets."""
    segments = build_benchmark_segments(count)
    started = time.perf_counter()
    report = verify_segments(segments)
    elapsed = time.perf_counter() - started
    evidence_bytes = report.evidence_bytes
    return {
        "segment_count": count,
        "declaration_count": len(report.verdicts),
        "total_length": report.total_length,
        "elapsed_seconds": round(elapsed, 6),
        "within_time_budget": elapsed < MAX_PROCESSING_SECONDS,
        "evidence_bytes": evidence_bytes,
        "within_size_budget": evidence_bytes < MAX_EVIDENCE_BYTES,
        "all_verified": report.all_verified,
    }


# Common exercise-facing aliases.  The primary names describe the packed
# (values + declared length + proof) record; these make the verifier usable
# through the generic "segment verifier" vocabulary as well.
Segment = PackedSegment
SegmentVerifier = PackVerifier
BoundaryObservation = BoundaryCheck


__all__ = [
    "AggregateReport",
    "BoundaryObservation",
    "BoundaryCheck",
    "EvidenceConflict",
    "EvidenceLedger",
    "LookupResult",
    "PackVerificationError",
    "PackVerifier",
    "PackedSegment",
    "Segment",
    "SegmentVerdict",
    "SegmentVerifier",
    "SIDE_LEFT",
    "SIDE_RIGHT",
    "SIDE_SEGMENT",
    "SIDE_OUT_OF_BOUNDS",
    "build_benchmark_segments",
    "run_performance_probe",
    "same_length_identity_probe",
    "verify_segments",
]
