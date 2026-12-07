# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Tests for per-callback confirmed collection.

These tests exercise the transactional callback confirmation path introduced
for the case where an observable callback yields observations one by one and
only fails after (or while) producing them. A failed callback's staged values
must be rolled back and its real error must remain readable, while confirmed
callbacks keep their aggregated values and other callbacks are unaffected.
"""

from __future__ import annotations

import unittest

from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics import (
    CallbackCollectResult,
    MeterProvider,
    collect_callback_confirmation,
)
from opentelemetry.sdk.metrics.export import InMemoryMetricReader


def _points_by_series(metrics_data):
    """Return ``{(metric_name, frozenset(attributes.items())): value}``."""
    points = {}
    for resource_metrics in metrics_data.resource_metrics:
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                for data_point in metric.data.data_points:
                    key = (metric.name, frozenset(dict(data_point.attributes or {}).items()))
                    points[key] = data_point.value
    return points


class TestCallbackConfirmation(unittest.TestCase):
    def setUp(self):
        self.reader = InMemoryMetricReader()
        self.provider = MeterProvider(
            metric_readers=[self.reader],
            shutdown_on_exit=False,
        )
        self.meter = self.provider.get_meter("test.callback_confirmation")
        self.consumer = self.provider._measurement_consumer  # pylint: disable=protected-access

    def tearDown(self):
        self.provider.shutdown()

    def _collect(self):
        return self.consumer.collect_confirmed(self.reader)

    def test_failed_callback_marker_rolled_back_good_same_series_confirmed(self):
        failure = RuntimeError("callback discovered failure after yielding")

        def failing_callback(_options):
            # An error marker is submitted first, then the callback discovers
            # the failure and stops with the real exception.
            yield Observation(
                1000,
                attributes={"series": "failed", "marker": "error"},
            )
            raise failure

        def steady_callback(_options):
            # Many observations for the SAME series: staging must aggregate
            # them into one series rather than buffer a full list.
            for value in (1, 2, 3, 4, 5):
                yield Observation(value, attributes={"series": "steady"})

        self.meter.create_observable_counter(
            "confirmed_counter",
            callbacks=[failing_callback, steady_callback],
        )

        report = self._collect()

        self.assertIsInstance(report, CallbackCollectResult)
        self.assertEqual(len(report.outcomes), 2)

        failed_outcome = report.outcome_for(callback_index=0)
        steady_outcome = report.outcome_for(callback_index=1)

        self.assertIsNotNone(failed_outcome)
        self.assertIsNotNone(steady_outcome)
        self.assertFalse(failed_outcome.confirmed)
        self.assertTrue(failed_outcome.failed)
        # The exact stopping reason is readable on the outcome.
        self.assertIs(failed_outcome.error, failure)
        self.assertIn("discovered failure", str(failed_outcome.error))
        self.assertEqual(failed_outcome.measurement_count, 1)
        self.assertEqual(failed_outcome.series_count, 1)

        self.assertTrue(steady_outcome.confirmed)
        self.assertEqual(steady_outcome.error, None)
        self.assertEqual(steady_outcome.measurement_count, 5)
        # Five repeated submissions all belong to one distinct series.
        self.assertEqual(steady_outcome.series_count, 1)

        self.assertFalse(report.all_confirmed)
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(report.errors, (failure,))
        self.assertEqual(len(report.confirmed), 1)

        points = _points_by_series(report.metrics_data)
        # Only the confirmed second callback's rule-aggregated values are
        # adopted: the five same-series observations sum to 15.
        self.assertEqual(
            points.get(("confirmed_counter", frozenset({("series", "steady")}))),
            15,
        )
        # The failed callback's error marker never reached the storage.
        self.assertNotIn(
            ("confirmed_counter", frozenset({("series", "failed"), ("marker", "error")})),
            points,
        )
        self.assertFalse(any(value == 1000 for value in points.values()))

    def test_second_collection_does_not_resurrect_voided_values(self):
        def failing_callback(_options):
            yield Observation(999, attributes={"series": "failed-marker"})
            raise RuntimeError("persistent callback failure")

        def steady_callback(_options):
            for value in (2, 4, 6):
                yield Observation(value, attributes={"series": "steady"})

        self.meter.create_observable_counter(
            "repeat_counter",
            callbacks=[failing_callback, steady_callback],
        )

        first = self._collect()
        second = self._collect()

        for report in (first, second):
            failed = report.outcome_for(callback_index=0)
            steady = report.outcome_for(callback_index=1)
            self.assertFalse(failed.confirmed)
            self.assertIsInstance(failed.error, RuntimeError)
            self.assertEqual(str(failed.error), "persistent callback failure")
            self.assertTrue(steady.confirmed)
            self.assertEqual(steady.series_count, 1)

            points = _points_by_series(report.metrics_data)
            self.assertEqual(
                points.get(("repeat_counter", frozenset({("series", "steady")}))),
                12,
            )
            self.assertNotIn(
                ("repeat_counter", frozenset({("series", "failed-marker")})),
                points,
            )
            self.assertFalse(any(value == 999 for value in points.values()))

        # The two rounds report the same confirmed value; the voided first-round
        # marker is not carried forward or re-emitted.
        self.assertEqual(
            _points_by_series(first.metrics_data),
            _points_by_series(second.metrics_data),
        )

    def test_staging_footprint_follows_distinct_series_not_submissions(self):
        def repeated_same_series(_options):
            for _ in range(300):
                yield Observation(1, attributes={"series": "only-one"})

        def many_series(_options):
            for series_index in range(4):
                for _ in range(100):
                    yield Observation(1, attributes={"series": f"series-{series_index}"})

        self.meter.create_observable_gauge(
            "footprint_gauge",
            callbacks=[repeated_same_series, many_series],
        )

        report = self._collect()
        repeated = report.outcome_for(callback_index=0)
        many = report.outcome_for(callback_index=1)

        self.assertTrue(repeated.confirmed)
        self.assertEqual(repeated.measurement_count, 300)
        # Hundreds of repeated submissions for one series stage one aggregation.
        self.assertEqual(repeated.series_count, 1)

        self.assertTrue(many.confirmed)
        self.assertEqual(many.measurement_count, 400)
        self.assertEqual(many.series_count, 4)

        points = _points_by_series(report.metrics_data)
        self.assertEqual(
            points.get(("footprint_gauge", frozenset({("series", "only-one")}))),
            1,
        )
        for series_index in range(4):
            # Gauge keeps the last observed value; every series was observed.
            self.assertIn(
                ("footprint_gauge", frozenset({("series", f"series-{series_index}")})),
                points,
            )

    def test_unsupported_count_error_matches_real_stop_and_keeps_others(self):
        unsupported = ValueError("unsupported observation count: 42")

        def committed_before(_options):
            return [Observation(7, attributes={"series": "before"})]

        def unsupported_callback(_options):
            yield Observation(8, attributes={"series": "unsupported"})
            raise unsupported

        def committed_after(_options):
            yield Observation(9, attributes={"series": "after"})

        self.meter.create_observable_up_down_counter(
            "isolation_counter",
            callbacks=[committed_before, unsupported_callback, committed_after],
        )

        report = self._collect()

        before = report.outcome_for(callback_index=0)
        bad = report.outcome_for(callback_index=1)
        after = report.outcome_for(callback_index=2)

        self.assertTrue(before.confirmed)
        self.assertFalse(bad.confirmed)
        # The reported reason is the callback's actual stopping exception.
        self.assertIs(bad.error, unsupported)
        self.assertIsInstance(bad.error, ValueError)
        self.assertIn("unsupported observation count: 42", str(bad.error))
        self.assertTrue(after.confirmed)

        points = _points_by_series(report.metrics_data)
        self.assertEqual(
            points.get(("isolation_counter", frozenset({("series", "before")}))),
            7,
        )
        self.assertEqual(
            points.get(("isolation_counter", frozenset({("series", "after")}))),
            9,
        )
        # The failing callback's partial value is not sampled.
        self.assertNotIn(
            ("isolation_counter", frozenset({("series", "unsupported")})),
            points,
        )

    def test_public_convenience_entry_point_uses_sole_reader(self):
        def gauge_callback(_options):
            return [Observation(42, attributes={"route": "public"})]

        self.meter.create_observable_gauge("public_gauge", callbacks=[gauge_callback])

        report = collect_callback_confirmation(self.provider)
        self.assertIsInstance(report, CallbackCollectResult)
        self.assertTrue(report.all_confirmed)
        points = _points_by_series(report.metrics_data)
        self.assertEqual(
            points.get(("public_gauge", frozenset({("route", "public")}))),
            42,
        )

        # An explicit reader works as well.
        report_with_reader = collect_callback_confirmation(self.provider, self.reader)
        self.assertTrue(report_with_reader.all_confirmed)

    def test_legacy_registration_and_ordinary_reader_remain_supported(self):
        def legacy_callback(_options):
            return [Observation(3, attributes={"kind": "legacy"})]

        self.meter.create_observable_gauge("legacy_gauge", callbacks=[legacy_callback])

        # The ordinary reader-driven collect path (the pre-existing API) keeps
        # working for old asynchronous registration and plain readers.
        metrics_data = self.reader.get_metrics_data()
        points = _points_by_series(metrics_data)
        self.assertEqual(
            points.get(("legacy_gauge", frozenset({("kind", "legacy")}))),
            3,
        )

        # The consumer's original collect entry point still returns data.
        legacy_data = self.consumer.collect(self.reader)
        legacy_points = _points_by_series(legacy_data)
        self.assertEqual(
            legacy_points.get(("legacy_gauge", frozenset({("kind", "legacy")}))),
            3,
        )


if __name__ == "__main__":
    unittest.main()
