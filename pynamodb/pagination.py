import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple, TypeVar, Union

from pynamodb.constants import (
    CAMEL_COUNT, ITEMS, LAST_EVALUATED_KEY, SCANNED_COUNT,
    CONSUMED_CAPACITY, TOTAL, CAPACITY_UNITS,
    GLOBAL_SECONDARY_INDEXES, LOCAL_SECONDARY_INDEXES, INDEXES,
)
from pynamodb.exceptions import (
    CapacitySourceMissing,
    CapacitySourceUnavailable,
    MissingCapacitySource,
)

_T = TypeVar('_T')


# ---------------------------------------------------------------------------
# Capacity source dimensions
#
# A DynamoDB ``ConsumedCapacity`` receipt carries a shared aggregate
# (``CapacityUnits`` at the top level) together with optional itemized components
# (``Table.CapacityUnits`` and ``GlobalSecondaryIndexes`` /
# ``LocalSecondaryIndexes``). The aggregate already includes every component, so
# the numbers must never be added together. A budget is charged against exactly
# one declared source.
# ---------------------------------------------------------------------------

SOURCE_TOTAL = 'total'
SOURCE_TABLE = 'table'
SOURCE_INDEX = 'index'

#: When the declared source has no comparable item in the receipt, pace using the
#: available shared total and continue (an explicit ``wait`` conclusion).
MISSING_WAIT = 'wait'
#: When the declared source has no comparable item in the receipt, stop with a
#: :class:`~pynamodb.exceptions.CapacitySourceUnavailable` (an explicit ``stop``
#: conclusion).
MISSING_STOP = 'stop'
#: Fall back to the shared total and keep a total-based limit.
MISSING_FALLBACK_TOTAL = 'total'

_SOURCE_ALIASES = {
    'total': SOURCE_TOTAL,
    'totals': SOURCE_TOTAL,
    'shared': SOURCE_TOTAL,
    'aggregate': SOURCE_TOTAL,
    'all': SOURCE_TOTAL,
    'capacity': SOURCE_TOTAL,
    'TOTAL': SOURCE_TOTAL,
    'table': SOURCE_TABLE,
    'base': SOURCE_TABLE,
    'base_table': SOURCE_TABLE,
    'index': SOURCE_INDEX,
    'indexes': SOURCE_INDEX,
    'secondary_index': SOURCE_INDEX,
    'secondaryindex': SOURCE_INDEX,
    'gsi': SOURCE_INDEX,
    'lsi': SOURCE_INDEX,
    'idx': SOURCE_INDEX,
    'index_capacity': SOURCE_INDEX,
}

_POLICY_ALIASES = {
    MISSING_WAIT: MISSING_WAIT,
    'sleep': MISSING_WAIT,
    'backoff': MISSING_WAIT,
    'backpressure': MISSING_WAIT,
    'delay': MISSING_WAIT,
    'wait_and_continue': MISSING_WAIT,
    MISSING_STOP: MISSING_STOP,
    'halt': MISSING_STOP,
    'abort': MISSING_STOP,
    'raise': MISSING_STOP,
    'fail': MISSING_STOP,
    'error': MISSING_STOP,
    'strict': MISSING_STOP,
    'strict_stop': MISSING_STOP,
    MISSING_FALLBACK_TOTAL: MISSING_FALLBACK_TOTAL,
    'fallback': MISSING_FALLBACK_TOTAL,
    'fallback_total': MISSING_FALLBACK_TOTAL,
    'use_total': MISSING_FALLBACK_TOTAL,
    'keep_total': MISSING_FALLBACK_TOTAL,
    'lenient': MISSING_FALLBACK_TOTAL,
    'default': MISSING_FALLBACK_TOTAL,
    'proceed': MISSING_FALLBACK_TOTAL,
}

_CAPACITY_OPTION_ALIASES = {
    'capacity_source': 'source',
    'limit_source': 'source',
    'dimension': 'source',
    'budget_source': 'source',
    'charge_source': 'source',
    'source_dimension': 'source',
    'target_index': 'index_name',
    'index': 'index_name',
    'missing_policy': 'on_missing',
    'missing_source_policy': 'on_missing',
    'when_missing': 'on_missing',
    'missing': 'on_missing',
    'policy': 'on_missing',
    'clock': 'time_module',
    'capacity_budget': 'budget',
    'tracker': 'budget',
}


