# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from opentelemetry.context import Context
from opentelemetry.sdk.metrics._internal.aggregation import (
    AggregationTemporality,
    _ExplicitBucketHistogramAggregation,
    _ExponentialBucketHistogramAggregation,
)
from opentelemetry.sdk.metrics._internal.exponential_histogram.merge import (
    HistogramSource,
    MergeStatus,
    merge_exponential_histogram_data_points,
    merge_histogram_sources,
    merge_metric_pair,
)
from opentelemetry.sdk.metrics._internal.measurement import Measurement
from opentelemetry.sdk.metrics._internal.point import (
    Buckets,
    ExponentialHistogram,
    ExponentialHistogramDataPoint,
    HistogramDataPoint,
    Metric,
)
from opentelemetry.sdk.metrics._internal.view import _default_reservoir_factory
from opentelemetry.sdk.metrics.export import (
    merge_exponential_histogram_data_points as exported_merge_data_points,
)


NARROW_POSITIVE_VALUES = [2.0, 2.0625, 2.125]
BROAD_BIDIRECTIONAL_VALUES = [0.0, 0.015625, 1024.0, -2.0, -16.0]


def collect_exponential(
    values,
    *,
    max_scale: int = 8,
    max_size: int = 8,
    record_min_max: bool = True,
):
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


def decode_buckets(buckets: Buckets) -> dict[int, int]:
    return {
        buckets.offset + position: count
        for position, count in enumerate(buckets.bucket_counts)
        if count
    }


def make_point(
    *,
    scale: int = 0,
    positive: Buckets | None = None,
    negative: Buckets | None = None,
    count: int | None = None,
    zero_count: int = 0,
    sum_value: float = 0.0,
    min_value: float | None = 0.0,
    max_value: float | None = 0.0,
    start_time: int = 100,
    end_time: int = 200,
    attributes=None,
    flags: int = 0,
) -> ExponentialHistogramDataPoint:
    positive = positive or Buckets(offset=0, bucket_counts=())
    negative = negative or Buckets(offset=0, bucket_counts=())
    bucket_total = sum(positive.bucket_counts) + sum(negative.bucket_counts)
    if count is None:
        count = bucket_total + zero_count

    return ExponentialHistogramDataPoint(
        attributes=attributes or {},
        start_time_unix_nano=start_time,
        time_unix_nano=end_time,
        count=count,
        sum=sum_value,
        scale=scale,
        zero_count=zero_count,
        positive=positive,
        negative=negative,
        flags=flags,
        min=min_value,
        max=max_value,
    )


def make_source(
    point: ExponentialHistogramDataPoint | None = None,
    *,
    source_id: str = "source",
    name: str = "test.histogram",
    unit: str | None = "s",
    temporality: AggregationTemporality | int | None = AggregationTemporality.DELTA,
) -> HistogramSource:
    return HistogramSource(
        source_id=source_id,
        point=point or make_point(),
        metric_name=name,
        unit=unit,
        aggregation_temporality=temporality,
    )


