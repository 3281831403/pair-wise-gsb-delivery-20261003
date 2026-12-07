# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Per-callback confirmation for asynchronous metric collection.

An observable callback is iterated one observation at a time and can still
discover a failure after it has already yielded observations. The regular
:meth:`SynchronousMeasurementConsumer.collect` path streams yielded
measurements straight into the reader storage, which can leave the partial
output of a failed callback in the sampled data.

This module implements the transactional alternative: each registered callback
is run against a private staging :class:`MetricReaderStorage`. Staging goes
through the same aggregation and cardinality machinery as the real storage, so
the retained state grows with the number of distinct attribute sets (series),
not with the number of observations the callback repeated for the same series.
A callback's staged state is merged into the reader storage only when the
callback finishes without raising; otherwise the staging is discarded and the
real stopping exception is reported on its :class:`CallbackOutcome`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from logging import getLogger
from typing import TYPE_CHECKING, Any

from opentelemetry.sdk.metrics._internal.metric_reader_storage import (
    MetricReaderStorage,
)

if TYPE_CHECKING:
    from opentelemetry.sdk.metrics._internal.instrument import _Asynchronous
    from opentelemetry.sdk.metrics._internal.point import MetricsData
    from opentelemetry.sdk.metrics._internal.sdk_configuration import (
        SdkConfiguration,
    )
    from opentelemetry.sdk.metrics.export import MetricReader
    from opentelemetry.sdk.metrics._internal.measurement_consumer import (
        SynchronousMeasurementConsumer,
    )

_logger = getLogger(__name__)


@dataclass(frozen=True)
class CallbackOutcome:
    """Result of confirming a single registered asynchronous callback.

    Attributes:
        instrument_name: Name of the instrument that owns the callback.
        callback_index: Position of the callback in the instrument's callback
            list (zero based).
        callback_name: Best-effort name of the callback callable.
        confirmed: ``True`` only when the callback iteration completed and its
            staged values were committed to the reader storage.
        measurement_count: Number of observations the callback yielded that
            were accepted (finite values). Repeated submissions for the same
            series are all counted here.
        series_count: Number of distinct series (attribute sets) that received
            staged aggregations. Staging memory is bounded by this number.
        error: The exact exception that stopped a failed callback, or ``None``
            when the callback was confirmed.
    """

    instrument_name: str
    callback_index: int
    callback_name: str
    confirmed: bool
    measurement_count: int = 0
    series_count: int = 0
    error: BaseException | None = None

    @property
    def succeeded(self) -> bool:
        """Whether the callback completed and its values were committed."""
        return self.confirmed

    @property
    def failed(self) -> bool:
        """Whether the callback failed and its staged values were discarded."""
        return not self.confirmed


@dataclass
class CallbackCollectResult:
    """Outcomes of every callback run during one confirmed collection."""

    outcomes: list[CallbackOutcome] = field(default_factory=list)
    metrics_data: MetricsData | None = None

    @property
    def confirmed(self) -> list[CallbackOutcome]:
        """Outcomes of callbacks whose staged values were committed."""
        return [outcome for outcome in self.outcomes if outcome.confirmed]

    @property
    def failed(self) -> list[CallbackOutcome]:
        """Outcomes of callbacks that failed and were rolled back."""
        return [outcome for outcome in self.outcomes if not outcome.confirmed]

    @property
    def errors(self) -> tuple[BaseException, ...]:
        """The real stopping exceptions of all failed callbacks, in order."""
        return tuple(outcome.error for outcome in self.failed if outcome.error is not None)

    @property
    def all_confirmed(self) -> bool:
        """``True`` when every callback completed successfully."""
        return all(outcome.confirmed for outcome in self.outcomes)

    def outcome_for(
        self,
        *,
        instrument_name: str | None = None,
        callback_index: int | None = None,
    ) -> CallbackOutcome | None:
        """Return the first outcome matching the given instrument/index."""
        for outcome in self.outcomes:
            if instrument_name is not None and outcome.instrument_name != instrument_name:
                continue
            if callback_index is not None and outcome.callback_index != callback_index:
                continue
            return outcome
        return None


def callback_display_name(callback: Callable[..., Any], callback_index: int) -> str:
    """Return a readable name for a registered callback callable."""
    name = getattr(callback, "__name__", None)
    if isinstance(name, str) and name:
        return name
    return f"{type(callback).__name__}[{callback_index}]"


