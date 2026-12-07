# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

from unittest import TestCase

from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.metrics.view import (
    ExplicitBucketHistogramAggregation,
    View,
    ViewConflictError,
    ViewConflictPolicy,
)


def _metrics(reader):
    data = reader.get_metrics_data()
    return [
        metric
        for resource_metrics in data.resource_metrics
        for scope_metrics in resource_metrics.scope_metrics
        for metric in scope_metrics.metrics
    ]


class TestViewSelection(TestCase):
    def test_same_display_name_different_attribute_keys_keeps_both_streams(self):
        reader = InMemoryMetricReader()
        views = (
            View(
                instrument_name="request_count",
                name="shared",
                attribute_keys={"region"},
            ),
            View(
                instrument_name="request_count",
                name="shared",
                attribute_keys={"kind"},
            ),
        )
        provider = MeterProvider(
            metric_readers=[reader],
            views=views,
            shutdown_on_exit=False,
        )
        counter = provider.get_meter("example").create_counter("request_count")
        counter.add(1, {"region": "east", "kind": "http"})
        counter.add(1, {"region": "west", "kind": "grpc"})

        metrics = _metrics(reader)
        self.assertEqual([metric.name for metric in metrics], ["shared", "shared"])
        self.assertEqual(
            {frozenset(point.attributes) for metric in metrics for point in metric.data.data_points},
            {frozenset({"region"}), frozenset({"kind"})},
        )

        report = reader.get_view_selection_report()
        selected = [selection for selection in report.selections if selection.status == "selected"]
        self.assertEqual(len(selected), 2)
        self.assertEqual([selection.source_indexes for selection in selected], [(0,), (1,)])
        self.assertEqual(
            [selection.attribute_keys for selection in selected],
            [frozenset({"region"}), frozenset({"kind"})],
        )
        self.assertEqual([selection.metric_name for selection in selected], ["shared", "shared"])
        self.assertEqual(report.conflicts, ())

    def test_exact_duplicate_collapses_and_keeps_every_source_index(self):
        reader = InMemoryMetricReader()
        first = View(
            instrument_name="request_count",
            name="shared",
            attribute_keys={"region"},
        )
        second = View(
            instrument_name="request_count",
            name="shared",
            attribute_keys={"kind"},
        )
        duplicate = View(
            instrument_name="request_count",
            name="shared",
            attribute_keys={"region"},
        )
        provider = MeterProvider(
            metric_readers=[reader],
            views=(first, second, duplicate),
            shutdown_on_exit=False,
        )
        counter = provider.get_meter("example").create_counter("request_count")
        counter.add(1, {"region": "east", "kind": "http"})

        metrics = _metrics(reader)
        self.assertEqual([metric.name for metric in metrics], ["shared", "shared"])

        report = reader.get_view_selection_report()
        self.assertEqual(len(report.selections), 2)
        first_selection = next(
            selection for selection in report.selections if selection.source_indexes[0] == 0
        )
        self.assertEqual(first_selection.source_indexes, (0, 2))
        self.assertIn("registered at source indexes", first_selection.reason)
        self.assertEqual(
            report.to_dict()["selections"][0]["source_indexes"],
            [0, 2],
        )

    def test_conflict_report_identifies_both_sources_and_policy(self):
        reader = InMemoryMetricReader()
        views = (
            View(
                instrument_name="request_count",
                name="shared",
                description="left configuration",
            ),
            View(
                instrument_name="request_count",
                name="shared",
                description="right configuration",
            ),
        )
        provider = MeterProvider(
            metric_readers=[reader],
            views=views,
            shutdown_on_exit=False,
        )
        counter = provider.get_meter("example").create_counter("request_count")
        with self.assertLogs(level="WARNING"):
            counter.add(1, {})

        report = reader.get_view_selection_report()
        self.assertEqual(len(report.conflicts), 1)
        conflict = report.conflicts[0]
        self.assertEqual(conflict.left_source_indexes, (0,))
        self.assertEqual(conflict.right_source_indexes, (1,))
        self.assertIn("same exported name", conflict.reason)
        self.assertEqual(len(_metrics(reader)), 2)

    def test_reject_policy_records_actual_rejection_reason(self):
        reader = InMemoryMetricReader()
        provider = MeterProvider(
            metric_readers=[reader],
            views=(
                View(instrument_name="request_count", name="shared", description="left"),
                View(instrument_name="request_count", name="shared", description="right"),
            ),
            view_conflict_policy=ViewConflictPolicy.REJECT,
            shutdown_on_exit=False,
        )
        counter = provider.get_meter("example").create_counter("request_count")
        with self.assertLogs(level="WARNING"):
            counter.add(1, {})

        report = reader.get_view_selection_report()
        rejected = [selection for selection in report.selections if selection.status == "rejected"]
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0].source_indexes, (1,))
        self.assertIn("conflicting metric stream identity", rejected[0].reason)
        self.assertIn("source view (0,)", rejected[0].reason)
        self.assertEqual(len(_metrics(reader)), 1)

    def test_error_policy_fails_with_both_source_positions(self):
        reader = InMemoryMetricReader()
        provider = MeterProvider(
            metric_readers=[reader],
            views=(
                View(instrument_name="request_count", name="shared", description="left"),
                View(instrument_name="request_count", name="shared", description="right"),
            ),
            view_conflict_policy=ViewConflictPolicy.ERROR,
            shutdown_on_exit=False,
        )
        counter = provider.get_meter("example").create_counter("request_count")
        with self.assertRaisesRegex(ViewConflictError, r"source indexes \(0,\) and \(1,\)"):
            counter.add(1, {})

    def test_name_mapping_resolves_final_name_per_instrument(self):
        reader = InMemoryMetricReader()
        provider = MeterProvider(
            metric_readers=[reader],
            views=(
                View(
                    instrument_name="request_count",
                    name={"request_count": "shared"},
                ),
            ),
            shutdown_on_exit=False,
        )
        counter = provider.get_meter("example").create_counter("request_count")
        counter.add(1, {})

        metrics = _metrics(reader)
        self.assertEqual([metric.name for metric in metrics], ["shared"])
        selection = reader.get_view_selection_report().selections[0]
        self.assertEqual(selection.metric_name, "shared")
        self.assertEqual(selection.source_indexes, (0,))

    def test_strict_units_keep_near_names_distinct(self):
        reader = InMemoryMetricReader()
        provider = MeterProvider(
            metric_readers=[reader],
            views=(
                View(
                    meter_name="one",
                    instrument_name="request_count",
                    name="shared",
                ),
                View(
                    meter_name="two",
                    instrument_name="request_count",
                    name="shared",
                ),
            ),
            shutdown_on_exit=False,
        )
        first = provider.get_meter("one").create_counter("request_count", unit="requests")
        second = provider.get_meter("two").create_counter("request_count", unit="requests!")
        first.add(1, {})
        second.add(1, {})

        metrics = _metrics(reader)
        self.assertEqual([metric.name for metric in metrics], ["shared", "shared"])
        self.assertEqual({metric.unit for metric in metrics}, {"requests", "requests!"})
        report = reader.get_view_selection_report()
        self.assertEqual(report.conflicts, ())
        self.assertEqual(
            sorted(selection.instrument_unit for selection in report.selections),
            ["requests", "requests!"],
        )

    def test_incompatible_view_rejection_records_concrete_reason(self):
        reader = InMemoryMetricReader()
        provider = MeterProvider(
            metric_readers=[reader],
            views=(
                View(
                    instrument_name="observable_counter",
                    aggregation=ExplicitBucketHistogramAggregation(),
                ),
            ),
            shutdown_on_exit=False,
        )
        meter = provider.get_meter("example")
        meter.create_observable_counter(
            "observable_counter",
            callbacks=[lambda options: [Observation(1)]],
        )

        with self.assertLogs(level="WARNING"):
            reader.get_metrics_data()

        report = reader.get_view_selection_report()
        rejected = [selection for selection in report.selections if selection.status == "rejected"]
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0].source_indexes, (0,))
        self.assertIn("ExplicitBucketHistogramAggregation", rejected[0].reason)
        self.assertIn("asynchronous instrument", rejected[0].reason)