def test_narrow_and_broad_points_match_common_scale_recomputation():
    narrow = collect_exponential(NARROW_POSITIVE_VALUES)
    broad = collect_exponential(BROAD_BIDIRECTIONAL_VALUES)
    common_scale = min(narrow.scale, broad.scale)
    reference = collect_exponential(
        NARROW_POSITIVE_VALUES + BROAD_BIDIRECTIONAL_VALUES,
        max_scale=common_scale,
    )

    assert narrow.scale == 6
    assert broad.scale == -2
    assert decode_buckets(narrow.positive) == {63: 1, 66: 1, 69: 1}
    assert decode_buckets(broad.positive) == {-2: 1, 2: 1}
    assert decode_buckets(broad.negative) == {0: 2}

    result = merge_histogram_sources(
        make_source(narrow, source_id="narrow-positive-route"),
        make_source(broad, source_id="broad-bidirectional-route"),
        max_buckets=8,
    )

    assert result.status is MergeStatus.MERGED
    assert result.merged is True
    assert result.common_scale == -2
    assert result.point is not None
    assert result.metric is not None

    merged = result.point
    assert merged.scale == -2
    assert merged.count == 8
    assert merged.zero_count == 1
    assert merged.sum == pytest.approx(1012.203125)
    assert merged.min == -16.0
    assert merged.max == 1024.0
    assert decode_buckets(merged.positive) == {-2: 1, 0: 3, 2: 1}
    assert decode_buckets(merged.negative) == {0: 2}

    assert decode_buckets(merged.positive) == decode_buckets(reference.positive)
    assert decode_buckets(merged.negative) == decode_buckets(reference.negative)
    assert merged.count == reference.count
    assert merged.zero_count == reference.zero_count
    assert merged.sum == reference.sum
    assert merged.min == reference.min
    assert merged.max == reference.max

    narrow_audit, broad_audit = result.sources
    assert narrow_audit.source_id == "narrow-positive-route"
    assert narrow_audit.source_scale == 6
    assert narrow_audit.output_scale == -2
    assert narrow_audit.scale_shift == 8
    assert dict(narrow_audit.aligned_positive) == {0: 3}

    assert broad_audit.source_id == "broad-bidirectional-route"
    assert broad_audit.source_scale == -2
    assert broad_audit.output_scale == -2
    assert broad_audit.scale_shift == 0
    assert dict(broad_audit.aligned_positive) == {-2: 1, 2: 1}
    assert dict(broad_audit.aligned_negative) == {0: 2}

    report = result.to_report()
    json.dumps(report, ensure_ascii=False)
    assert report["delivery_action"] == "send_merged_exponential_histogram"
    assert report["sources"][0]["precision"]["input_scale"] == 6
    assert report["sources"][1]["precision"]["input_scale"] == -2
    assert result.source_scales == (6, -2)


def test_same_numeric_index_is_interpreted_with_each_source_scale():
    fine_source = make_source(
        make_point(
            scale=6,
            positive=Buckets(offset=1, bucket_counts=(1,)),
            count=1,
            sum_value=2.0,
            min_value=2.0,
            max_value=2.0,
        ),
        source_id="scale-six",
    )
    coarse_source = make_source(
        make_point(
            scale=-2,
            positive=Buckets(offset=1, bucket_counts=(1,)),
            count=1,
            sum_value=32.0,
            min_value=32.0,
            max_value=32.0,
        ),
        source_id="scale-minus-two",
    )

    result = merge_histogram_sources(fine_source, coarse_source)

    assert result.merged
    assert result.common_scale == -2
    assert decode_buckets(result.point.positive) == {0: 1, 1: 1}

    naive_sum = {
        1: fine_source.point.positive.bucket_counts[0]
        + coarse_source.point.positive.bucket_counts[0]
    }
    assert naive_sum == {1: 2}
    assert decode_buckets(result.point.positive) != naive_sum


def test_negative_narrow_buckets_are_remapped_with_their_scale():
    negative_narrow_values = [-2.0, -2.0625, -2.125]
    negative_narrow = collect_exponential(negative_narrow_values)
    broad = collect_exponential(BROAD_BIDIRECTIONAL_VALUES)
    reference = collect_exponential(
        negative_narrow_values + BROAD_BIDIRECTIONAL_VALUES,
        max_scale=min(negative_narrow.scale, broad.scale),
    )

    assert negative_narrow.scale == 6
    assert decode_buckets(negative_narrow.negative) == {63: 1, 66: 1, 69: 1}

    result = merge_histogram_sources(
        make_source(negative_narrow, source_id="negative-narrow"),
        make_source(broad, source_id="broad-bidirectional"),
        max_buckets=8,
    )

    assert result.merged
    assert result.common_scale == -2
    assert decode_buckets(result.point.negative) == {0: 5}
    assert decode_buckets(result.point.negative) == decode_buckets(reference.negative)
    assert dict(result.sources[0].aligned_negative) == {0: 3}
    assert result.point.count == 8
    assert result.point.zero_count == 1
    assert result.point.min == -16.0
    assert result.point.max == 1024.0


