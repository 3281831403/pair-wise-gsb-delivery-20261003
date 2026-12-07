# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Merge two already-collected exponential histogram data points.

The merge is based only on evidence carried by the inputs. Bucket indices are
interpreted using the scale of the data point that owns them, never by
comparing the raw integers from both inputs. Mergeable inputs are remapped
from their own scales to the coarsest scale that both inputs can represent
and, if necessary, progressively coarsened until the requested bucket limit
is met.

Incompatible inputs produce a rejected result with no partial data point. The
two original inputs remain available for independent export.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from opentelemetry.sdk.metrics._internal.aggregation import AggregationTemporality
from opentelemetry.sdk.metrics._internal.point import (
    Buckets as BucketsPoint,
    ExponentialHistogram,
    ExponentialHistogramDataPoint,
    Metric,
)

DEFAULT_MAX_BUCKETS = 160

# OTLP exponential histograms use scales in the inclusive range [-10, 20].
_MIN_SCALE = -10
_MAX_SCALE = 20

__all__ = [
    "DEFAULT_MAX_BUCKETS",
    "HistogramMergeResult",
    "HistogramSource",
    "IssueSeverity",
    "MergeIssue",
    "MergeStatus",
    "SourceAudit",
    "merge_exponential_histogram_data_points",
    "merge_histogram_sources",
    "merge_metric_pair",
]


class MergeStatus(str, Enum):
    """Whether a merged data point can be delivered."""

    MERGED = "merged"
    REJECTED = "rejected"


class IssueSeverity(str, Enum):
    """Severity of a merge finding."""

    BLOCKING = "blocking"
    WARNING = "warning"


@dataclass(frozen=True)
class MergeIssue:
    """A compatibility or evidence finding."""

    code: str
    message: str
    severity: str = IssueSeverity.BLOCKING.value
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HistogramSource:
    """One collected exponential histogram and its metric identity."""

    source_id: str
    point: ExponentialHistogramDataPoint
    metric_name: str
    unit: str | None = None
    description: str | None = None
    aggregation_temporality: AggregationTemporality | int | None = None

    @classmethod
    def from_metric(
        cls,
        source_id: str,
        metric: Metric,
        point: ExponentialHistogramDataPoint | None = None,
    ) -> "HistogramSource":
        """Build a source from an exported SDK ``Metric``."""

        if not isinstance(metric, Metric):
            raise TypeError("metric must be an opentelemetry SDK Metric")
        if not isinstance(metric.data, ExponentialHistogram):
            raise TypeError("metric.data must be an ExponentialHistogram")

        if point is None:
            if len(metric.data.data_points) != 1:
                raise ValueError("a metric with multiple points requires an explicit point")
            point = metric.data.data_points[0]

        return cls(
            source_id=source_id,
            point=point,
            metric_name=metric.name,
            unit=metric.unit,
            description=metric.description,
            aggregation_temporality=metric.data.aggregation_temporality,
        )

    @classmethod
    def from_data_point(
        cls,
        source_id: str,
        point: ExponentialHistogramDataPoint,
        *,
        metric_name: str,
        unit: str | None = None,
        description: str | None = None,
        aggregation_temporality: AggregationTemporality | int | None = None,
    ) -> "HistogramSource":
        """Build a source from a data point and its external metric identity."""

        if not isinstance(point, ExponentialHistogramDataPoint):
            raise TypeError("point must be an ExponentialHistogramDataPoint")
        return cls(
            source_id=source_id,
            point=point,
            metric_name=metric_name,
            unit=unit,
            description=description,
            aggregation_temporality=aggregation_temporality,
        )


@dataclass(frozen=True)
class SourceAudit:
    """Provenance and precision used for one input."""

    source_id: str
    metric_name: str
    unit: str | None
    source_scale: int
    output_scale: int | None
    scale_shift: int | None
    start_time_unix_nano: int
    time_unix_nano: int
    count: int
    zero_count: int
    sum: int | float
    min: float | None
    max: float | None
    positive_offset: int | None
    negative_offset: int | None
    extrema_evidence: str
    aligned_positive: tuple[tuple[int, int], ...]
    aligned_negative: tuple[tuple[int, int], ...]
    attributes: Mapping[str, Any]