class CapacitySource(str, Enum):
    """The receipt component a rate budget is charged against."""

    TOTAL = SOURCE_TOTAL
    TABLE = SOURCE_TABLE
    INDEX = SOURCE_INDEX


class MissingSourcePolicy(str, Enum):
    """Declared behaviour when the requested source is absent from a receipt."""

    WAIT = MISSING_WAIT
    STOP = MISSING_STOP
    FALLBACK_TOTAL = MISSING_FALLBACK_TOTAL


class CapacityAction(str, Enum):
    """The conclusion produced while accounting for one accounted page."""

    PROCEED = 'proceed'
    WAIT = MISSING_WAIT
    STOP = MISSING_STOP
    FALLBACK_TOTAL = MISSING_FALLBACK_TOTAL


def _normalize_source(source: Any) -> str:
    if isinstance(source, CapacitySource):
        return source.value
    if source is None:
        return SOURCE_TOTAL
    key = str(source).strip().lower().replace('-', '_').replace(' ', '_')
    if key in _SOURCE_ALIASES:
        return _SOURCE_ALIASES[key]
    if key in (SOURCE_TOTAL, SOURCE_TABLE, SOURCE_INDEX):
        return key
    raise ValueError(
        "capacity source must be one of 'total', 'table' or 'index'; got {!r}".format(source)
    )


def _normalize_policy(policy: Any, strict: bool = False) -> str:
    if policy is None:
        return MISSING_STOP if strict else MISSING_FALLBACK_TOTAL
    if isinstance(policy, MissingSourcePolicy):
        return policy.value
    key = str(policy).strip().lower().replace('-', '_').replace(' ', '_')
    if key in _POLICY_ALIASES:
        return _POLICY_ALIASES[key]
    raise ValueError(
        "missing-source policy must be one of 'wait', 'stop' or 'total'; got {!r}".format(policy)
    )


def _capacity_units(block: Any) -> int:
    if isinstance(block, dict):
        value = block.get(CAPACITY_UNITS)
    else:
        value = block
    if value is None or isinstance(value, bool):
        return 0
    return int(value)


@dataclass
class ConsumedCapacityReport:
    """
    Parsed ``ConsumedCapacity`` receipt.

    :param total: The shared aggregate ``CapacityUnits`` (top level). It includes
        ``table`` and every index component; it is never summed with them.
    :param table: ``Table.CapacityUnits`` when the table component is present.
    :param indexes: Mapping of index name to consumed units for every global/local
        secondary index itemized in the receipt.
    :param has_total: Whether the top-level aggregate was actually present.
    :param raw: The original receipt mapping.
    """

    total: int = 0
    table: Optional[int] = None
    indexes: Dict[str, int] = field(default_factory=dict)
    has_total: bool = False
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def used_sources(self) -> Tuple[str, ...]:
        """The dimension blocks actually present in this receipt."""
        sources: List[str] = []
        if self.has_total:
            sources.append(SOURCE_TOTAL)
        if self.table is not None:
            sources.append(SOURCE_TABLE)
        if self.indexes:
            sources.append(SOURCE_INDEX)
        return tuple(sources)

    @property
    def index_names(self) -> Tuple[str, ...]:
        return tuple(self.indexes.keys())

    def units_for(self, source: Any = SOURCE_TOTAL, index_name: Optional[str] = None) -> Optional[int]:
        """
        Return the units for one source, or ``None`` when that source has no
        comparable item in the receipt.
        """
        source_key = _normalize_source(source)
        if source_key == SOURCE_TOTAL:
            return self.total if self.has_total else None
        if source_key == SOURCE_TABLE:
            return self.table
        if index_name is not None:
            return self.indexes.get(str(index_name))
        if len(self.indexes) == 1:
            return next(iter(self.indexes.values()))
        return None


def parse_consumed_capacity(consumed_capacity: Any) -> ConsumedCapacityReport:
    """
    Parse a DynamoDB ``ConsumedCapacity`` receipt into a :class:`ConsumedCapacityReport`.

    Both the shared total and the itemized table/index components are retained, but
    the overlap is preserved: callers select one source instead of adding numbers.
    """
    if isinstance(consumed_capacity, ConsumedCapacityReport):
        return consumed_capacity
    if not isinstance(consumed_capacity, dict):
        return ConsumedCapacityReport(raw={})

    raw_total = consumed_capacity.get(CAPACITY_UNITS)
    has_total = isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool)
    total = int(raw_total) if has_total else 0

    table: Optional[int] = None
    table_block = consumed_capacity.get('Table')
    if isinstance(table_block, dict) and CAPACITY_UNITS in table_block:
        table = _capacity_units(table_block)

    indexes: Dict[str, int] = {}
    for section_key in (GLOBAL_SECONDARY_INDEXES, LOCAL_SECONDARY_INDEXES):
        section = consumed_capacity.get(section_key)
        if isinstance(section, dict):
            for index_name, block in section.items():
                indexes[str(index_name)] = _capacity_units(block)

    return ConsumedCapacityReport(
        total=total,
        table=table,
        indexes=indexes,
        has_total=has_total,
        raw=consumed_capacity,
    )


