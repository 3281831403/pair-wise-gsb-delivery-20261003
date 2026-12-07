"""
Deterministic tests for source-aware (table vs secondary-index) read-capacity
budgeting in ``pynamodb.pagination``.

All tests use a controllable clock and fixed receipt pages; no request is sent to
AWS.
"""
import copy
import os

import pytest
from unittest.mock import patch

os.environ.setdefault('AWS_ACCESS_KEY_ID', 'test-access-key')
os.environ.setdefault('AWS_SECRET_ACCESS_KEY', 'test-secret-key')
os.environ.setdefault('AWS_DEFAULT_REGION', 'us-east-1')
os.environ.setdefault('AWS_EC2_METADATA_DISABLED', 'true')

from pynamodb.attributes import UnicodeAttribute
from pynamodb.exceptions import CapacitySourceUnavailable
from pynamodb.indexes import AllProjection, GlobalSecondaryIndex
from pynamodb.models import Model
from pynamodb.pagination import (
    CapacityAction,
    CapacityBudget,
    CapacitySource,
    ConsumedCapacityReport,
    MissingSourcePolicy,
    PageIterator,
    RateLimit,
    RateLimiter,
    ResultIterator,
    capacity_units_for_source,
    parse_consumed_capacity,
    select_capacity_units,
)


INDEX_NAME = 'title_index'
FULL_RECEIPT = {
    'CapacityUnits': 5,
    'Table': {'CapacityUnits': 2},
    'GlobalSecondaryIndexes': {INDEX_NAME: {'CapacityUnits': 3}},
}


class MockClock:
    def __init__(self):
        self.current_time = 0.0
        self.sleeps = []

    def time(self):
        return self.current_time

    def sleep(self, amount):
        self.sleeps.append(float(amount))
        self.current_time += float(amount)

    def advance(self, amount):
        self.current_time += amount