def test_partially_overlapping_delta_windows_are_rejected_and_inputs_remain_valid():
    left_point = make_point(
        start_time=1_000_000_000,
        end_time=2_000_000_000,
        positive=Buckets(offset=0, bucket_counts=(1,)),
        sum_value=2.0,
        min_value=2.0,
        max_value=2.0,
    )
    right_point = make_point(
        start_time=1_500_000_000,
        end_time=2_500_000_000,
        positive=Buckets(offset=0, bucket_counts=(1,)),
        sum_value=3.0,
        min_value=3.0,
        max_value=3.0,
    )
    left = make_source(left_point, source_id="overlap-left")
    right = make_source(right_point, source_id="overlap-right")

    result = merge_histogram_sources(left, right)

    assert result.status is MergeStatus.REJECTED
    assert result.merged is False
    assert result.point is None
    assert result.metric is None
    assert result.delivery_action == "send_both_inputs_independently"
    assert {issue.code for issue in result.issues} == {
        "PARTIALLY_OVERLAPPING_TIME_WINDOWS"
    }
    issue = result.issues[0]
    assert issue.details["has_overlap_subdivision"] is False
    assert issue.details["overlap_duration_unix_nano"] == 500_000_000

    json.loads(left.point.to_json())
    json.loads(right.point.to_json())
    assert left.point.time_unix_nano == 2_000_000_000
    assert right.point.start_time_unix_nano == 1_500_000_000
    json.dumps(result.to_report(), ensure_ascii=False)


def test_expired_window_is_not_merged_into_next_window():
    expired = make_source(
        make_point(
            start_time=0,
            end_time=1_000,
            positive=Buckets(offset=0, bucket_counts=(1,)),
            sum_value=1.0,
            min_value=1.0,
            max_value=1.0,
        ),
        source_id="expired",
    )
    current = make_source(
        make_point(
            start_time=1_000,
            end_time=2_000,
            positive=Buckets(offset=0, bucket_counts=(1,)),
            sum_value=2.0,
            min_value=2.0,
            max_value=2.0,
        ),
        source_id="current",
    )

    result = merge_histogram_sources(expired, current)

    assert result.status is MergeStatus.REJECTED
    issue = next(
        issue
        for issue in result.issues
        if issue.code == "EXPIRED_OR_DISJOINT_TIME_WINDOWS"
    )
    assert issue.details["older_source"] == "left"
    assert issue.details["older_source_id"] == "expired"
    assert result.point is None


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        (
            lambda source: replace(source, metric_name="other.metric"),
            "METRIC_NAME_MISMATCH",
        ),
        (lambda source: replace(source, unit="ms"), "UNIT_MISMATCH"),
        (
            lambda source: replace(
                source,
                point=replace(source.point, attributes={"route": "b"}),
            ),
            "ATTRIBUTES_MISMATCH",
        ),
        (
            lambda source: replace(
                source,
                aggregation_temporality=AggregationTemporality.CUMULATIVE,
            ),
            "TEMPORALITY_MISMATCH",
        ),
    ],
)
def test_identity_unit_attributes_and_temporality_mismatches_reject(
    mutation, expected_code
):
    left = make_source(source_id="left")
    right = mutation(make_source(source_id="right"))

    result = merge_histogram_sources(left, right)

    assert result.status is MergeStatus.REJECTED
    assert any(issue.code == expected_code for issue in result.issues)