@dataclass(frozen=True)
class HistogramMergeResult:
    """The merged point, or the reasons that merging was not possible."""

    status: MergeStatus
    common_scale: int | None
    max_buckets: int
    sources: tuple[SourceAudit, ...]
    issues: tuple[MergeIssue, ...]
    point: ExponentialHistogramDataPoint | None = None
    metric: Metric | None = None
    unavailable_fields: tuple[str, ...] = ()

    @property
    def merged(self) -> bool:
        return self.status is MergeStatus.MERGED

    @property
    def delivery_action(self) -> str:
        if self.merged:
            return "send_merged_exponential_histogram"
        return "send_both_inputs_independently"

    @property
    def source_scales(self) -> tuple[int, ...]:
        """The original scale of every input, in source order."""

        return tuple(audit.source_scale for audit in self.sources)

    def get_source(self, source_id: str) -> SourceAudit:
        """Return the audit for one input by its caller-provided identifier."""

        for audit in self.sources:
            if audit.source_id == source_id:
                return audit
        raise KeyError(source_id)

    def to_report(self) -> dict[str, Any]:
        """Return a JSON-serializable audit and delivery report."""

        return {
            "status": self.status.value,
            "merged": self.merged,
            "delivery_action": self.delivery_action,
            "common_scale": self.common_scale,
            "max_buckets": self.max_buckets,
            "unavailable_fields": list(self.unavailable_fields),
            "issues": [_issue_to_dict(issue) for issue in self.issues],
            "sources": [_audit_to_dict(audit) for audit in self.sources],
            "merged_point": (
                json.loads(self.point.to_json(indent=None)) if self.point is not None else None
            ),
            "merged_metric": (
                json.loads(self.metric.to_json(indent=None)) if self.metric is not None else None
            ),
        }

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(
            self.to_report(),
            ensure_ascii=False,
            indent=indent,
            default=str,
            allow_nan=False,
        )


def merge_metric_pair(
    left_metric: Metric,
    right_metric: Metric,
    *,
    left_source_id: str = "route-a",
    right_source_id: str = "route-b",
    max_buckets: int = DEFAULT_MAX_BUCKETS,
) -> HistogramMergeResult:
    """Merge the sole exponential histogram point in two metrics."""

    left = HistogramSource.from_metric(left_source_id, left_metric)
    right = HistogramSource.from_metric(right_source_id, right_metric)
    return merge_histogram_sources(left, right, max_buckets=max_buckets)


def merge_exponential_histogram_data_points(
    left_point: ExponentialHistogramDataPoint,
    right_point: ExponentialHistogramDataPoint,
    *,
    metric_name: str,
    unit: str | None = None,
    description: str | None = None,
    aggregation_temporality: AggregationTemporality | int | None = None,
    left_source_id: str = "left",
    right_source_id: str = "right",
    max_buckets: int = DEFAULT_MAX_BUCKETS,
) -> HistogramMergeResult:
    """Merge two data points that share an externally supplied metric identity."""

    left = HistogramSource.from_data_point(
        left_source_id,
        left_point,
        metric_name=metric_name,
        unit=unit,
        description=description,
        aggregation_temporality=aggregation_temporality,
    )
    right = HistogramSource.from_data_point(
        right_source_id,
        right_point,
        metric_name=metric_name,
        unit=unit,
        description=description,
        aggregation_temporality=aggregation_temporality,
    )
    return merge_histogram_sources(left, right, max_buckets=max_buckets)


