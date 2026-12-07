# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Local trial for merging collected exponential histogram data points.

Run from the repository root:

    .venv\\Scripts\\python.exe scripts\\exponential_histogram_merge_trial.py
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for source_path in (
    REPO_ROOT / "opentelemetry-sdk" / "src",
    REPO_ROOT / "opentelemetry-api" / "src",
    REPO_ROOT / "opentelemetry-semantic-conventions" / "src",
    REPO_ROOT / "tests" / "opentelemetry-test-utils" / "src",
):
    if source_path.is_dir() and str(source_path) not in sys.path:
        sys.path.insert(0, str(source_path))

from opentelemetry.context import Context
from opentelemetry.sdk.metrics._internal.aggregation import (
    AggregationTemporality,
    _ExplicitBucketHistogramAggregation,
    _ExponentialBucketHistogramAggregation,
)
from opentelemetry.sdk.metrics._internal.exponential_histogram.merge import (
    HistogramSource,
    merge_histogram_sources,
)
from opentelemetry.sdk.metrics._internal.measurement import Measurement
from opentelemetry.sdk.metrics._internal.point import (
    Buckets,
    ExponentialHistogramDataPoint,
)
from opentelemetry.sdk.metrics._internal.view import _default_reservoir_factory

TASK_ID = "61277"
METRIC_NAME = "local.trial.exponential.duration"
METRIC_UNIT = "s"
NARROW_POSITIVE_VALUES = [2.0, 2.0625, 2.125]
BROAD_BIDIRECTIONAL_VALUES = [0.0, 0.015625, 1024.0, -2.0, -16.0]


class CheckRecorder:
    def __init__(self) -> None:
        self.checks: list[dict[str, object]] = []

    def check(self, condition: bool, message: str) -> None:
        self.checks.append({"check": message, "passed": bool(condition)})
        if not condition:
            raise AssertionError(message)


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def decode_buckets(buckets: Buckets) -> dict[int, int]:
    return {
        buckets.offset + position: count
        for position, count in enumerate(buckets.bucket_counts)
        if count
    }


def collect_exponential(
    values: list[float],
    *,
    max_scale: int = 8,
    max_size: int = 8,
    record_min_max: bool = True,
) -> ExponentialHistogramDataPoint:
    aggregation = _ExponentialBucketHistogramAggregation(
        {},
        _default_reservoir_factory(_ExponentialBucketHistogramAggregation),
        AggregationTemporality.DELTA,
        100,
        max_size=max_size,
        max_scale=max_scale,
        record_min_max=record_min_max,
    )
    context = Context()
    for index, value in enumerate(values, start=101):
        aggregation.aggregate(
            Measurement(value, index, Mock(), context),
            should_sample_exemplar=False,
        )
    return aggregation.collect(AggregationTemporality.DELTA, 200)


def source_from_point(
    source_id: str,
    point: ExponentialHistogramDataPoint,
) -> HistogramSource:
    return HistogramSource(
        source_id=source_id,
        point=point,
        metric_name=METRIC_NAME,
        unit=METRIC_UNIT,
        aggregation_temporality=AggregationTemporality.DELTA,
    )


def simple_point(
    *,
    start: int = 100,
    end: int = 200,
    positive_count: int = 1,
    sum_value: float = 1.0,
    min_value: float | None = 1.0,
    max_value: float | None = 1.0,
    attributes: dict[str, str] | None = None,
) -> ExponentialHistogramDataPoint:
    return ExponentialHistogramDataPoint(
        attributes=attributes or {"route": "local-trial"},
        start_time_unix_nano=start,
        time_unix_nano=end,
        count=positive_count,
        sum=sum_value,
        scale=0,
        zero_count=0,
        positive=Buckets(offset=0, bucket_counts=(positive_count,)),
        negative=Buckets(offset=0, bucket_counts=()),
        flags=0,
        min=min_value,
        max=max_value,
    )