class FakeOperation:
    """Records every request kwargs and returns queued fixed pages."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(kwargs)
        if not self.pages:
            raise AssertionError('unexpected extra page request')
        return self.pages.pop(0)


def empty_filtered_page(receipt=None, last_evaluated_key=None, scanned=7):
    page = {'Count': 0, 'ScannedCount': scanned,
            'ConsumedCapacity': copy.deepcopy(receipt or FULL_RECEIPT)}
    if last_evaluated_key is not None:
        page['LastEvaluatedKey'] = last_evaluated_key
    return page


def item_page(items, receipt, last_evaluated_key=None, count=None, scanned=None):
    page = {
        'Count': count if count is not None else len(items),
        'ScannedCount': scanned if scanned is not None else len(items),
        'Items': items,
        'ConsumedCapacity': copy.deepcopy(receipt),
    }
    if last_evaluated_key is not None:
        page['LastEvaluatedKey'] = last_evaluated_key
    return page


# ---------------------------------------------------------------------------
# Receipt parsing / source selection
# ---------------------------------------------------------------------------

def test_parse_retains_shared_total_and_components_without_summing():
    report = parse_consumed_capacity(FULL_RECEIPT)
    assert isinstance(report, ConsumedCapacityReport)
    assert report.total == 5
    assert report.has_total is True
    assert report.table == 2
    assert report.indexes == {INDEX_NAME: 3}
    assert report.used_sources == ('total', 'table', 'index')
    assert report.index_names == (INDEX_NAME,)

    assert report.units_for(CapacitySource.TOTAL) == 5
    assert report.units_for(CapacitySource.TABLE) == 2
    assert report.units_for(CapacitySource.INDEX, INDEX_NAME) == 3

    units, missing, parsed = select_capacity_units(FULL_RECEIPT, 'index', INDEX_NAME)
    assert (units, missing) == (3, False)
    assert parsed.total == 5

    assert capacity_units_for_source(FULL_RECEIPT, 'total') == 5
    assert capacity_units_for_source(FULL_RECEIPT, 'table') == 2
    assert capacity_units_for_source(FULL_RECEIPT, 'index', 'other_index') is None


def test_parse_handles_total_only_and_local_index_sections():
    report = parse_consumed_capacity({'CapacityUnits': 5})
    assert report.total == 5 and report.table is None and report.indexes == {}
    assert report.used_sources == ('total',)

    lsi = {
        'CapacityUnits': 4,
        'LocalSecondaryIndexes': {'lsi_name': {'CapacityUnits': 4}},
    }
    report_lsi = parse_consumed_capacity(lsi)
    assert report_lsi.indexes == {'lsi_name': 4}
    assert report_lsi.units_for('index', 'lsi_name') == 4


# ---------------------------------------------------------------------------
# Core scenario: index-scoped charge with total still explicit
# ---------------------------------------------------------------------------

def test_index_budget_pays_only_index_while_total_stays_explicit():
    clock = MockClock()
    next_key = {'title': {'S': 'next-page'}}
    pages = [
        empty_filtered_page(FULL_RECEIPT, last_evaluated_key=next_key, scanned=7),
        item_page(
            [{'user_id': {'S': 'u1'}}],
            {'CapacityUnits': 4, 'Table': {'CapacityUnits': 1},
             'GlobalSecondaryIndexes': {INDEX_NAME: {'CapacityUnits': 3}}},
        ),
    ]
    operation = FakeOperation(pages)
    limiter = RateLimiter(
        rate_limit=1000, time_module=clock, source='index',
        index_name=INDEX_NAME, on_missing='stop',
    )
    iterator = PageIterator(operation, (), {'index_name': INDEX_NAME}, rate_limit=limiter)

    first_page = next(iterator)
    assert first_page['Count'] == 0
    assert 'Items' not in first_page  # filtered page returned no elements

    # Only the index component is paid against the index budget.
    assert limiter.total_consumed == 3
    assert iterator.cumulative_consumed == 3
    assert iterator.rate_limiter is limiter

    # The shared total and every component remain visible as confirmed data.
    totals = limiter.source_totals
    assert totals['total'] == 5
    assert totals['table'] == 2
    assert totals['index:{}'.format(INDEX_NAME)] == 3
    assert totals['index'] == 3
    assert limiter.last_report.total == 5
    assert iterator.last_capacity_report.total == 5

    decision = iterator.last_decision
    assert decision.action == CapacityAction.PROCEED.value
    assert decision.units == 3
    assert decision.missing_source is False

    # The request requested breakdown detail and carried the index dimension.
    first_request = operation.calls[0]
    assert first_request['return_consumed_capacity'] == 'INDEXES'
    assert first_request['index_name'] == INDEX_NAME
    assert first_request['exclusive_start_key'] is None

    # The next page's actual request conditions are verifiable.
    next(iterator)
    second_request = operation.calls[1]
    assert second_request['exclusive_start_key'] == next_key
    assert second_request['index_name'] == INDEX_NAME
    assert second_request['return_consumed_capacity'] == 'INDEXES'

    # Cumulative confirmed amounts across both pages.
    assert limiter.total_consumed == 6          # 3 + 3 index units
    assert limiter.source_totals['total'] == 9  # 5 + 4 shared totals
    assert limiter.source_totals['table'] == 3  # 2 + 1
    assert limiter.source_totals['index:{}'.format(INDEX_NAME)] == 6

    with pytest.raises(StopIteration):
        next(iterator)


def test_rate_limit_config_object_and_dict_are_accepted():
    clock = MockClock()
    config = RateLimit(
        rate=10, source=CapacitySource.INDEX, index_name=INDEX_NAME,
        on_missing=MissingSourcePolicy.STOP, time_module=clock,
    )
    operation = FakeOperation([empty_filtered_page()])
    iterator = PageIterator(operation, (), {'index_name': INDEX_NAME}, rate_limit=config)
    next(iterator)
    assert iterator.rate_limiter.source == 'index'
    assert iterator.rate_limiter.missing_policy == 'stop'
    assert iterator.cumulative_consumed == 3

    dict_config = {
        'rate': 10, 'source': 'index', 'index_name': INDEX_NAME,
        'on_missing': 'stop', 'time_module': MockClock(),
    }
    operation2 = FakeOperation([empty_filtered_page()])
    iterator2 = PageIterator(operation2, (), {'index_name': INDEX_NAME}, rate_limit=dict_config)
    next(iterator2)
    assert iterator2.cumulative_consumed == 3


def test_legacy_numeric_rate_limit_still_uses_shared_total():
    clock = MockClock()
    operation = FakeOperation([empty_filtered_page()])
    iterator = PageIterator(
        operation, (), {'index_name': INDEX_NAME}, rate_limit=5, time_module=clock
    )
    next(iterator)
    assert iterator.rate_limiter.source == 'total'
    assert iterator.cumulative_consumed == 5  # legacy charges the top-level total
    assert operation.calls[0]['return_consumed_capacity'] == 'TOTAL'
    # Observability ledger still records the blocks the fixed receipt carried,
    # but the budget charge followed the shared total.
    assert iterator.rate_limiter.source_totals['total'] == 5
    assert iterator.rate_limiter.source_totals['index:{}'.format(INDEX_NAME)] == 3


def test_empty_filtered_page_is_not_undercounted_through_result_iterator():
    next_key = {'title': {'S': 'k'}}
    pages = [
        empty_filtered_page(FULL_RECEIPT, last_evaluated_key=next_key, scanned=9),
        item_page(
            [{'user_id': {'S': 'u'}}],
            {'CapacityUnits': 2, 'Table': {'CapacityUnits': 1},
             'GlobalSecondaryIndexes': {INDEX_NAME: {'CapacityUnits': 1}}},
        ),
    ]
    operation = FakeOperation(pages)
    result = ResultIterator(
        operation, (), {'index_name': INDEX_NAME},
        rate_limit=RateLimit(rate=1000, source='index', index_name=INDEX_NAME),
    )

    items = list(result)
    assert items == [{'user_id': {'S': 'u'}}]
    assert result.total_count == 1
    assert result.rate_limiter.pages_recorded == 2
    assert result.cumulative_consumed == 4       # 3 + 1 index units
    assert result.source_totals['total'] == 7   # 5 + 2 shared totals
    assert operation.calls[1]['exclusive_start_key'] == next_key


# ---------------------------------------------------------------------------
# Close / abort: confirmed cumulative amounts stay readable
# ---------------------------------------------------------------------------

def test_cumulative_remains_after_explicit_close():
    operation = FakeOperation([
        empty_filtered_page(FULL_RECEIPT, last_evaluated_key={'title': {'S': 'k'}}),
        item_page([{'user_id': {'S': 'u'}}], FULL_RECEIPT),
    ])
    iterator = PageIterator(
        operation, (), {'index_name': INDEX_NAME},
        rate_limit=RateLimit(rate=1000, source='index', index_name=INDEX_NAME),
    )
    next(iterator)
    iterator.close()

    assert iterator.closed is True
    assert iterator.rate_limiter.closed is True
    assert iterator.cumulative_consumed == 3
    assert iterator.source_totals['total'] == 5
    with pytest.raises(StopIteration):
        next(iterator)


def test_cumulative_survives_read_abort_break_then_close():
    pages = [
        item_page(
            [{'user_id': {'S': 'a'}}, {'user_id': {'S': 'b'}}],
            FULL_RECEIPT, last_evaluated_key={'title': {'S': 'k'}}, count=2, scanned=2,
        ),
        item_page([{'user_id': {'S': 'c'}}], FULL_RECEIPT),
    ]
    operation = FakeOperation(pages)
    result = ResultIterator(
        operation, (), {'index_name': INDEX_NAME},
        rate_limit=RateLimit(rate=1000, source='index', index_name=INDEX_NAME),
    )

    for _item in result:
        break  # abort after the first delivered item; page 1 was already fetched/accounted

    assert result.cumulative_consumed == 3
    assert result.source_totals['index:{}'.format(INDEX_NAME)] == 3
    result.close()
    assert result.closed is True
    assert result.cumulative_consumed == 3
    with pytest.raises(StopIteration):
        next(result)


def test_context_manager_close_retains_totals():
    operation = FakeOperation([empty_filtered_page()])
    with PageIterator(
        operation, (), {'index_name': INDEX_NAME},
        rate_limit=RateLimit(rate=1000, source='index', index_name=INDEX_NAME),
    ) as iterator:
        next(iterator)

    assert iterator.closed is True
    assert iterator.cumulative_consumed == 3
    assert iterator.last_report.total == 5


# ---------------------------------------------------------------------------
# Missing comparable index breakdown: explicit wait or stop conclusion
# ---------------------------------------------------------------------------

TOTAL_ONLY_RECEIPT = {'CapacityUnits': 5}
DIFFERENT_INDEX_RECEIPT = {
    'CapacityUnits': 5,
    'GlobalSecondaryIndexes': {'other_index': {'CapacityUnits': 3}},
}


def test_missing_index_breakdown_stop_policy_raises_explicit_conclusion():
    limiter = RateLimiter(
        rate_limit=1, time_module=MockClock(), source='index',
        index_name=INDEX_NAME, on_missing='stop',
    )
    with pytest.raises(CapacitySourceUnavailable) as exc_info:
        limiter.record_page(TOTAL_ONLY_RECEIPT)

    decision = exc_info.value.decision
    assert decision.stopped is True
    assert decision.action == CapacityAction.STOP.value
    assert decision.missing_source is True
    assert INDEX_NAME in decision.reason
    assert limiter.last_decision.stopped is True

    # The receipt blocks that did arrive are still confirmed; the unknown index is not charged.
    assert limiter.source_totals['total'] == 5
    assert limiter.total_consumed == 0


def test_strict_flag_defaults_missing_policy_to_stop():
    limiter = RateLimiter(1, MockClock(), source='index', index_name=INDEX_NAME, strict=True)
    assert limiter.missing_policy == 'stop'
    with pytest.raises(CapacitySourceUnavailable):
        limiter.record_page(TOTAL_ONLY_RECEIPT)


def test_breakdown_for_a_different_index_is_treated_as_missing():
    limiter = RateLimiter(
        1, MockClock(), source='index', index_name=INDEX_NAME, on_missing=MissingSourcePolicy.STOP
    )
    with pytest.raises(CapacitySourceUnavailable):
        limiter.record_page(DIFFERENT_INDEX_RECEIPT)


def test_page_iterator_stop_keeps_prior_confirmed_totals():
    clock = MockClock()
    pages = [
        empty_filtered_page(FULL_RECEIPT, last_evaluated_key={'title': {'S': 'x'}}),
        empty_filtered_page(TOTAL_ONLY_RECEIPT),
    ]
    operation = FakeOperation(pages)
    iterator = PageIterator(
        operation, (), {'index_name': INDEX_NAME},
        rate_limit=RateLimit(
            rate=1000, source='index', index_name=INDEX_NAME,
            on_missing='stop', time_module=clock,
        ),
    )
    next(iterator)
    assert iterator.cumulative_consumed == 3

    with pytest.raises(CapacitySourceUnavailable):
        next(iterator)

    assert iterator.rate_limiter.last_decision.stopped is True
    assert iterator.cumulative_consumed == 3  # the stopping page charged nothing
    assert iterator.rate_limiter.source_totals['total'] == 10  # both totals confirmed


def test_missing_index_breakdown_wait_policy_gives_deterministic_wait():
    clock = MockClock()
    limiter = RateLimiter(
        rate_limit=1, time_module=clock, source='index',
        index_name=INDEX_NAME, on_missing='wait',
    )
    limiter.acquire()

    decision = limiter.record_page(TOTAL_ONLY_RECEIPT)
    assert decision.waiting is True
    assert decision.missing_source is True
    assert decision.units == 5  # conservative basis is the shared total
    assert decision.wait_seconds == pytest.approx(5.0)
    assert clock.sleeps and clock.sleeps[-1] == pytest.approx(5.0)
    assert clock.time() == pytest.approx(5.0)
    assert limiter.total_consumed == 5


def test_page_iterator_wait_policy_concludes_wait_and_continues():
    clock = MockClock()
    pages = [
        empty_filtered_page(TOTAL_ONLY_RECEIPT, last_evaluated_key={'title': {'S': 'k'}}),
        item_page([{'user_id': {'S': 'u'}}], FULL_RECEIPT),
    ]
    operation = FakeOperation(pages)
    limiter = RateLimiter(
        rate_limit=1, time_module=clock, source='index',
        index_name=INDEX_NAME, on_missing='wait',
    )
    iterator = PageIterator(operation, (), {'index_name': INDEX_NAME}, rate_limit=limiter)

    next(iterator)
    assert iterator.last_decision.waiting is True
    assert clock.time() == pytest.approx(5.0)

    next(iterator)  # wait conclusion did not stop the scan
    assert iterator.last_decision.action == CapacityAction.PROCEED.value
    assert iterator.cumulative_consumed == 8  # 5 fallback basis + 3 index


@pytest.mark.parametrize('policy', [None, 'total', 'fallback_total', MissingSourcePolicy.FALLBACK_TOTAL])
def test_total_only_receipt_keeps_declared_total_limit(policy):
    kwargs = dict(rate_limit=1000, time_module=MockClock(), source='index', index_name=INDEX_NAME)
    if policy is not None:
        kwargs['on_missing'] = policy
    limiter = RateLimiter(**kwargs)
    decision = limiter.record_page(TOTAL_ONLY_RECEIPT)
    assert decision.action == CapacityAction.FALLBACK_TOTAL.value
    assert decision.units == 5
    assert limiter.total_consumed == 5


def test_configuration_aliases_and_validation():
    clock = MockClock()
    configured = RateLimiter(
        RateLimit(rate=2, source=CapacitySource.INDEX, index_name=INDEX_NAME,
                  on_missing=MissingSourcePolicy.WAIT, time_module=clock)
    )
    assert configured.source == 'index'
    assert configured.missing_policy == 'wait'
    assert isinstance(CapacityBudget(1, MockClock()), RateLimiter)

    via_dimension = RateLimiter(3, MockClock(), dimension='gsi')
    assert via_dimension.source == 'index'

    with pytest.raises(ValueError):
        RateLimiter(1, source='not-a-source')
    with pytest.raises(ValueError):
        RateLimit(0, source='index')
    with pytest.raises(ValueError):
        RateLimiter(0)


# ---------------------------------------------------------------------------
# Shared client, independent dimensions
# ---------------------------------------------------------------------------

class _TitleIndex(GlobalSecondaryIndex):
    class Meta:
        index_name = INDEX_NAME
        projection = AllProjection()

    title = UnicodeAttribute(hash_key=True)


class _IsolationModel(Model):
    class Meta:
        table_name = 'IsolationSharedClientTable'

    user_id = UnicodeAttribute(hash_key=True)
    title = UnicodeAttribute(null=True)
    title_index = _TitleIndex()


def test_two_dimension_queries_share_client_but_not_budgets():
    clock = MockClock()
    table_receipt = {'CapacityUnits': 5, 'Table': {'CapacityUnits': 5}}
    recorded_params = []

    def fake_make_api_call(operation_name, operation_kwargs):
        recorded_params.append(operation_kwargs)
        if operation_kwargs.get('IndexName') == INDEX_NAME:
            receipt = copy.deepcopy(FULL_RECEIPT)
        else:
            receipt = copy.deepcopy(table_receipt)
        return {'Count': 0, 'ScannedCount': 3, 'ConsumedCapacity': receipt}

    _IsolationModel._connection = None
    with patch('pynamodb.connection.Connection._make_api_call', side_effect=fake_make_api_call):
        shared_connection = _IsolationModel._get_connection()

        table_iter = _IsolationModel.query(
            'user-hash',
            rate_limit=RateLimit(rate=100000, source='table', time_module=clock),
        )
        list(table_iter)

        index_iter = _IsolationModel.title_index.query(
            'title-hash',
            rate_limit=RateLimit(rate=100000, source='index', index_name=INDEX_NAME,
                                 time_module=clock),
        )
        list(index_iter)

        assert _IsolationModel._get_connection() is shared_connection

    assert len(recorded_params) == 2
    assert 'IndexName' not in recorded_params[0]
    assert recorded_params[0]['ReturnConsumedCapacity'] == 'INDEXES'
    assert recorded_params[1]['IndexName'] == INDEX_NAME
    assert recorded_params[1]['ReturnConsumedCapacity'] == 'INDEXES'

    # Each query owns its confirmed ledger; sharing the client does not deduct cross-dimension.
    assert table_iter.rate_limiter is not index_iter.rate_limiter
    assert table_iter.cumulative_consumed == 5
    assert table_iter.source_totals.get('table') == 5
    assert index_iter.cumulative_consumed == 3
    assert index_iter.source_totals['index:{}'.format(INDEX_NAME)] == 3
    assert index_iter.source_totals['total'] == 5
