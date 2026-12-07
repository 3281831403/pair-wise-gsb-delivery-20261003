# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0


from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from fnmatch import fnmatchcase
from logging import getLogger

from opentelemetry.metrics import Instrument
from opentelemetry.sdk.metrics._internal.aggregation import (
    Aggregation,
    DefaultAggregation,
    ExplicitBucketHistogramAggregation,
    ExponentialBucketHistogramAggregation,
    _Aggregation,
    _ExplicitBucketHistogramAggregation,
    _ExponentialBucketHistogramAggregation,
)
from opentelemetry.sdk.metrics._internal.exemplar import (
    AlignedHistogramBucketExemplarReservoir,
    ExemplarReservoirBuilder,
    SimpleFixedSizeExemplarReservoir,
)
from opentelemetry.sdk.metrics._internal.instrument import _Instrument

_logger = getLogger(__name__)


class ViewConflictPolicy(str, Enum):
    """Controls how incompatible metric stream identities are handled.

    ``KEEP`` preserves the historical behavior: every distinct view is
    retained and a diagnostic is emitted. ``REJECT`` keeps the first
    registered stream and rejects later conflicting views. ``ERROR`` raises a
    :class:`ViewConflictError` as soon as a conflict is found.

    Exact duplicate view registrations are always collapsed, independently of
    this policy.
    """

    KEEP = "keep"
    REJECT = "reject"
    ERROR = "error"


class ViewConflictError(ValueError):
    """Raised when two views produce incompatible metric stream identities."""


@dataclass(frozen=True)
class ViewSource:
    """A configured view and its position in the provider's view sequence."""

    index: int
    view: "View"


@dataclass(frozen=True)
class ViewSelection:
    """The result of applying views to one instrument.

    ``source_indexes`` contains every configured view position that resolved
    to this stream. More than one index means the same requirement was
    registered more than once and the duplicate was collapsed.
    """

    source_indexes: tuple[int, ...]
    views: tuple["View", ...]
    instrument_name: str
    instrument_unit: str | None
    instrument_type: str
    scope_name: str
    metric_name: str
    description: str | None
    attribute_keys: frozenset[str] | None
    status: str
    reason: str | None = None


@dataclass(frozen=True)
class ViewConflict:
    """An incompatible metric stream identity and its two source views."""

    metric_name: str
    left_source_indexes: tuple[int, ...]
    right_source_indexes: tuple[int, ...]
    left_views: tuple["View", ...]
    right_views: tuple["View", ...]
    left_instrument_name: str
    right_instrument_name: str
    reason: str


@dataclass(frozen=True)
class ViewSelectionReport:
    """A snapshot of selected, rejected, and conflicting view registrations."""

    selections: tuple[ViewSelection, ...] = ()
    conflicts: tuple[ViewConflict, ...] = ()

    def to_dict(self) -> dict:
        return {
            "selections": [
                {
                    "source_indexes": list(selection.source_indexes),
                    "views": [repr(view) for view in selection.views],
                    "instrument_name": selection.instrument_name,
                    "instrument_unit": selection.instrument_unit,
                    "instrument_type": selection.instrument_type,
                    "scope_name": selection.scope_name,
                    "metric_name": selection.metric_name,
                    "description": selection.description,
                    "attribute_keys": (
                        sorted(selection.attribute_keys)
                        if selection.attribute_keys is not None
                        else None
                    ),
                    "status": selection.status,
                    "reason": selection.reason,
                }
                for selection in self.selections
            ],
            "conflicts": [
                {
                    "metric_name": conflict.metric_name,
                    "left_source_indexes": list(conflict.left_source_indexes),
                    "right_source_indexes": list(conflict.right_source_indexes),
                    "left_views": [repr(view) for view in conflict.left_views],
                    "right_views": [repr(view) for view in conflict.right_views],
                    "left_instrument_name": conflict.left_instrument_name,
                    "right_instrument_name": conflict.right_instrument_name,
                    "reason": conflict.reason,
                }
                for conflict in self.conflicts
            ],
        }


def _hashable(value):
    try:
        hash(value)
    except TypeError:
        return repr(value)
    return value


def _aggregation_key(aggregation: Aggregation) -> tuple:
    if isinstance(aggregation, DefaultAggregation):
        return (DefaultAggregation,)
    if isinstance(aggregation, ExponentialBucketHistogramAggregation):
        return (
            type(aggregation),
            aggregation._max_size,
            aggregation._max_scale,
            aggregation._record_min_max,
        )
    if isinstance(aggregation, ExplicitBucketHistogramAggregation):
        boundaries = aggregation._boundaries
        return (
            type(aggregation),
            tuple(boundaries) if boundaries is not None else None,
            aggregation._record_min_max,
        )
    return (type(aggregation), repr(aggregation))