def merge_histogram_sources(
    left: HistogramSource,
    right: HistogramSource,
    *,
    max_buckets: int = DEFAULT_MAX_BUCKETS,
) -> HistogramMergeResult:
    """Merge two compatible collected exponential histogram sources."""

    _validate_max_buckets(max_buckets)
    if not isinstance(left, HistogramSource) or not isinstance(right, HistogramSource):
        raise TypeError("merge inputs must be HistogramSource instances")
    if not isinstance(left.point, ExponentialHistogramDataPoint) or not isinstance(
        right.point, ExponentialHistogramDataPoint
    ):
        raise TypeError("HistogramSource.point must be an ExponentialHistogramDataPoint")

    sources = (left, right)
    issues: list[MergeIssue] = []
    for source in sources:
        _validate_source(source, issues)

    _check_identity(left, right, issues)
    _check_temporality(left, right, issues)
    _check_time_windows(left, right, issues)

    if _has_blocking_issues(issues):
        audits = tuple(
            _build_audit(source, output_scale=None, scale_shift=None, aligned={})
            for source in sources
        )
        return HistogramMergeResult(
            status=MergeStatus.REJECTED,
            common_scale=None,
            max_buckets=max_buckets,
            sources=audits,
            issues=tuple(issues),
        )

    # A common scale cannot be finer than either input. Only coarsen further
    # when the requested bucket limit cannot be met at that scale.
    target_scale = min(left.point.scale, right.point.scale)
    while True:
        aligned_by_source = [_align_source(source, target_scale) for source in sources]
        largest_span = _largest_bucket_span(aligned_by_source)
        if largest_span < max_buckets:
            break

        if target_scale <= _MIN_SCALE:
            issues.append(
                MergeIssue(
                    code="MAX_BUCKETS_UNSATISFIABLE",
                    message=(
                        "The requested bucket limit cannot be met without going "
                        "below the minimum OTLP exponential histogram scale."
                    ),
                    details={
                        "target_scale": target_scale,
                        "max_buckets": max_buckets,
                        "largest_span": largest_span,
                    },
                )
            )
            audits = tuple(
                _build_audit(source, output_scale=None, scale_shift=None, aligned={})
                for source in sources
            )
            return HistogramMergeResult(
                status=MergeStatus.REJECTED,
                common_scale=None,
                max_buckets=max_buckets,
                sources=audits,
                issues=tuple(issues),
            )

        target_scale -= 1

    combined: dict[str, dict[int, int]] = {
        "positive": defaultdict(int),
        "negative": defaultdict(int),
    }
    for aligned in aligned_by_source:
        for side in ("positive", "negative"):
            for index, count in aligned[side].items():
                combined[side][index] += count

    merged_point = _build_merged_point(
        left,
        right,
        target_scale,
        combined["positive"],
        combined["negative"],
        issues,
    )
    merged_metric = Metric(
        name=left.metric_name,
        description=left.description if left.description is not None else right.description,
        unit=_normalized_unit(left.unit),
        data=ExponentialHistogram(
            data_points=[merged_point],
            aggregation_temporality=_merged_temporality(left),
        ),
    )

    audits = tuple(
        _build_audit(
            source,
            output_scale=target_scale,
            scale_shift=source.point.scale - target_scale,
            aligned=aligned_by_source[index],
        )
        for index, source in enumerate(sources)
    )

    return HistogramMergeResult(
        status=MergeStatus.MERGED,
        common_scale=target_scale,
        max_buckets=max_buckets,
        sources=audits,
        issues=tuple(issues),
        point=merged_point,
        metric=merged_metric,
        unavailable_fields=_unavailable_extrema_fields(merged_point),
    )


def _validate_max_buckets(max_buckets: int) -> None:
    if isinstance(max_buckets, bool) or not isinstance(max_buckets, int):
        raise TypeError("max_buckets must be an integer")
    if max_buckets < 2:
        raise ValueError("max_buckets must be at least 2")


def _has_blocking_issues(issues: list[MergeIssue]) -> bool:
    return any(issue.severity == IssueSeverity.BLOCKING.value for issue in issues)