def run_mergeable_trial() -> dict[str, object]:
    section("Scenario 1: narrow positive range plus broad bidirectional range")
    checks = CheckRecorder()

    narrow = collect_exponential(NARROW_POSITIVE_VALUES)
    broad = collect_exponential(BROAD_BIDIRECTIONAL_VALUES)
    common_scale = min(narrow.scale, broad.scale)
    reference = collect_exponential(
        NARROW_POSITIVE_VALUES + BROAD_BIDIRECTIONAL_VALUES,
        max_scale=common_scale,
    )

    narrow_map = decode_buckets(narrow.positive)
    broad_positive_map = decode_buckets(broad.positive)
    broad_negative_map = decode_buckets(broad.negative)
    print(f"narrow scale={narrow.scale}, offset={narrow.positive.offset}, buckets={narrow_map}")
    print(f"broad scale={broad.scale}, offset={broad.positive.offset}")
    print(f"broad positive={broad_positive_map}, negative={broad_negative_map}")

    naive_positive: Counter[int] = Counter(narrow_map)
    naive_positive.update(broad_positive_map)
    print(f"incorrect raw-index sum={dict(sorted(naive_positive.items()))}")

    result = merge_histogram_sources(
        source_from_point("narrow-positive-route", narrow),
        source_from_point("broad-bidirectional-route", broad),
        max_buckets=8,
    )
    merged_positive = decode_buckets(result.point.positive)
    merged_negative = decode_buckets(result.point.negative)
    reference_positive = decode_buckets(reference.positive)
    reference_negative = decode_buckets(reference.negative)

    print(f"merged scale={result.common_scale}")
    print(f"merged positive={merged_positive}, negative={merged_negative}")
    print(
        f"zero_count={result.point.zero_count}, count={result.point.count}, "
        f"sum={result.point.sum}, min={result.point.min}, max={result.point.max}"
    )
    print(f"reference positive={reference_positive}, negative={reference_negative}")

    checks.check(result.merged, "identity, unit, time window, and Delta temporality match")
    checks.check(result.common_scale == -2, "common proven precision is scale -2")
    checks.check(result.point.scale == reference.scale == -2, "merged scale matches recomputation")
    checks.check(merged_positive == reference_positive, "positive buckets match recomputation")
    checks.check(merged_negative == reference_negative, "negative buckets match recomputation")
    checks.check(result.point.count == reference.count == 8, "total count is 8")
    checks.check(result.point.zero_count == reference.zero_count == 1, "zero count is 1")
    checks.check(result.point.sum == reference.sum == 1012.203125, "total sum matches")
    checks.check(result.point.min == reference.min == -16.0, "minimum matches")
    checks.check(result.point.max == reference.max == 1024.0, "maximum matches")
    checks.check(dict(naive_positive) != merged_positive, "raw identical indices were not added")

    narrow_audit, broad_audit = result.sources
    checks.check(
        narrow_audit.source_scale == 6 and narrow_audit.output_scale == -2,
        "narrow source records input and output precision",
    )
    checks.check(
        broad_audit.source_scale == -2 and broad_audit.output_scale == -2,
        "broad source records input and output precision",
    )
    checks.check(dict(narrow_audit.aligned_positive) == {0: 3}, "narrow 63/66/69 align to 0")

    for audit in result.sources:
        print(
            f"audit {audit.source_id}: input={audit.source_scale}, output={audit.output_scale}, "
            f"shift={audit.scale_shift}, positive={dict(audit.aligned_positive)}, "
            f"negative={dict(audit.aligned_negative)}"
        )

    return {
        "checks": checks.checks,
        "source_values": {
            "narrow_positive": NARROW_POSITIVE_VALUES,
            "broad_bidirectional": BROAD_BIDIRECTIONAL_VALUES,
        },
        "source_scales": {"narrow": narrow.scale, "broad": broad.scale},
        "incorrect_raw_index_sum": {str(k): v for k, v in sorted(naive_positive.items())},
        "merged_buckets": {
            "positive": {str(k): v for k, v in sorted(merged_positive.items())},
            "negative": {str(k): v for k, v in sorted(merged_negative.items())},
        },
        "reference_buckets": {
            "positive": {str(k): v for k, v in sorted(reference_positive.items())},
            "negative": {str(k): v for k, v in sorted(reference_negative.items())},
        },
        "merge_report": result.to_report(),
    }


def run_time_window_trial() -> dict[str, object]:
    section("Scenario 2: partially intersecting and expired Delta windows")
    checks = CheckRecorder()

    overlap_left = source_from_point(
        "partial-window-a",
        simple_point(start=1_000_000_000, end=2_000_000_000, sum_value=2.0),
    )
    overlap_right = source_from_point(
        "partial-window-b",
        simple_point(start=1_500_000_000, end=2_500_000_000, sum_value=3.0),
    )
    result = merge_histogram_sources(overlap_left, overlap_right)

    checks.check(not result.merged, "partially overlapping windows are rejected")
    checks.check(result.point is None and result.metric is None, "no partial merged point is returned")
    issue = next(
        item for item in result.issues
        if item.code == "PARTIALLY_OVERLAPPING_TIME_WINDOWS"
    )
    checks.check(
        issue.details["has_overlap_subdivision"] is False,
        "missing overlap subdivision evidence is reported",
    )
    print(f"action={result.delivery_action}")
    for item in result.issues:
        print(f"[{item.code}] {item.message}")
        print(f"  details={json.dumps(item.details, ensure_ascii=False, default=str)}")

    independent_payloads = [
        json.loads(overlap_left.point.to_json()),
        json.loads(overlap_right.point.to_json()),
    ]
    checks.check(len(independent_payloads) == 2, "both original points remain serializable")

    expired = source_from_point(
        "expired-previous-window",
        simple_point(start=0, end=1_000, sum_value=1.0),
    )
    current = source_from_point(
        "current-next-window",
        simple_point(start=1_000, end=2_000, sum_value=2.0),
    )
    expired_result = merge_histogram_sources(expired, current)
    expired_issue = next(
        item for item in expired_result.issues
        if item.code == "EXPIRED_OR_DISJOINT_TIME_WINDOWS"
    )
    checks.check(not expired_result.merged, "expired window is not merged into the next window")
    checks.check(
        expired_issue.details["older_source_id"] == "expired-previous-window",
        "expired source is identified",
    )

    return {
        "checks": checks.checks,
        "partial_overlap_report": result.to_report(),
        "expired_window_report": expired_result.to_report(),
        "independent_original_points": independent_payloads,
    }