def test_missing_recorded_extrema_makes_merged_extrema_unavailable():
    recorded = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(2,)),
            count=2,
            sum_value=3.0,
            min_value=1.0,
            max_value=2.0,
        ),
        source_id="recorded-extrema",
    )
    bucket_only = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(1,)),
            count=1,
            sum_value=1.5,
            min_value=None,
            max_value=None,
        ),
        source_id="bucket-only-range",
    )

    result = merge_histogram_sources(recorded, bucket_only)

    assert result.merged
    assert result.point is not None
    assert result.point.min is None
    assert result.point.max is None
    assert result.unavailable_fields == ("min", "max")
    assert any(issue.code == "EXTREMA_EVIDENCE_INCOMPLETE" for issue in result.issues)
    assert result.sources[1].extrema_evidence == "bucket_range_only"
    json.dumps(result.to_report(), ensure_ascii=False)


def test_partially_recorded_extrema_preserve_only_provable_field():
    recorded = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(2,)),
            count=2,
            sum_value=3.0,
            min_value=1.0,
            max_value=2.0,
        ),
        source_id="recorded",
    )
    min_only = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(1,)),
            count=1,
            sum_value=5.0,
            min_value=5.0,
            max_value=None,
        ),
        source_id="min-only",
    )

    result = merge_histogram_sources(recorded, min_only)

    assert result.merged
    assert result.point.min == 1.0
    assert result.point.max is None
    assert result.unavailable_fields == ("max",)
    assert result.sources[1].extrema_evidence == "partial_recorded"


def test_empty_source_without_range_does_not_erase_other_extrema():
    recorded = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(1,)),
            count=1,
            sum_value=7.0,
            min_value=7.0,
            max_value=7.0,
        ),
        source_id="recorded",
    )
    empty = make_source(
        make_point(
            count=0,
            zero_count=0,
            sum_value=0.0,
            min_value=None,
            max_value=None,
        ),
        source_id="empty",
    )

    result = merge_histogram_sources(recorded, empty)

    assert result.merged
    assert result.point is not None
    assert result.point.count == 1
    assert result.point.min == 7.0
    assert result.point.max == 7.0
    assert result.unavailable_fields == ()
    assert any(issue.code == "SOURCE_HAS_NO_RANGE_EVIDENCE" for issue in result.issues)
    assert result.sources[1].extrema_evidence == "empty"


def test_zero_only_source_has_exact_zero_extrema():
    recorded = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(1,)),
            count=1,
            sum_value=7.0,
            min_value=7.0,
            max_value=7.0,
        ),
        source_id="recorded",
    )
    zeros = make_source(
        make_point(
            count=3,
            zero_count=3,
            sum_value=0.0,
            min_value=None,
            max_value=None,
        ),
        source_id="zeros",
    )

    result = merge_histogram_sources(recorded, zeros)

    assert result.merged
    assert result.point.count == 4
    assert result.point.zero_count == 3
    assert result.point.min == 0.0
    assert result.point.max == 7.0
    assert result.unavailable_fields == ()
    assert result.sources[1].extrema_evidence == "zero_only"


def test_max_bucket_limit_coarsens_common_scale():
    wide = make_source(
        make_point(
            scale=0,
            positive=Buckets(offset=0, bucket_counts=(1,) * 21),
            count=21,
            sum_value=210.0,
            min_value=1.0,
            max_value=21.0,
        ),
        source_id="wide",
    )
    empty = make_source(
        make_point(
            scale=0,
            count=0,
            sum_value=0.0,
            min_value=None,
            max_value=None,
        ),
        source_id="empty",
    )

    result = merge_histogram_sources(wide, empty, max_buckets=4)

    assert result.merged
    assert result.common_scale == -3
    assert result.point is not None
    assert result.point.scale == -3
    assert decode_buckets(result.point.positive) == {0: 8, 1: 8, 2: 5}
    assert len(result.point.positive.bucket_counts) <= 4
    assert result.sources[0].scale_shift == 3