def _new_staging_storage(
    sdk_config: SdkConfiguration,
    metric_reader: MetricReader,
) -> MetricReaderStorage:
    # The staging storage must mirror the target reader's aggregation,
    # temporality and cardinality configuration so that confirmed values are
    # aggregated exactly as the ordinary collection path would.
    return MetricReaderStorage(
        sdk_config,
        # pylint: disable=protected-access
        metric_reader._instrument_class_temporality,
        # pylint: disable=protected-access
        metric_reader._instrument_class_aggregation,
        # pylint: disable=protected-access
        metric_reader._instrument_class_cardinality_limit,
    )


def run_callback_confirmed(
    instrument: _Asynchronous,
    callback_index: int,
    callback: Callable[..., Any],
    callback_options: Any,
    sdk_config: SdkConfiguration,
    metric_reader: MetricReader,
    target_storage: MetricReaderStorage,
) -> CallbackOutcome:
    """Run one callback inside a staging transaction.

    The callback's observations are aggregated into a private staging storage.
    On clean completion the staging is merged into ``target_storage``; on any
    exception the staging is dropped and the exception is returned on the
    outcome. Other callbacks and already committed state are never touched.
    """
    staging = _new_staging_storage(sdk_config, metric_reader)
    should_sample_exemplar = sdk_config.exemplar_filter.should_sample
    measurement_count = 0
    callback_name = callback_display_name(callback, callback_index)

    try:
        observations = callback(callback_options)
        for api_measurement in observations:
            measurement = instrument._measurement_from_observation(api_measurement)  # pylint: disable=protected-access
            if measurement is None:
                continue
            should_sample = should_sample_exemplar(
                measurement.value,
                measurement.time_unix_nano,
                measurement.attributes,
                measurement.context,
            )
            staging.consume_measurement(measurement, should_sample)
            measurement_count += 1

        # The callback finished: its staged aggregations are now confirmed and
        # merged into the reader's storage. Merge is per series key, so the
        # commit cost stays proportional to distinct series.
        target_storage.merge_from(staging)
    except Exception as exc:  # pylint: disable=broad-except
        # The staging local is simply discarded; nothing from this callback
        # reached the target storage. Keep the original exception so callers
        # can compare against the callback's real stopping reason.
        _logger.exception(
            "Confirmed callback %s[%d] for instrument %s failed; "
            "its staged measurements were discarded.",
            callback_name,
            callback_index,
            instrument.name,
        )
        return CallbackOutcome(
            instrument_name=instrument.name,
            callback_index=callback_index,
            callback_name=callback_name,
            confirmed=False,
            measurement_count=measurement_count,
            series_count=staging.series_count(),
            error=exc,
        )

    return CallbackOutcome(
        instrument_name=instrument.name,
        callback_index=callback_index,
        callback_name=callback_name,
        confirmed=True,
        measurement_count=measurement_count,
        series_count=staging.series_count(),
        error=None,
    )


def collect_instrument_callbacks_confirmed(
    instrument: _Asynchronous,
    callback_options: Any,
    sdk_config: SdkConfiguration,
    metric_reader: MetricReader,
    target_storage: MetricReaderStorage,
) -> list[CallbackOutcome]:
    """Confirm every callback registered on one asynchronous instrument."""
    return [
        run_callback_confirmed(
            instrument,
            callback_index,
            callback,
            callback_options,
            sdk_config,
            metric_reader,
            target_storage,
        )
        for callback_index, callback in enumerate(instrument._callbacks)  # pylint: disable=protected-access
    ]


def collect_confirmed(
    meter_provider: Any,
    metric_reader: MetricReader | None = None,
    timeout_millis: float = 10_000,
) -> CallbackCollectResult:
    """Collect from a :class:`MeterProvider` with per-callback confirmation.

    This is the public, convenience entry point for the transactional
    collection described in :mod:`callback_confirmation`. When
    ``metric_reader`` is omitted the provider's sole registered reader is
    used. The returned :class:`CallbackCollectResult` carries both the
    collected :class:`MetricsData` and the per-callback outcomes (including
    the real error of any failed callback).
    """
    consumer: SynchronousMeasurementConsumer | None = getattr(
        meter_provider, "_measurement_consumer", None
    )
    if consumer is None or not hasattr(consumer, "collect_confirmed"):
        raise TypeError(
            "collect_confirmed requires an OpenTelemetry SDK MeterProvider "
            "with a SynchronousMeasurementConsumer."
        )

    if metric_reader is None:
        # pylint: disable=protected-access
        readers = list(consumer._reader_storages)
        if len(readers) != 1:
            raise ValueError(
                "A metric_reader must be provided when the MeterProvider has "
                f"{len(readers)} registered readers."
            )
        metric_reader = readers[0]

    return consumer.collect_confirmed(metric_reader, timeout_millis=timeout_millis)