# Descriptive aliases for the parsing entry point.
parse_capacity_breakdown = parse_consumed_capacity
parse_capacity_report = parse_consumed_capacity
capacity_breakdown_from_receipt = parse_consumed_capacity


def capacity_units_for_source(
    consumed_capacity: Any,
    source: Any = SOURCE_TOTAL,
    index_name: Optional[str] = None,
) -> Optional[int]:
    """Return the chargeable units for ``source`` or ``None`` if it is absent."""
    return parse_consumed_capacity(consumed_capacity).units_for(source, index_name)


def select_capacity_units(
    consumed_capacity: Any,
    source: Any = SOURCE_TOTAL,
    index_name: Optional[str] = None,
) -> Tuple[int, bool, ConsumedCapacityReport]:
    """
    Select the budget units for a source.

    Returns ``(units, missing, report)`` where ``missing`` is True when the requested
    source has no comparable item. The shared total is never added to components.
    """
    report = parse_consumed_capacity(consumed_capacity)
    units = report.units_for(source, index_name)
    if units is None:
        return 0, True, report
    return units, False, report


@dataclass
class CapacityDecision:
    """
    The explicit conclusion for one accounted page.

    ``action`` is one of :class:`CapacityAction`; ``units`` is the amount charged to
    the declared budget for the page; ``wait_seconds`` is the deterministic backoff
    applied for a ``wait`` conclusion.
    """

    action: str = CapacityAction.PROCEED.value
    units: int = 0
    source: str = SOURCE_TOTAL
    index_name: Optional[str] = None
    total_units: Optional[int] = None
    wait_seconds: float = 0.0
    reason: Optional[str] = None
    missing_source: bool = False
    report: Optional[ConsumedCapacityReport] = None

    @property
    def proceeded(self) -> bool:
        return self.action in (CapacityAction.PROCEED.value, CapacityAction.FALLBACK_TOTAL.value)

    @property
    def waiting(self) -> bool:
        return self.action == CapacityAction.WAIT.value

    @property
    def stopped(self) -> bool:
        return self.action == CapacityAction.STOP.value


@dataclass
class RateLimit:
    """
    Declarative rate-limit budget.

    The legacy numeric ``rate_limit`` (units per second) is equivalent to
    ``RateLimit(rate)`` and keeps total-based behaviour. For index-scoped budgeting
    pass ``source='index'`` (optionally with ``index_name``). When the receipt lacks
    a comparable component, ``on_missing`` declares the conclusion:

    * ``'wait'`` -- pace using the available total and continue;
    * ``'stop'`` -- raise :class:`CapacitySourceUnavailable`;
    * ``'total'`` (default) -- keep the shared-total limit.

    ``strict=True`` selects the ``'stop'`` policy when no explicit policy is given.
    ``time_module`` may be injected for deterministic tests.
    """

    rate: float
    source: Union[str, CapacitySource] = SOURCE_TOTAL
    index_name: Optional[str] = None
    on_missing: Optional[Union[str, MissingSourcePolicy]] = None
    strict: bool = False
    time_module: Optional[Any] = None

    def __post_init__(self) -> None:
        if self.rate is None or float(self.rate) <= 0:
            raise ValueError("rate_limit must be greater than zero")
        self.source = _normalize_source(self.source)
        self.missing_policy = _normalize_policy(self.on_missing, self.strict)

    @classmethod
    def coerce(cls, value: Any) -> Optional['RateLimit']:
        if value is None or isinstance(value, RateLimit):
            return value
        if isinstance(value, bool):
            raise ValueError("rate_limit must be a positive number or a RateLimit configuration")
        if isinstance(value, (int, float)):
            return cls(rate=float(value))
        if isinstance(value, dict):
            data = dict(value)
            rate = data.pop('rate', None)
            if rate is None:
                rate = data.pop('rate_limit', None)
            if rate is None or float(rate) <= 0:
                raise ValueError("rate_limit must be greater than zero")
            allowed = {'source', 'index_name', 'on_missing', 'strict', 'time_module'}
            data = {key: item for key, item in data.items() if key in allowed}
            return cls(rate=float(rate), **data)
        raise TypeError("unsupported rate_limit value: {!r}".format(value))


