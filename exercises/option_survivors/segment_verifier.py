"""Replayable verification of option-list measurement segments.

The exercise models measurement records as ``list[int | None]``:

* ``None`` is a missing reading and is ignored;
* an actual ``0`` is an ordinary recorded sample and is kept.

This module checks, segment by segment, both the *count* of a specified value
and the *ordered* list of surviving samples. The two observations are reported
separately because swapping two non-empty segments can preserve every count
while changing the ordered result. A failed segment keeps its own diagnosis and
is never silently re-attributed to an equally-valued neighbouring segment: the
returned status is keyed by the caller-supplied segment id, not by the values
the segment contains.

The checks are deliberately cheap and memory-bounded: only the count, the
survivors of the current segment and a short diagnosis are retained, never the
full list of prefixes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Generic, TypeVar

T = TypeVar("T")


def survivors(segment: list[T | None]) -> list[T]:
    """Drop missing readings, keeping recorded values (including real zeros)."""
    return [value for value in segment if value is not None]


@dataclass(frozen=True)
class SegmentVerdict(Generic[T]):
    """Public result for one segment, keyed by its own ``segment_id``.

    ``count_verified`` and ``order_verified`` are independent conclusions:
    two segments may agree on a count while disagreeing on the ordered
    survivors. ``diagnosis`` is empty on success and explains the failure
    otherwise, so a failed segment never impersonates a passing neighbour.
    """

    segment_id: str
    expected_count: int
    observed_count: int
    expected_survivors: tuple[T, ...]
    observed_survivors: tuple[T, ...]
    count_verified: bool
    order_verified: bool
    diagnosis: str = ""

    @property
    def verified(self) -> bool:
        """True only when both the count and the order conclusions hold."""
        return self.count_verified and self.order_verified


@dataclass(frozen=True)
class AggregateReport(Generic[T]):
    """Result of checking a whole batch of segments.

    ``total_count`` is the sum of the per-segment counts of ``target`` and
    ``flattened_count`` is the same value counted on the merged record. They
    are equal whenever every segment is well-formed. ``all_verified`` is False
    if any single segment fails, so one bad segment cannot make the aggregate
    pretend to be fully verified.
    """

    target: T
    verdicts: tuple[SegmentVerdict[T], ...]
    total_count: int
    flattened_count: int
    ordered_survivors: tuple[T, ...]
    count_consistent: bool

    @property
    def all_verified(self) -> bool:
        return self.count_consistent and all(verdict.verified for verdict in self.verdicts)

    def verdict_for(self, segment_id: str) -> SegmentVerdict[T]:
        """Return the verdict owned by ``segment_id``.

        Lookup is by id, never by content, so re-reading a confirmed segment
        cannot return the evidence of a different segment that happens to hold
        the same values.
        """
        for verdict in self.verdicts:
            if verdict.segment_id == segment_id:
                return verdict
        raise KeyError(f"No verdict registered for segment id {segment_id!r}")


@dataclass
class SegmentVerifier(Generic[T]):
    """Accumulate per-segment verdicts without storing every prefix.

    Only the running count, the running ordered survivors and the compact
    per-segment verdicts are retained. Each input is validated before use, so a
    malformed segment records its own failure instead of corrupting the total.
    """

    target: T
    _verdicts: list[SegmentVerdict[T]] = field(default_factory=list)
    _total_count: int = 0
    _flattened: list[T] = field(default_factory=list)

    def check_segment(
        self,
        segment_id: str,
        segment: list[T | None],
        *,
        expected_count: int | None = None,
        expected_survivors: list[T] | None = None,
    ) -> SegmentVerdict[T]:
        """Check one segment and attach the verdict to its own id.

        ``expected_count`` / ``expected_survivors`` default to the values
        actually observed, which is useful for recording ground truth. A
        negative expected count is rejected with its own diagnosis.
        """
        diagnosis = self._validate(segment_id, segment, expected_count, expected_survivors)

        kept = survivors(segment) if diagnosis == "" else []
        observed_count = kept.count(self.target)
        if expected_count is None:
            expected_count = observed_count
        if expected_survivors is None:
            expected_survivors = list(kept)

        count_verified = diagnosis == "" and observed_count == expected_count
        order_verified = diagnosis == "" and tuple(kept) == tuple(expected_survivors)
        if diagnosis == "":
            if not count_verified:
                diagnosis = (
                    f"count mismatch: expected {expected_count} occurrence(s) of {self.target!r}, "
                    f"observed {observed_count}"
                )
            elif not order_verified:
                diagnosis = f"order mismatch: expected {expected_survivors!r}, observed {kept!r}"

        verdict = SegmentVerdict(
            segment_id=segment_id,
            expected_count=expected_count,
            observed_count=observed_count,
            expected_survivors=tuple(expected_survivors),
            observed_survivors=tuple(kept),
            count_verified=count_verified,
            order_verified=order_verified,
            diagnosis=diagnosis,
        )

        # Only well-formed segments contribute to the aggregate totals.
        if diagnosis == "":
            self._total_count += observed_count
            self._flattened.extend(kept)
        self._verdicts.append(verdict)
        return verdict

    @staticmethod
    def _validate(
        segment_id: str,
        segment: object,
        expected_count: int | None,
        expected_survivors: object,
    ) -> str:
        if not isinstance(segment_id, str) or not segment_id:
            return "segment id must be a non-empty string"
        if not isinstance(segment, list):
            return f"segment must be a list, got {type(segment).__name__}"
        scalar_types = (int, str, float, bool)
        if any(value is not None and not isinstance(value, scalar_types) for value in segment):
            return "every reading must be a scalar value or None (missing)"
        if expected_count is not None and expected_count < 0:
            return "expected count must be non-negative"
        if expected_survivors is not None and not isinstance(expected_survivors, list):
            return "expected survivors must be a list"
        return ""

    def report(self) -> AggregateReport[T]:
        """Freeze the accumulated checks into a compact, replayable report."""
        flattened_count = self._flattened.count(self.target)
        return AggregateReport(
            target=self.target,
            verdicts=tuple(self._verdicts),
            total_count=self._total_count,
            flattened_count=flattened_count,
            ordered_survivors=tuple(self._flattened),
            count_consistent=self._total_count == flattened_count,
        )


def verify_segments(
    target: T,
    segments: list[tuple[str, list[T | None]]],
    *,
    expectations: dict[str, tuple[int, list[T]]] | None = None,
) -> AggregateReport[T]:
    """Convenience entry point checking a batch of labelled segments.

    Args:
        target: The value whose occurrences are counted (not fixed to zero).
        segments: ``(segment_id, readings)`` pairs in submission order.
        expectations: Optional per-id ``(expected_count, expected_survivors)``.

    Returns:
        An :class:`AggregateReport` with separate count/order conclusions and
        per-segment diagnoses keyed by the caller-supplied ids.
    """
    verifier = SegmentVerifier(target=target)
    expectations = expectations or {}
    for segment_id, segment in segments:
        expected = expectations.get(segment_id)
        if expected is None:
            verifier.check_segment(segment_id, segment)
        else:
            expected_count, expected_survivors = expected
            verifier.check_segment(
                segment_id,
                segment,
                expected_count=expected_count,
                expected_survivors=expected_survivors,
            )
    return verifier.report()