def run_missing_evidence_trial() -> dict[str, object]:
    section("Scenario 3: missing extrema or range evidence")
    checks = CheckRecorder()

    recorded_narrow = collect_exponential(NARROW_POSITIVE_VALUES)
    bucket_only_broad = collect_exponential(
        BROAD_BIDIRECTIONAL_VALUES,
        record_min_max=False,
    )
    result = merge_histogram_sources(
        source_from_point("recorded-narrow", recorded_narrow),
        source_from_point("bucket-only-broad-no-min-max", bucket_only_broad),
        max_buckets=8,
    )

    checks.check(result.merged, "bucket evidence is sufficient to merge buckets")
    checks.check(result.point.min is None and result.point.max is None, "combined extrema stay empty")
    checks.check(result.unavailable_fields == ("min", "max"), "unavailable fields are listed")
    checks.check(
        any(item.code == "EXTREMA_EVIDENCE_INCOMPLETE" for item in result.issues),
        "extrema evidence gap is explained",
    )
    checks.check(
        result.sources[1].extrema_evidence == "bucket_range_only",
        "source audit marks bucket-range-only evidence",
    )
    print(f"merged positive={decode_buckets(result.point.positive)}")
    print(f"unavailable_fields={list(result.unavailable_fields)}")

    recorded = source_from_point(
        "recorded-source",
        simple_point(sum_value=7.0, min_value=7.0, max_value=7.0),
    )
    empty_range = source_from_point(
        "empty-source-without-range",
        ExponentialHistogramDataPoint(
            attributes={"route": "local-trial"},
            start_time_unix_nano=100,
            time_unix_nano=200,
            count=0,
            sum=0.0,
            scale=0,
            zero_count=0,
            positive=Buckets(offset=0, bucket_counts=()),
            negative=Buckets(offset=0, bucket_counts=()),
            flags=0,
            min=None,
            max=None,
        ),
    )
    empty_result = merge_histogram_sources(recorded, empty_range)
    checks.check(empty_result.merged, "an empty source does not block the other source")
    checks.check(empty_result.point.min == 7.0 and empty_result.point.max == 7.0, "recorded extrema remain")
    checks.check(
        any(item.code == "SOURCE_HAS_NO_RANGE_EVIDENCE" for item in empty_result.issues),
        "empty source range evidence is explained",
    )

    return {
        "checks": checks.checks,
        "bucket_only_merge_report": result.to_report(),
        "empty_range_merge_report": empty_result.to_report(),
    }


def run_legacy_histogram_trial() -> dict[str, object]:
    section("Scenario 4: explicit Python Histogram keeps existing rules")
    checks = CheckRecorder()

    aggregation = _ExplicitBucketHistogramAggregation(
        {},
        AggregationTemporality.DELTA,
        100,
        _default_reservoir_factory(_ExplicitBucketHistogramAggregation),
        boundaries=(1.0, 10.0, 100.0),
    )
    context = Context()
    values = [-1.0, 1.0, 5.0, 50.0, 120.0]
    for index, value in enumerate(values, start=1):
        aggregation.aggregate(
            Measurement(value, index, Mock(), context),
            should_sample_exemplar=False,
        )
    point = aggregation.collect(AggregationTemporality.DELTA, 200)
    expected_counts = (2, 1, 1, 1)

    checks.check(point.explicit_bounds == (1.0, 10.0, 100.0), "explicit boundaries are retained")
    checks.check(point.bucket_counts == expected_counts, "bisect-left bucket rules remain unchanged")
    checks.check(
        point.count == 5 and point.sum == 175.0 and point.min == -1.0 and point.max == 120.0,
        "legacy count, sum, and extrema remain unchanged",
    )
    print(f"values={values}, explicit_bounds={point.explicit_bounds}, bucket_counts={point.bucket_counts}")

    return {
        "checks": checks.checks,
        "values": values,
        "explicit_bounds": list(point.explicit_bounds),
        "bucket_counts": list(point.bucket_counts),
        "count": point.count,
        "sum": point.sum,
        "min": point.min,
        "max": point.max,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "trial-artifacts" / TASK_ID / "exponential-histogram-merge-report.json",
        help="JSON report output path",
    )
    args = parser.parse_args()

    report: dict[str, object] = {
        "task_id": TASK_ID,
        "metric": METRIC_NAME,
        "unit": METRIC_UNIT,
        "scenarios": {
            "mergeable": run_mergeable_trial(),
            "incompatible_time_windows": run_time_window_trial(),
            "missing_extrema_or_range": run_missing_evidence_trial(),
            "legacy_explicit_histogram": run_legacy_histogram_trial(),
        },
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(f"\nAll trial checks passed. Report written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