# Descriptive aliases for the declarative budget configuration.
SourceRateLimit = RateLimit
CapacityRateLimit = RateLimit
RateLimitSpec = RateLimit
CapacityBudgetConfig = RateLimit


class RateLimiter:
    """
    RateLimiter limits operations to a pre-set rate of units/seconds.

    The classic numeric usage is unchanged::

        rate_limiter = RateLimiter(rate_limit)
        rate_limiter.acquire()          # before an operation
        rate_limiter.consume(units)     # after the operation

    Source-aware usage charges only the selected receipt component (the index
    breakdown for an index query) while retaining the shared total as confirmed
    observability data::

        rate_limiter = RateLimiter(
            rate_limit=5, source='index', index_name='GameTitleIndex',
            on_missing='stop', time_module=mock_time,
        )
        decision = rate_limiter.record_page(consumed_capacity)

    The cumulative confirmed amounts are never reset by the pacing window and remain
    readable after :meth:`close` or an aborted read.
    """

    def __init__(
        self,
        rate_limit: Any = None,
        time_module: Optional[Any] = None,
        source: Any = None,
        index_name: Optional[str] = None,
        on_missing: Any = None,
        strict: bool = False,
        clock: Optional[Any] = None,
        rate: Optional[float] = None,
        **options: Any,
    ) -> None:
        config: Optional[RateLimit] = None
        if isinstance(rate_limit, RateLimit):
            config = rate_limit
        elif isinstance(rate_limit, dict):
            config = RateLimit.coerce(rate_limit)

        if config is not None:
            rate_value: Any = config.rate
        elif rate_limit is not None and not isinstance(rate_limit, RateLimiter):
            rate_value = rate_limit
        else:
            rate_value = rate
        if rate_value is None:
            raise ValueError("rate_limit must be greater than zero")
        if float(rate_value) <= 0:
            raise ValueError("rate_limit must be greater than zero")
        self._rate_limit = float(rate_value)

        def _option(*names: str) -> Any:
            for name in names:
                if name in options and options[name] is not None:
                    return options[name]
            return None

        source_value = (
            source
            or _option('capacity_source', 'limit_source', 'dimension', 'budget_source',
                       'charge_source', 'source_dimension')
            or (config.source if config is not None else None)
            or SOURCE_TOTAL
        )
        self._source = _normalize_source(source_value)

        index_value = (
            index_name
            or _option('target_index', 'index')
            or (config.index_name if config is not None else None)
        )
        self._index_name = str(index_value) if index_value is not None else None

        policy_value = (
            on_missing
            or _option('missing_policy', 'missing_source_policy', 'when_missing',
                       'missing', 'policy')
            or (config.on_missing if config is not None else None)
        )
        strict_value = bool(
            strict
            or (config.strict if config is not None else False)
            or options.get('strict', False)
        )
        self._strict = strict_value
        self._missing_policy = _normalize_policy(policy_value, strict_value)

        clock_value = time_module or clock or _option('clock') or (
            config.time_module if config is not None else None
        )
        self._time_module: Any = clock_value or time

        # Pacing window state (legacy semantics: _consumed is drained by acquire).
        self._consumed = 0
        self._time_of_last_acquire = 0.0

        # Confirmed, never-reset cumulative accounting.
        self._total_consumed = 0
        self._source_totals: Dict[str, int] = {}
        self._pages_recorded = 0
        self._last_report: Optional[ConsumedCapacityReport] = None
        self._last_decision: Optional[CapacityDecision] = None
        self.decisions: List[CapacityDecision] = []
        self._closed = False

    # -- legacy pacing API -------------------------------------------------

    def consume(self, units: int) -> None:
        """
        Records the amount of units consumed in the current pacing window.

        :param units: Number of units consumed
        """
        amount = int(units or 0)
        self._consumed += amount
        self._total_consumed += amount

    def acquire(self) -> None:
        """Sleeps the appropriate amount of time to follow the rate limit restriction."""
        delay = self._pacing_delay()
        self._time_module.sleep(max(0.0, delay))
        self._consumed = 0
        self._time_of_last_acquire = self._time_module.time()

    def _pacing_delay(self) -> float:
        elapsed = self._time_module.time() - self._time_of_last_acquire
        return self._consumed / float(self.rate_limit) - elapsed

    @property
    def rate_limit(self) -> float:
        """A limit of units per seconds."""
        return self._rate_limit

    @rate_limit.setter
    def rate_limit(self, rate_limit: float) -> None:
        if rate_limit <= 0:
            raise ValueError("rate_limit must be greater than zero")
        self._rate_limit = float(rate_limit)

    # -- source-aware accounting ------------------------------------------

    @property
    def source(self) -> str:
        """The dimension this budget is charged against."""
        return self._source

    @property
    def index_name(self) -> Optional[str]:
        """The pinned index component, if any."""
        return self._index_name

    @property
    def missing_policy(self) -> str:
        return self._missing_policy

    @property
    def strict(self) -> bool:
        return self._strict

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def total_consumed(self) -> int:
        """Confirmed units charged to the declared budget across all recorded pages."""
        return self._total_consumed

    #: Aliases for the confirmed cumulative charge.
    cumulative_consumed = total_consumed  # type: ignore[assignment]
    confirmed_consumed = total_consumed  # type: ignore[assignment]
    consumed_total = total_consumed  # type: ignore[assignment]
    consumed = total_consumed  # type: ignore[assignment]

    @property
    def pending_consumed(self) -> int:
        """Units accumulated since the last :meth:`acquire` pacing window."""
        return self._consumed

    @property
    def source_totals(self) -> Dict[str, int]:
        """
        Cumulative confirmed units per receipt block.

        Keys are ``'total'`` (the shared aggregate), ``'table'`` and
        ``'index:<name>'`` (plus an aggregate ``'index'`` sum). These blocks overlap
        and are reported for observability only; the budget charge is
        :attr:`total_consumed`.
        """
        return dict(self._source_totals)

    consumed_by_source = source_totals  # type: ignore[assignment]

    @property
    def pages_recorded(self) -> int:
        return self._pages_recorded

    @property
    def last_report(self) -> Optional[ConsumedCapacityReport]:
        return self._last_report

    @property
    def last_decision(self) -> Optional[CapacityDecision]:
        return self._last_decision

    def close(self) -> None:
        """Mark the budget closed; confirmed cumulative amounts stay readable."""
        self._closed = True

    def __enter__(self) -> 'RateLimiter':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _record_report_blocks(self, report: ConsumedCapacityReport) -> None:
        if report.has_total:
            self._source_totals[SOURCE_TOTAL] = self._source_totals.get(SOURCE_TOTAL, 0) + report.total
        if report.table is not None:
            self._source_totals[SOURCE_TABLE] = self._source_totals.get(SOURCE_TABLE, 0) + report.table
        for index_name, units in report.indexes.items():
            key = '{}:{}'.format(SOURCE_INDEX, index_name)
            self._source_totals[key] = self._source_totals.get(key, 0) + units
            self._source_totals[SOURCE_INDEX] = self._source_totals.get(SOURCE_INDEX, 0) + units

    def _select_charge(
        self, report: ConsumedCapacityReport, target_index: Optional[str]
    ) -> Tuple[int, bool]:
        source_key = self._source
        if source_key == SOURCE_TOTAL:
            if report.has_total:
                return report.total, False
            return 0, True
        if source_key == SOURCE_TABLE:
            if report.table is not None:
                return report.table, False
            # No comparable table item; the shared total is the conservative basis.
            return report.total if report.has_total else 0, True
        # INDEX source
        if target_index is not None and target_index in report.indexes:
            return report.indexes[target_index], False
        if target_index is None and len(report.indexes) == 1:
            return next(iter(report.indexes.values())), False
        # No comparable index breakdown (missing, or a different index).
        return report.total if report.has_total else 0, True

    def _missing_reason(self, report: ConsumedCapacityReport, target_index: Optional[str]) -> str:
        if self._source == SOURCE_INDEX:
            wanted = target_index or self._index_name or '<requested index>'
            available = ', '.join(report.index_names) or 'none'
            return (
                "index-scoped rate limit requires a comparable GlobalSecondaryIndexes "
                "breakdown for {!r}; receipt only provides total={} and indexes=[{}]".format(
                    wanted, report.total if report.has_total else '?', available
                )
            )
        if self._source == SOURCE_TABLE:
            return (
                "table-scoped rate limit requires a Table.CapacityUnits breakdown; "
                "receipt only provides total={}".format(report.total if report.has_total else '?')
            )
        return "requested capacity source is absent from the consumed-capacity receipt"

    def record_page(
        self,
        consumed_capacity: Any,
        index_name: Optional[str] = None,
    ) -> CapacityDecision:
        """
        Account for one page receipt and apply the declared source policy.

        Returns the :class:`CapacityDecision` for the page. Under the ``stop`` policy
        with a missing requested source this raises
        :class:`CapacitySourceUnavailable`; already-confirmed amounts are retained.
        """
        report = parse_consumed_capacity(consumed_capacity)
        self._last_report = report
        self._pages_recorded += 1
        self._record_report_blocks(report)

        target_index = index_name or self._index_name
        units, missing = self._select_charge(report, target_index)
        reason = self._missing_reason(report, target_index) if missing else None

        if missing and self._missing_policy == MISSING_STOP:
            decision = CapacityDecision(
                action=CapacityAction.STOP.value,
                units=0,
                source=self._source,
                index_name=target_index,
                total_units=report.total if report.has_total else None,
                reason=reason,
                missing_source=True,
                report=report,
            )
            self._last_decision = decision
            self.decisions.append(decision)
            raise CapacitySourceUnavailable(reason, decision=decision)

        action = CapacityAction.PROCEED.value
        if missing and self._missing_policy == MISSING_WAIT:
            action = CapacityAction.WAIT.value
        elif missing and self._missing_policy == MISSING_FALLBACK_TOTAL:
            action = CapacityAction.FALLBACK_TOTAL.value

        # Charge exactly the selected source (or the declared fallback basis). The
        # shared total and components are never summed.
        self.consume(units)

        wait_seconds = 0.0
        if action == CapacityAction.WAIT.value:
            # Explicit backpressure conclusion: pace the conservative basis now so a
            # controllable clock observes the wait deterministically.
            wait_seconds = max(0.0, self._pacing_delay())
            self._time_module.sleep(wait_seconds)
            self._consumed = 0
            self._time_of_last_acquire = self._time_module.time()

        decision = CapacityDecision(
            action=action,
            units=units,
            source=self._source,
            index_name=target_index,
            total_units=report.total if report.has_total else None,
            wait_seconds=wait_seconds,
            reason=reason,
            missing_source=missing,
            report=report,
        )
        self._last_decision = decision
        self.decisions.append(decision)
        return decision

    #: Descriptive aliases for accounting a receipt/page.
    consume_capacity = record_page  # type: ignore[assignment]
    record_consumed_capacity = record_page  # type: ignore[assignment]
    consume_consumed_capacity = record_page  # type: ignore[assignment]
    account = record_page  # type: ignore[assignment]
    record = record_page  # type: ignore[assignment]