def _default_reservoir_factory(
    aggregation_type: type[_Aggregation],
) -> ExemplarReservoirBuilder:
    """Default reservoir factory per aggregation."""
    if issubclass(aggregation_type, _ExplicitBucketHistogramAggregation):
        return AlignedHistogramBucketExemplarReservoir
    if issubclass(aggregation_type, _ExponentialBucketHistogramAggregation):
        return SimpleFixedSizeExemplarReservoir
    return SimpleFixedSizeExemplarReservoir


class View:
    """
    A `View` configuration parameters can be used for the following
    purposes:

    1. Match instruments: When an instrument matches a view, measurements
       received by that instrument will be processed.
    2. Customize metric streams: A metric stream is identified by a match
       between a view and an instrument and a set of attributes. The metric
       stream can be customized by certain attributes of the corresponding view.

    The attributes documented next serve one of the previous two purposes.

    Args:
        instrument_type: This is an instrument matching attribute: the class the
            instrument must be to match the view.

        instrument_name: This is an instrument matching attribute: the name the
            instrument must have to match the view. Wild card characters are supported. Wild
            card characters should not be used with this attribute if the view has also a
            ``name`` defined.

        meter_name: This is an instrument matching attribute: the name the
            instrument meter must have to match the view.

        meter_version: This is an instrument matching attribute: the version
            the instrument meter must have to match the view.

        meter_schema_url: This is an instrument matching attribute: the schema
            URL the instrument meter must have to match the view.

        name: This is a metric stream customizing attribute: the name of the
            metric stream. If `None`, the name of the instrument will be used.
            A mapping may be supplied to resolve the final name from the
            actual instrument name; keys that are not present fall back to the
            instrument name. If `instrument_name` is omitted, the mapping keys
            also select the instruments. When `name` is a string,
            `instrument_name` must also be specified and cannot contain
            wildcard characters.

        description: This is a metric stream customizing attribute: the
            description of the metric stream. If `None`, the description of the instrument will
            be used.

        attribute_keys: This is a metric stream customizing attribute: this is
            a set of attribute keys. If not `None` then only the measurement attributes that
            are in ``attribute_keys`` will be used to identify the metric stream.

        aggregation: This is a metric stream customizing attribute: the
            aggregation instance to use when data is aggregated for the
            corresponding metrics stream. If `None` an instance of
            `DefaultAggregation` will be used.

        exemplar_reservoir_factory: This is a metric stream customizing attribute:
            the exemplar reservoir factory

        instrument_unit: This is an instrument matching attribute: the unit the
            instrument must have to match the view.

        aggregation_cardinality_limit: This is a metric stream customizing
            attribute: the maximum number of distinct attribute sets the
            stream aggregates per collection cycle. Measurements with further
            attribute sets are aggregated into one additional point identified
            by the attribute ``otel.metric.overflow=true``. If `None` the
            cardinality limit of the metric reader is used, which defaults to
            2000. Must be a positive integer.

        conflict_policy: Overrides the provider's conflict policy for this
            view. ``"keep"`` retains a conflicting stream and reports it,
            ``"reject"`` does not apply this view, and ``"error"`` raises a
            :class:`ViewConflictError`.

    This class is not intended to be subclassed by the user.
    """

    _default_aggregation = DefaultAggregation()

    def __init__(
        self,
        instrument_type: type[Instrument] | None = None,
        instrument_name: str | None = None,
        meter_name: str | None = None,
        meter_version: str | None = None,
        meter_schema_url: str | None = None,
        name: str | Mapping[str, str] | None = None,
        description: str | None = None,
        attribute_keys: set[str] | None = None,
        aggregation: Aggregation | None = None,
        exemplar_reservoir_factory: Callable[[type[_Aggregation]], ExemplarReservoirBuilder] | None = None,
        instrument_unit: str | None = None,
        aggregation_cardinality_limit: int | None = None,
        conflict_policy: ViewConflictPolicy | str | None = None,
    ):
        if aggregation_cardinality_limit is not None and (
            isinstance(aggregation_cardinality_limit, bool)
            or not isinstance(aggregation_cardinality_limit, int)
            or aggregation_cardinality_limit < 1
        ):
            raise ValueError(
                f"aggregation_cardinality_limit must be a positive integer, got {aggregation_cardinality_limit!r}"
            )

        if (
            instrument_type
            is instrument_name
            is instrument_unit
            is meter_name
            is meter_version
            is meter_schema_url
            is name
            is None
        ):
            # pylint: disable=broad-exception-raised
            raise Exception(f"Some instrument selection criteria must be provided for View {name}")

        if isinstance(name, Mapping) and not name:
            raise Exception("View name mapping must not be empty")

        if name is not None:
            if instrument_name is None and not isinstance(name, Mapping):
                # pylint: disable=broad-exception-raised
                raise Exception(
                    f"View {name} specifies a name but no instrument_name, which may select multiple instruments"
                )
            if (
                isinstance(name, str)
                and instrument_name is not None
                and any(c in instrument_name for c in "*?[")
            ):
                # pylint: disable=broad-exception-raised
                raise Exception(f"View {name} declared with wildcard characters in instrument_name")
            if not isinstance(name, str):
                try:
                    name = dict(name)
                # pylint: disable=broad-exception-caught
                except Exception:
                    # pylint: disable=broad-exception-raised
                    raise Exception("View name mapping must be a mapping of instrument names to metric names") from None
                if not all(isinstance(key, str) and isinstance(value, str) for key, value in name.items()):
                    # pylint: disable=broad-exception-raised
                    raise Exception("View name mapping keys and values must be strings")
                normalized_name = {}
                for key, value in name.items():
                    normalized_key = key.lower()
                    if normalized_key in normalized_name and normalized_name[normalized_key] != value:
                        # pylint: disable=broad-exception-raised
                        raise Exception(
                            "View name mapping contains conflicting entries for "
                            f"instrument {normalized_key!r}"
                        )
                    normalized_name[normalized_key] = value
                name = normalized_name

        if conflict_policy is None:
            self._conflict_policy = None
        else:
            try:
                self._conflict_policy = ViewConflictPolicy(
                    conflict_policy.lower()
                    if isinstance(conflict_policy, str)
                    else conflict_policy
                )
            except ValueError as error:
                raise ValueError(
                    f"Invalid view conflict policy {conflict_policy!r}; expected one of "
                    f"{', '.join(policy.value for policy in ViewConflictPolicy)}"
                ) from error

        # _name, _description, _aggregation, _exemplar_reservoir_factory,
        # _attribute_keys and _aggregation_cardinality_limit will be accessed
        # when instantiating a _ViewInstrumentMatch.
        self._name = name
        self._instrument_type = instrument_type
        self._instrument_name = instrument_name
        self._instrument_unit = instrument_unit
        self._meter_name = meter_name
        self._meter_version = meter_version
        self._meter_schema_url = meter_schema_url

        self._description = description
        self._attribute_keys = attribute_keys
        self._aggregation = aggregation or self._default_aggregation
        self._exemplar_reservoir_factory = exemplar_reservoir_factory or _default_reservoir_factory
        self._aggregation_cardinality_limit = aggregation_cardinality_limit

    def _name_for_instrument(self, instrument_name: str) -> str:
        if isinstance(self._name, Mapping):
            return self._name.get(instrument_name, instrument_name)
        return self._name or instrument_name

    def _config_key(self) -> tuple:
        if isinstance(self._name, Mapping):
            name_key = tuple(sorted(self._name.items()))
        else:
            name_key = self._name
        return (
            self._instrument_type,
            self._instrument_name.lower() if self._instrument_name is not None else None,
            self._instrument_unit,
            self._meter_name,
            self._meter_version,
            self._meter_schema_url,
            name_key,
            self._description,
            frozenset(self._attribute_keys) if self._attribute_keys is not None else None,
            _aggregation_key(self._aggregation),
            _hashable(self._exemplar_reservoir_factory),
            self._aggregation_cardinality_limit,
            self._conflict_policy,
        )

    def __repr__(self) -> str:
        return (
            "View("
            f"instrument_type={getattr(self._instrument_type, '__name__', self._instrument_type)!r}, "
            f"instrument_name={self._instrument_name!r}, "
            f"instrument_unit={self._instrument_unit!r}, "
            f"meter_name={self._meter_name!r}, "
            f"meter_version={self._meter_version!r}, "
            f"meter_schema_url={self._meter_schema_url!r}, "
            f"name={self._name!r}, "
            f"description={self._description!r}, "
            f"attribute_keys={self._attribute_keys!r}, "
            f"aggregation={type(self._aggregation).__name__}, "
            f"aggregation_cardinality_limit={self._aggregation_cardinality_limit!r}, "
            f"conflict_policy={self._conflict_policy!r}"
            ")"
        )

    # pylint: disable=too-many-return-statements
    # pylint: disable=too-many-branches
    def _match(self, instrument: _Instrument) -> bool:
        if self._instrument_type is not None:
            if not isinstance(instrument, self._instrument_type):
                return False

        if self._instrument_name is not None:
            # Instrument names are treated case-insensitively and are stored
            # lower-cased by the SDK, so the pattern is lower-cased to match.
            # fnmatchcase is used instead of fnmatch so it does not rely
            # on the host platform's filename case sensitivity (normcase).
            if not fnmatchcase(instrument.name, self._instrument_name.lower()):
                return False
        elif isinstance(self._name, Mapping) and instrument.name not in self._name:
            return False

        if self._instrument_unit is not None:
            # Unit comparison is performed in an exact case-sensitive manner.
            if instrument.unit != self._instrument_unit:
                return False

        if self._meter_name is not None:
            if instrument.instrumentation_scope.name != self._meter_name:
                return False

        if self._meter_version is not None:
            if instrument.instrumentation_scope.version != self._meter_version:
                return False

        if self._meter_schema_url is not None:
            if instrument.instrumentation_scope.schema_url != self._meter_schema_url:
                return False

        return True