def _validate_source(source: HistogramSource, issues: list[MergeIssue]) -> None:
    point = source.point

    if (
        isinstance(point.scale, bool)
        or not isinstance(point.scale, int)
        or point.scale < _MIN_SCALE
        or point.scale > _MAX_SCALE
    ):
        issues.append(
            MergeIssue(
                code="INVALID_SCALE",
                message=f"{source.source_id} has a scale outside the OTLP range.",
                details={
                    "source_id": source.source_id,
                    "scale": point.scale,
                    "minimum": _MIN_SCALE,
                    "maximum": _MAX_SCALE,
                },
            )
        )

    bucket_total = 0
    for side in ("positive", "negative"):
        buckets = getattr(point, side)
        if not isinstance(buckets, BucketsPoint):
            issues.append(
                MergeIssue(
                    code="INVALID_BUCKETS",
                    message=f"{source.source_id} has an invalid {side} bucket object.",
                    details={"source_id": source.source_id, "side": side},
                )
            )
            continue

        if isinstance(buckets.offset, bool) or not isinstance(buckets.offset, int):
            issues.append(
                MergeIssue(
                    code="INVALID_BUCKET_OFFSET",
                    message=f"{source.source_id} has an invalid {side} bucket offset.",
                    details={
                        "source_id": source.source_id,
                        "side": side,
                        "offset": buckets.offset,
                    },
                )
            )

        for position, count in enumerate(buckets.bucket_counts):
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                issues.append(
                    MergeIssue(
                        code="INVALID_BUCKET_COUNT",
                        message=f"{source.source_id} has an invalid {side} bucket count.",
                        details={
                            "source_id": source.source_id,
                            "side": side,
                            "position": position,
                            "count": count,
                        },
                    )
                )
            else:
                bucket_total += count

    if isinstance(point.count, bool) or not isinstance(point.count, int) or point.count < 0:
        issues.append(
            MergeIssue(
                code="INVALID_COUNT",
                message=f"{source.source_id} has an invalid total count.",
                details={"source_id": source.source_id, "count": point.count},
            )
        )
    elif (
        isinstance(point.zero_count, bool)
        or not isinstance(point.zero_count, int)
        or point.zero_count < 0
    ):
        issues.append(
            MergeIssue(
                code="INVALID_ZERO_COUNT",
                message=f"{source.source_id} has an invalid zero count.",
                details={"source_id": source.source_id, "zero_count": point.zero_count},
            )
        )
    elif point.zero_count > point.count:
        issues.append(
            MergeIssue(
                code="COUNT_EVIDENCE_MISMATCH",
                message=f"{source.source_id} has more zero counts than total counts.",
                details={"source_id": source.source_id, "count": point.count, "zero_count": point.zero_count},
            )
        )
    elif bucket_total + point.zero_count != point.count:
        issues.append(
            MergeIssue(
                code="COUNT_EVIDENCE_MISMATCH",
                message=(
                    f"{source.source_id} count does not equal positive, negative, "
                    "and zero bucket evidence."
                ),
                details={
                    "source_id": source.source_id,
                    "count": point.count,
                    "zero_count": point.zero_count,
                    "bucket_count_total": bucket_total,
                },
            )
        )

    if isinstance(point.sum, bool) or not isinstance(point.sum, (int, float)):
        issues.append(
            MergeIssue(
                code="INVALID_SUM",
                message=f"{source.source_id} has a non-numeric sum.",
                severity=IssueSeverity.WARNING.value,
                details={"source_id": source.source_id, "sum": str(point.sum)},
            )
        )
    elif not math.isfinite(point.sum):
        issues.append(
            MergeIssue(
                code="INVALID_SUM",
                message=f"{source.source_id} has a non-finite sum.",
                severity=IssueSeverity.WARNING.value,
                details={"source_id": source.source_id, "sum": str(point.sum)},
            )
        )

    for field_name in ("min", "max"):
        value = getattr(point, field_name)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            issues.append(
                MergeIssue(
                    code="INVALID_EXTREMUM",
                    message=f"{source.source_id} has a non-finite {field_name}.",
                    severity=IssueSeverity.WARNING.value,
                    details={"source_id": source.source_id, field_name: str(value)},
                )
            )


def _check_identity(
    left: HistogramSource,
    right: HistogramSource,
    issues: list[MergeIssue],
) -> None:
    if left.metric_name != right.metric_name:
        issues.append(
            MergeIssue(
                code="METRIC_NAME_MISMATCH",
                message="The two sources belong to different metric names.",
                details={
                    "left_source_id": left.source_id,
                    "right_source_id": right.source_id,
                    "left_metric_name": left.metric_name,
                    "right_metric_name": right.metric_name,
                },
            )
        )

    left_unit = _normalized_unit(left.unit)
    right_unit = _normalized_unit(right.unit)
    if left_unit != right_unit:
        issues.append(
            MergeIssue(
                code="UNIT_MISMATCH",
                message="The two sources use different units.",
                details={"left_unit": left_unit, "right_unit": right_unit},
            )
        )

    left_attributes = _attributes_dict(left.point.attributes)
    right_attributes = _attributes_dict(right.point.attributes)
    if left_attributes != right_attributes:
        issues.append(
            MergeIssue(
                code="ATTRIBUTES_MISMATCH",
                message="The two points describe different attribute sets.",
                details={
                    "left_attributes": left_attributes,
                    "right_attributes": right_attributes,
                },
            )
        )