# A budget tracker is the same confirmed-ledger object as the source-aware limiter.
CapacityBudget = RateLimiter
CapacityTracker = RateLimiter
ConsumptionTracker = RateLimiter
SourceAwareRateLimiter = RateLimiter
CapacityLimiter = RateLimiter
CapacityRateLimiter = RateLimiter
SourceRateLimiter = RateLimiter

# Report / parsing aliases for callers that prefer the "breakdown" vocabulary.
CapacityBreakdown = ConsumedCapacityReport
CapacityReport = ConsumedCapacityReport
extract_consumed_capacity = parse_consumed_capacity
get_capacity_report = parse_consumed_capacity
build_capacity_report = parse_consumed_capacity


def _normalize_capacity_options(options: Dict[str, Any]) -> Dict[str, Any]:
    """Map the various keyword names a caller may use onto RateLimiter parameters."""
    normalized: Dict[str, Any] = {}
    for key, value in options.items():
        if value is None:
            continue
        canonical = _CAPACITY_OPTION_ALIASES.get(key, key)
        normalized.setdefault(canonical, value)
    return normalized


def build_rate_limiter(rate_limit: Any = None, **options: Any) -> Optional[RateLimiter]:
    """
    Build a :class:`RateLimiter` from a numeric rate, a :class:`RateLimit` config,
    a mapping of options, or an existing :class:`RateLimiter`/budget.

    Returns ``None`` when no rate limiting was requested.
    """
    options = _normalize_capacity_options(options)
    existing = options.pop('rate_limiter', None) or options.pop('budget', None)
    if isinstance(existing, RateLimiter):
        return existing
    if isinstance(rate_limit, RateLimiter):
        return rate_limit
    if rate_limit is None and not options:
        return None
    known = {'time_module', 'clock', 'source', 'index_name', 'on_missing', 'strict', 'rate'}
    limiter_options = {key: value for key, value in options.items() if key in known}
    if 'clock' in limiter_options:
        limiter_options.setdefault('time_module', limiter_options.pop('clock'))
    return RateLimiter(rate_limit, **limiter_options)