def test_merge_metric_pair_preserves_metric_identity_and_report():
    point_a = make_point(
        positive=Buckets(offset=0, bucket_counts=(1,)),
        sum_value=2.0,
        min_value=2.0,
        max_value=2.0,
    )
    point_b = make_point(
        positive=Buckets(offset=0, bucket_counts=(1,)),
        sum_value=4.0,
        min_value=4.0,
        max_value=4.0,
    )
    metric_a = Metric(
        name="route.duration",
        description="Route A",
        unit="s",
        data=ExponentialHistogram(
            data_points=[point_a],
            aggregation_temporality=AggregationTemporality.DELTA,
        ),
    )
    metric_b = Metric(
        name="route.duration",
        description="Route B",
        unit="s",
        data=ExponentialHistogram(
            data_points=[point_b],
            aggregation_temporality=AggregationTemporality.DELTA,
        ),
    )

    result = merge_metric_pair(metric_a, metric_b, left_source_id="a", right_source_id="b")

    assert result.merged
    assert result.metric is not None
    assert result.metric.name == "route.duration"
    assert result.metric.unit == "s"
    assert result.metric.data.aggregation_temporality is AggregationTemporality.DELTA
    assert result.point is not None
    assert result.point.count == 2
    assert result.point.sum == 6.0
    report = result.to_report()
    assert report["merged_metric"]["name"] == "route.duration"
    assert report["sources"][0]["source_id"] == "a"
    assert report["sources"][1]["source_id"] == "b"


def test_data_point_convenience_entry_and_public_export_alias():
    point_a = make_point(
        positive=Buckets(offset=0, bucket_counts=(1,)),
        sum_value=2.0,
        min_value=2.0,
        max_value=2.0,
    )
    point_b = make_point(
        positive=Buckets(offset=0, bucket_counts=(1,)),
        sum_value=4.0,
        min_value=4.0,
        max_value=4.0,
    )

    result = merge_exponential_histogram_data_points(
        point_a,
        point_b,
        metric_name="route.duration",
        unit="s",
        aggregation_temporality=AggregationTemporality.DELTA,
    )

    assert result.merged
    assert exported_merge_data_points is merge_exponential_histogram_data_points


def test_inconsistent_count_evidence_is_rejected():
    left = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(1,)),
            count=2,
            sum_value=1.0,
            min_value=1.0,
            max_value=1.0,
        )
    )
    right = make_source(
        make_point(
            positive=Buckets(offset=0, bucket_counts=(1,)),
            count=1,
            sum_value=1.0,
            min_value=1.0,
            max_value=1.0,
        )
    )

    result = merge_histogram_sources(left, right)

    assert result.status is MergeStatus.REJECTED
    assert any(issue.code == "COUNT_EVIDENCE_MISMATCH" for issue in result.issues)


@pytest.mark.parametrize("max_buckets", [True, 1.5])
def test_max_buckets_requires_integer(max_buckets):
    with pytest.raises(TypeError):
        merge_histogram_sources(make_source(), make_source(), max_buckets=max_buckets)


def test_max_buckets_requires_at_least_two():
    with pytest.raises(ValueError):
        merge_histogram_sources(make_source(), make_source(), max_buckets=1)


def test_explicit_python_histogram_keeps_its_own_bucket_rules():
    aggregation = _ExplicitBucketHistogramAggregation(
        {},
        AggregationTemporality.DELTA,
        100,
        _default_reservoir_factory(_ExplicitBucketHistogramAggregation),
        boundaries=(1.0, 10.0),
    )
    context = Context()
    for index, value in enumerate((-1.0, 1.0, 2.0, 11.0), start=1):
        aggregation.aggregate(
            Measurement(value, index, Mock(), context),
            should_sample_exemplar=False,
        )

    point = aggregation.collect(AggregationTemporality.DELTA, 200)

    assert isinstance(point, HistogramDataPoint)
    assert point.explicit_bounds == (1.0, 10.0)
    assert point.bucket_counts == (2, 1, 1)
    assert point.count == 4
    assert point.sum == 13.0
    assert point.min == -1.0
    assert point.max == 11.0