def _check_temporality(
    left: HistogramSource,
    right: HistogramSource,
    issues: list[MergeIssue],
) -> None:
    left_temporality = _temporality_value(left.aggregation_temporality)
    right_temporality = _temporality_value(right.aggregation_temporality)

    if (
        left_temporality is None
        or right_temporality is None
        or left_temporality == AggregationTemporality.UNSPECIFIED.value
        or right_temporality == AggregationTemporality.UNSPECIFIED.value
    ):
        issues.append(
            MergeIssue(
                code="TEMPORALITY_UNVERIFIED",
                message="Aggregation temporality is missing, invalid, or unspecified.",
                details={
                    "left_temporality": left.aggregation_temporality,
                    "right_temporality": right.aggregation_temporality,
                },
            )
        )
        return

    if left_temporality != right_temporality:
        issues.append(
            MergeIssue(
                code="TEMPORALITY_MISMATCH",
                message="The two sources use different aggregation temporalities.",
                details={
                    "left_temporality": left_temporality,
                    "right_temporality": right_temporality,
                },
            )
        )


def _check_time_windows(
    left: HistogramSource,
    right: HistogramSource,
    issues: list[MergeIssue],
) -> None:
    left_point = left.point
    right_point = right.point
    left_window = (left_point.start_time_unix_nano, left_point.time_unix_nano)
    right_window = (right_point.start_time_unix_nano, right_point.time_unix_nano)

    invalid_windows = False
    for source, window in ((left, left_window), (right, right_window)):
        start, end = window
        if (
            isinstance(start, bool)
            or not isinstance(start, int)
            or isinstance(end, bool)
            or not isinstance(end, int)
            or start < 0
            or end < 0
            or start > end
        ):
            invalid_windows = True
            issues.append(
                MergeIssue(
                    code="INVALID_TIME_WINDOW",
                    message=f"{source.source_id} has an invalid time window.",
                    details={"source_id": source.source_id, "window": _window_details(window)},
                )
            )

    if invalid_windows:
        return

    if left_window == right_window:
        return

    # An intersection without identical boundaries cannot be split back into
    # sub-interval counts from the bucket evidence alone. Do not coarsen or
    # add counts before this check: partial overlap must stay a hard failure.
    overlap_start = max(left_window[0], right_window[0])
    overlap_end = min(left_window[1], right_window[1])
    if overlap_start >= overlap_end:
        older_is_left = left_point.time_unix_nano <= right_point.start_time_unix_nano
        issues.append(
            MergeIssue(
                code="EXPIRED_OR_DISJOINT_TIME_WINDOWS",
                message=(
                    "The time windows do not overlap. An expired earlier point must "
                    "not be counted into the next window; export both points separately."
                ),
                details={
                    "left_window": _window_details(left_window),
                    "right_window": _window_details(right_window),
                    "older_source": "left" if older_is_left else "right",
                    "older_source_id": left.source_id if older_is_left else right.source_id,
                    "overlap_start_unix_nano": overlap_start,
                    "overlap_end_unix_nano": overlap_end,
                },
            )
        )
        return

    left_contains_right = (
        left_point.start_time_unix_nano <= right_point.start_time_unix_nano
        and right_point.time_unix_nano <= left_point.time_unix_nano
    )
    right_contains_left = (
        right_point.start_time_unix_nano <= left_point.start_time_unix_nano
        and left_point.time_unix_nano <= right_point.time_unix_nano
    )
    code = (
        "CONTAINED_TIME_WINDOW"
        if left_contains_right or right_contains_left
        else "PARTIALLY_OVERLAPPING_TIME_WINDOWS"
    )
    issues.append(
        MergeIssue(
            code=code,
            message=(
                "The time windows intersect but are not identical. The collected "
                "buckets contain no counts for the overlapping sub-interval, so "
                "adding the histograms would misattribute or double-count counts."
            ),
            details={
                "left_window": _window_details(left_window),
                "right_window": _window_details(right_window),
                "overlap_start_unix_nano": overlap_start,
                "overlap_end_unix_nano": overlap_end,
                "overlap_duration_unix_nano": overlap_end - overlap_start,
                "has_overlap_subdivision": False,
            },
        )
    )


def _align_source(
    source: HistogramSource,
    target_scale: int,
) -> dict[str, dict[int, int]]:
    shift = source.point.scale - target_scale
    aligned: dict[str, dict[int, int]] = {
        "positive": defaultdict(int),
        "negative": defaultdict(int),
    }

    for side in ("positive", "negative"):
        buckets = getattr(source.point, side)
        for position, count in enumerate(buckets.bucket_counts):
            if not count:
                continue
            source_index = buckets.offset + position
            common_index = source_index >> shift
            aligned[side][common_index] += count

    return {side: dict(sorted(counts.items())) for side, counts in aligned.items()}