class PageIterator(Iterator[_T]):
    """
    PageIterator handles Query and Scan result pagination.

    https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Query.Pagination.html
    https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Scan.html#Scan.Pagination
    """

    def __init__(
        self,
        operation: Callable[..., Dict[str, Any]],
        args: Any,
        kwargs: Dict[str, Any],
        rate_limit: Any = None,
        *,
        time_module: Optional[Any] = None,
        **capacity_options: Any,
    ) -> None:
        self._operation = operation
        self._args = args
        self._kwargs = kwargs
        self._last_evaluated_key = kwargs.get('exclusive_start_key')
        self._is_last_page = False
        self._total_scanned_count = 0
        self._closed = False
        self._last_decision: Optional[CapacityDecision] = None
        self._last_report: Optional[ConsumedCapacityReport] = None

        options = dict(capacity_options)
        if time_module is not None:
            options.setdefault('time_module', time_module)
        self._rate_limiter: Optional[RateLimiter] = build_rate_limiter(rate_limit, **options)

    def __iter__(self) -> Iterator[_T]:
        return self

    def __next__(self) -> _T:
        if self._closed:
            raise StopIteration()
        if self._is_last_page:
            raise StopIteration()

        self._kwargs['exclusive_start_key'] = self._last_evaluated_key

        if self._rate_limiter:
            self._rate_limiter.acquire()
            # Breakdown detail is required to budget a table/index source; the legacy
            # total-only mode keeps asking for TOTAL.
            self._kwargs['return_consumed_capacity'] = (
                INDEXES if self._rate_limiter.source in (SOURCE_TABLE, SOURCE_INDEX) else TOTAL
            )

        page = self._operation(*self._args, **self._kwargs)
        self._last_evaluated_key = page.get(LAST_EVALUATED_KEY)
        self._is_last_page = self._last_evaluated_key is None
        self._total_scanned_count += page[SCANNED_COUNT]

        if self._rate_limiter:
            index_name = self._kwargs.get('index_name') or self._rate_limiter.index_name
            self._last_decision = self._rate_limiter.record_page(
                page.get(CONSUMED_CAPACITY), index_name=index_name
            )
            self._last_report = self._rate_limiter.last_report

        return page

    def next(self) -> _T:
        return self.__next__()

    def close(self) -> None:
        """Terminate pagination; confirmed cumulative consumption stays accessible."""
        self._closed = True
        if self._rate_limiter is not None:
            self._rate_limiter.close()

    def __enter__(self) -> 'PageIterator[_T]':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @property
    def key_names(self) -> Iterable[str]:
        # If the current page has a last_evaluated_key, use it to determine key attributes
        if self._last_evaluated_key:
            return self._last_evaluated_key.keys()

        # Use the table meta data to determine the key attributes
        table_meta = self._operation.__self__.get_meta_table()  # type: ignore
        return table_meta.get_key_names(self._kwargs.get('index_name'))

    @property
    def page_size(self) -> Optional[int]:
        return self._kwargs.get('limit')

    @page_size.setter
    def page_size(self, page_size: int) -> None:
        self._kwargs['limit'] = page_size

    @property
    def last_evaluated_key(self) -> Optional[Dict[str, Dict[str, Any]]]:
        return self._last_evaluated_key

    @property
    def total_scanned_count(self) -> int:
        return self._total_scanned_count

    @property
    def rate_limiter(self) -> Optional[RateLimiter]:
        return self._rate_limiter

    #: The confirmed capacity budget/tracker for this scan.
    capacity = rate_limiter
    budget = rate_limiter

    @property
    def cumulative_consumed(self) -> int:
        """Confirmed units charged to the declared source across fetched pages."""
        return self._rate_limiter.total_consumed if self._rate_limiter else 0

    total_consumed = cumulative_consumed  # type: ignore[assignment]
    confirmed_consumed = cumulative_consumed  # type: ignore[assignment]
    consumed = cumulative_consumed  # type: ignore[assignment]

    @property
    def last_capacity_report(self) -> Optional[ConsumedCapacityReport]:
        return self._last_report

    capacity_report = last_capacity_report  # type: ignore[assignment]
    last_report = last_capacity_report  # type: ignore[assignment]

    @property
    def source_totals(self) -> Dict[str, int]:
        """Cumulative confirmed units per receipt block for this scan."""
        return self._rate_limiter.source_totals if self._rate_limiter is not None else {}

    consumed_by_source = source_totals  # type: ignore[assignment]

    @property
    def last_decision(self) -> Optional[CapacityDecision]:
        return self._last_decision

    @property
    def closed(self) -> bool:
        return self._closed