def _largest_bucket_span(aligned_by_source: list[dict[str, dict[int, int]]]) -> int:
    largest_span = 0
    for aligned in aligned_by_source:
        for side in ("positive", "negative"):
            counts = aligned[side]
            if counts:
                largest_span = max(largest_span, max(counts) - min(counts))
    return largest_span


def _build_buckets(counts: Mapping[int, int]) -> BucketsPoint:
    if not counts:
        return BucketsPoint(offset=0, bucket_counts=())
    offset = min(counts)
    end = max(counts)
    return BucketsPoint(
        offset=offset,
        bucket_counts=tuple(counts.get(index, 0) for index in range(offset, end + 1)),
    )


def _build_merged_point(
    left: HistogramSource,
    right: HistogramSource,
    target_scale: int,
    positive_counts: Mapping[int, int],
    negative_counts: Mapping[int, int],
    issues: list[MergeIssue],
) -> ExponentialHistogramDataPoint:
    merged_min, merged_max = _merge_extrema(left, right, issues)

    return ExponentialHistogramDataPoint(
        attributes=left.point.attributes,
        start_time_unix_nano=left.point.start_time_unix_nano,
        time_unix_nano=left.point.time_unix_nano,
        count=left.point.count + right.point.count,
        sum=left.point.sum + right.point.sum,
        scale=target_scale,
        zero_count=left.point.zero_count + right.point.zero_count,
        positive=_build_buckets(positive_counts),
        negative=_build_buckets(negative_counts),
        flags=left.point.flags | right.point.flags,
        min=merged_min,
        max=merged_max,
        exemplars=(*left.point.exemplars, *right.point.exemplars),
    )


def _merge_extrema(
    left: HistogramSource,
    right: HistogramSource,
    issues: list[MergeIssue],
) -> tuple[float | None, float | None]:
    minimum_candidates: list[float] = []
    maximum_candidates: list[float] = []
    unavailable: set[str] = set()
    non_empty_sources = 0

    for source in (left, right):
        point = source.point
        evidence, minimum, maximum = _extrema_evidence(point)
        if evidence != "empty":
            non_empty_sources += 1

        if evidence == "recorded" and minimum is not None and maximum is not None:
            minimum_candidates.append(minimum)
            maximum_candidates.append(maximum)
        elif evidence == "zero_only":
            minimum_candidates.append(0.0)
            maximum_candidates.append(0.0)
        elif evidence == "partial_recorded":
            if minimum is not None:
                minimum_candidates.append(minimum)
            else:
                unavailable.add("min")
            if maximum is not None:
                maximum_candidates.append(maximum)
            else:
                unavailable.add("max")
            issues.append(
                MergeIssue(
                    code="EXTREMA_EVIDENCE_INCOMPLETE",
                    message=(
                        f"{source.source_id} has only part of its recorded extrema; "
                        "the missing fields cannot be proven."
                    ),
                    severity=IssueSeverity.WARNING.value,
                    details={
                        "source_id": source.source_id,
                        "extrema_evidence": evidence,
                        "available_fields": [
                            field_name
                            for field_name, value in (("min", minimum), ("max", maximum))
                            if value is not None
                        ],
                    },
                )
            )
        elif evidence in ("bucket_range_only", "unverified"):
            unavailable.update(("min", "max"))
            issues.append(
                MergeIssue(
                    code="EXTREMA_EVIDENCE_INCOMPLETE",
                    message=(
                        f"{source.source_id} has non-empty buckets but no recorded "
                        "min/max; exact combined extrema cannot be proven."
                    ),
                    severity=IssueSeverity.WARNING.value,
                    details={
                        "source_id": source.source_id,
                        "extrema_evidence": evidence,
                        "positive_offset": point.positive.offset,
                        "negative_offset": point.negative.offset,
                    },
                )
            )
        elif evidence == "empty":
            issues.append(
                MergeIssue(
                    code="SOURCE_HAS_NO_RANGE_EVIDENCE",
                    message=(
                        f"{source.source_id} has no measurements, extrema, or bucket "
                        "range and therefore contributes no provable bounds."
                    ),
                    severity=IssueSeverity.WARNING.value,
                    details={"source_id": source.source_id},
                )
            )

    if non_empty_sources == 0:
        unavailable.update(("min", "max"))

    merged_min = min(minimum_candidates) if minimum_candidates and "min" not in unavailable else None
    merged_max = max(maximum_candidates) if maximum_candidates and "max" not in unavailable else None
    return merged_min, merged_max


def _extrema_evidence(
    point: ExponentialHistogramDataPoint,
) -> tuple[str, float | None, float | None]:
    bucket_total = sum(
        count
        for side in ("positive", "negative")
        for count in getattr(point, side).bucket_counts
    )
    valid_min = _finite_number(point.min)
    valid_max = _finite_number(point.max)

    if point.count == 0 and bucket_total == 0 and point.zero_count == 0:
        return "empty", None, None
    if point.count > 0 and point.count == point.zero_count and bucket_total == 0:
        return "zero_only", 0.0, 0.0
    if valid_min is not None and valid_max is not None:
        return "recorded", valid_min, valid_max
    if valid_min is not None or valid_max is not None:
        return "partial_recorded", valid_min, valid_max
    if bucket_total > 0:
        return "bucket_range_only", None, None
    return "unverified", None, None


def _finite_number(value: Any) -> float | None:
    if (
        value is None
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        return None
    return float(value)


def _unavailable_extrema_fields(
    merged_point: ExponentialHistogramDataPoint,
) -> tuple[str, ...]:
    unavailable: list[str] = []
    if merged_point.min is None:
        unavailable.append("min")
    if merged_point.max is None:
        unavailable.append("max")
    return tuple(unavailable)


def _build_audit(
    source: HistogramSource,
    *,
    output_scale: int | None,
    scale_shift: int | None,
    aligned: Mapping[str, Mapping[int, int]],
) -> SourceAudit:
    point = source.point
    evidence, _, _ = _extrema_evidence(point)
    return SourceAudit(
        source_id=source.source_id,
        metric_name=source.metric_name,
        unit=_normalized_unit(source.unit),
        source_scale=point.scale,
        output_scale=output_scale,
        scale_shift=scale_shift,
        start_time_unix_nano=point.start_time_unix_nano,
        time_unix_nano=point.time_unix_nano,
        count=point.count,
        zero_count=point.zero_count,
        sum=point.sum,
        min=point.min,
        max=point.max,
        positive_offset=point.positive.offset,
        negative_offset=point.negative.offset,
        extrema_evidence=evidence,
        aligned_positive=tuple(sorted(aligned.get("positive", {}).items())),
        aligned_negative=tuple(sorted(aligned.get("negative", {}).items())),
        attributes=_attributes_dict(point.attributes),
    )


def _issue_to_dict(issue: MergeIssue) -> dict[str, Any]:
    return {
        "code": issue.code,
        "message": issue.message,
        "severity": issue.severity,
        "details": dict(issue.details),
    }


def _audit_to_dict(audit: SourceAudit) -> dict[str, Any]:
    return {
        "source_id": audit.source_id,
        "metric_name": audit.metric_name,
        "unit": audit.unit,
        "precision": {
            "input_scale": audit.source_scale,
            "output_scale": audit.output_scale,
            "scale_shift": audit.scale_shift,
        },
        "time_window_unix_nano": {
            "start": audit.start_time_unix_nano,
            "end": audit.time_unix_nano,
        },
        "count": audit.count,
        "zero_count": audit.zero_count,
        "sum": audit.sum,
        "min": audit.min,
        "max": audit.max,
        "extrema_evidence": audit.extrema_evidence,
        "source_bucket_offsets": {
            "positive": audit.positive_offset,
            "negative": audit.negative_offset,
        },
        "aligned_buckets_at_output_scale": {
            "positive": {str(index): count for index, count in audit.aligned_positive},
            "negative": {str(index): count for index, count in audit.aligned_negative},
        },
        "attributes": dict(audit.attributes),
    }


def _temporality_value(value: AggregationTemporality | int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, AggregationTemporality):
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _merged_temporality(source: HistogramSource) -> AggregationTemporality:
    value = _temporality_value(source.aggregation_temporality)
    if value is None:
        return AggregationTemporality.UNSPECIFIED
    return AggregationTemporality(value)


def _normalized_unit(unit: str | None) -> str | None:
    if unit == "":
        return None
    return unit


def _attributes_dict(attributes: Any) -> dict[str, Any]:
    if attributes is None:
        return {}
    try:
        return dict(attributes)
    except (TypeError, ValueError):
        return {"<invalid attributes>": repr(attributes)}


def _window_details(window: tuple[int, int]) -> dict[str, int]:
    return {"start_unix_nano": window[0], "end_unix_nano": window[1]}