class ResultIterator(Iterator[_T]):
    """
    ResultIterator handles Query and Scan item pagination.

    https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Query.Pagination.html
    https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Scan.html#Scan.Pagination
    """

    def __init__(
        self,
        operation: Callable[..., Dict[str, Any]],
        args: Any,
        kwargs: Dict[str, Any],
        map_fn: Optional[Callable[[Dict[str, Any]], _T]] = None,
        limit: Optional[int] = None,
        rate_limit: Any = None,
        **capacity_options: Any,
    ) -> None:
        self.page_iter: PageIterator = PageIterator(
            operation, args, kwargs, rate_limit, **capacity_options
        )
        self._map_fn = map_fn
        self._limit = limit
        self._total_count = 0
        self._index = 0
        self._count = 0
        self._items: Optional[List[Dict[str, Any]]] = None
        self._closed = False

    def _get_next_page(self) -> None:
        page = next(self.page_iter)
        self._count = page[CAMEL_COUNT]
        self._items = page.get(ITEMS)  # not returned if 'Select' is set to 'COUNT'
        self._index = 0 if self._items else self._count
        self._total_count += self._count

    def __iter__(self) -> Iterator[_T]:
        return self

    def __next__(self) -> _T:
        if self._limit == 0:
            raise StopIteration
        if self._closed:
            raise StopIteration

        while self._index == self._count:
            self._get_next_page()

        item = self._items[self._index]
        self._index += 1
        if self._limit is not None:
            self._limit -= 1
        if self._map_fn:
            item = self._map_fn(item)
        return item

    def next(self) -> _T:
        return self.__next__()

    def close(self) -> None:
        """Close the underlying page iterator; confirmed cumulative amounts remain."""
        self._closed = True
        self.page_iter.close()

    def __enter__(self) -> 'ResultIterator[_T]':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @property
    def last_evaluated_key(self) -> Optional[Dict[str, Dict[str, Any]]]:
        if self._index == self._count:
            # Not started iterating yet: return `exclusive_start_key` if set, otherwise expect None; or,
            # Entire page has been consumed: last_evaluated_key is whatever DynamoDB returned
            # It may correspond to the current item, or it may correspond to an item evaluated but not returned.
            return self.page_iter.last_evaluated_key

        # In the middle of a page of results: reconstruct a last_evaluated_key from the current item
        # The operation should be resumed starting at the last item returned, not the last item evaluated.
        # This can occur if the 'limit' is reached in the middle of a page.
        item = self._items[self._index - 1]
        return {key: item[key] for key in self.page_iter.key_names}

    @property
    def total_count(self) -> int:
        return self._total_count

    # -- capacity observability -------------------------------------------

    @property
    def rate_limiter(self) -> Optional[RateLimiter]:
        return self.page_iter.rate_limiter

    capacity = rate_limiter  # type: ignore[assignment]
    budget = rate_limiter  # type: ignore[assignment]

    @property
    def cumulative_consumed(self) -> int:
        return self.page_iter.cumulative_consumed

    total_consumed = cumulative_consumed  # type: ignore[assignment]
    confirmed_consumed = cumulative_consumed  # type: ignore[assignment]
    consumed = cumulative_consumed  # type: ignore[assignment]

    @property
    def source_totals(self) -> Dict[str, int]:
        limiter = self.page_iter.rate_limiter
        return limiter.source_totals if limiter is not None else {}

    @property
    def last_report(self) -> Optional[ConsumedCapacityReport]:
        return self.page_iter.last_capacity_report

    capacity_report = last_report  # type: ignore[assignment]

    @property
    def last_decision(self) -> Optional[CapacityDecision]:
        return self.page_iter.last_decision

    @property
    def closed(self) -> bool:
        return self._closed
