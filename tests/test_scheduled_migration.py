from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

fakeredis = pytest.importorskip('fakeredis')

from rq import Queue  # noqa: E402
from rq.job import Job, JobStatus  # noqa: E402
from rq.registry import ScheduledJobRegistry  # noqa: E402
from rq.scheduled_migration import (  # noqa: E402
    PromotionStatus,
    promote_due_job,
    promote_due_jobs,
    read_due_page,
)
from rq.utils import as_text, datetime_from_timestamp, timestamp_from_datetime  # noqa: E402

UTC = timezone.utc
ANCHOR = datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC)
WHOLE_SECOND = timestamp_from_datetime(ANCHOR)
EXACT_AT = ANCHOR + timedelta(microseconds=500_000)
LATER_AT = ANCHOR + timedelta(microseconds=750_000)
EXACT_DEADLINE = timestamp_from_datetime(EXACT_AT)
LATER_DEADLINE = timestamp_from_datetime(LATER_AT)

LEGACY_ID = 'migration-legacy-whole-second'
EXACT_ID = 'migration-subsecond-exact'
LATER_ID = 'migration-subsecond-later'


class ControlledClock:
    def __init__(self, moment: datetime):
        self.moment = moment

    def timestamp(self) -> float:
        return self.moment.timestamp()

    def advance(self, *, microseconds: int = 0, seconds: int = 0) -> None:
        self.moment += timedelta(seconds=seconds, microseconds=microseconds)


@pytest.fixture
def migration_stack():
    connection = fakeredis.FakeRedis()
    queue = Queue('migration', connection=connection)
    registry = ScheduledJobRegistry(queue=queue)

    legacy_job = Job.create('tests.fixtures.say_hello', id=LEGACY_ID, connection=connection)
    exact_job = Job.create('tests.fixtures.say_hello', id=EXACT_ID, connection=connection)
    later_job = Job.create('tests.fixtures.say_hello', id=LATER_ID, connection=connection)
    legacy_job.save()
    exact_job.save()
    later_job.save()

    # Simulate an old process: it wrote calendar.timegm(utctimetuple()),
    # which is an integer score and loses sub-second precision.
    connection.zadd(registry.key, {LEGACY_ID: WHOLE_SECOND})
    registry.schedule(exact_job, EXACT_AT)
    registry.schedule(later_job, LATER_AT)

    clock = ControlledClock(EXACT_AT)
    return connection, queue, registry, clock, legacy_job, exact_job, later_job


def test_microsecond_precision_timezones_and_legacy_scores(migration_stack):
    connection, registry = migration_stack[0], migration_stack[2]

    assert connection.zscore(registry.key, LEGACY_ID) == WHOLE_SECOND
    assert isinstance(connection.zscore(registry.key, LEGACY_ID), float)
    assert connection.zscore(registry.key, EXACT_ID) == EXACT_DEADLINE
    assert connection.zscore(registry.key, LATER_ID) == LATER_DEADLINE

    assert registry.get_scheduled_time(LEGACY_ID) == ANCHOR
    assert registry.get_scheduled_time(EXACT_ID) == EXACT_AT
    assert registry.get_scheduled_time(LATER_ID) == LATER_AT
    assert datetime_from_timestamp(WHOLE_SECOND) == ANCHOR

    aware_eight_hours = datetime(2026, 12, 2, 16, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    assert timestamp_from_datetime(aware_eight_hours) == WHOLE_SECOND

    timezone_queue = Queue('timezone-check', connection=connection)
    timezone_registry = ScheduledJobRegistry(queue=timezone_queue)
    timezone_job = Job.create('tests.fixtures.say_hello', id='tz-aware', connection=connection)
    timezone_job.save()
    timezone_registry.schedule(timezone_job, aware_eight_hours)
    assert connection.zscore(timezone_registry.key, 'tz-aware') == WHOLE_SECOND
    assert timezone_registry.get_scheduled_time('tz-aware') == ANCHOR


def test_equal_score_ties_remain_member_ordered():
    connection = fakeredis.FakeRedis()
    registry = ScheduledJobRegistry('tie-order', connection=connection)
    connection.zadd(registry.key, {'tie-z': 100, 'tie-a': 100, 'tie-m': 100})

    assert registry.get_jobs_to_schedule(100, chunk_size=10) == ['tie-a', 'tie-m', 'tie-z']
    assert read_due_page(registry, 100, page_size=2, page=0) == ['tie-a', 'tie-m']
    assert read_due_page(registry, 100, page_size=2, page=1) == ['tie-z']


def test_fixed_boundary_pagination_failure_handoff_and_clock_advance(migration_stack):
    connection, queue, registry, clock, legacy_job, exact_job, later_job = migration_stack

    # At C = EXACT_AT, the exact subsecond item is inclusive and the later
    # item is still outside the round boundary.
    deadline = clock.timestamp()
    assert deadline == EXACT_DEADLINE

    first_page = read_due_page(registry, deadline, page_size=1, page=0)
    second_page = read_due_page(registry, deadline, page_size=1, page=1)
    assert first_page == [LEGACY_ID]
    assert second_page == [EXACT_ID]
    assert registry.get_jobs_to_schedule(deadline, chunk_size=10) == [LEGACY_ID, EXACT_ID]

    # The first promoter sees the registered member, then its RQ enqueue path
    # fails. The transaction must not move the item or push a queue entry.
    failure_calls = 0

    def failing_enqueue(self, job, pipeline=None, at_front=False, unique=False):
        nonlocal failure_calls
        failure_calls += 1
        assert job.id == LEGACY_ID
        assert connection.zscore(registry.key, LEGACY_ID) is not None
        raise RuntimeError('injected enqueue failure after scheduled registration was visible')

    with mock.patch.object(Queue, '_enqueue_job', failing_enqueue):
        first_attempt = promote_due_job(registry, legacy_job, queue, deadline=deadline)

    assert failure_calls == 1
    assert first_attempt.status is PromotionStatus.FAILED
    assert 'injected enqueue failure' in str(first_attempt.error)
    assert connection.zscore(registry.key, LEGACY_ID) == WHOLE_SECOND
    assert connection.lrange(queue.key, 0, -1) == []

    # Another scheduler/process starts a new promotion but reuses the same
    # deterministic deadline. The failed legacy item is still claimable.
    second_batch = promote_due_jobs(registry, queue, deadline=deadline, chunk_size=10)
    assert second_batch.deadline == deadline
    assert second_batch.promoted_job_ids == [LEGACY_ID, EXACT_ID]
    assert second_batch.failed_outcomes == []
    assert connection.lrange(queue.key, 0, -1) == [LEGACY_ID.encode(), EXACT_ID.encode()]
    assert connection.zrange(registry.key, 0, -1, withscores=True) == [
        (LATER_ID.encode(), LATER_DEADLINE)
    ]

    # Advancing the controlled clock crosses the later subsecond boundary only
    # after the fixed round has finished.
    clock.advance(microseconds=250_000)
    later_deadline = clock.timestamp()
    assert later_deadline == LATER_DEADLINE
    assert read_due_page(registry, later_deadline, page_size=1) == [LATER_ID]

    later_batch = promote_due_jobs(registry, queue, deadline=later_deadline, chunk_size=10)
    assert later_batch.promoted_job_ids == [LATER_ID]
    assert connection.lrange(queue.key, 0, -1) == [
        LEGACY_ID.encode(),
        EXACT_ID.encode(),
        LATER_ID.encode(),
    ]
    assert connection.zrange(registry.key, 0, -1) == []

    # The business consumer observes the actual Redis queue order and executes
    # the real RQ job path without timed sleeping.
    observed_job_ids: list[str] = []
    observed_results: list[str] = []
    while True:
        popped = Queue.lpop([queue.key], None, connection=connection)
        if popped is None:
            break
        _, raw_job_id = popped
        job_id = as_text(raw_job_id)
        observed_job_ids.append(job_id)
        observed = Job.fetch(job_id, connection=connection)
        observed_results.append(observed.perform())

    assert observed_job_ids == [LEGACY_ID, EXACT_ID, LATER_ID]
    assert observed_results == ['Hi there, Stranger!'] * 3


def test_repeated_promotion_does_not_duplicate_queue_entry(migration_stack):
    connection, queue, registry, _clock, legacy_job, _exact, _later = migration_stack
    deadline = WHOLE_SECOND + 1

    first = promote_due_job(registry, legacy_job, queue, deadline=deadline)
    assert first.status is PromotionStatus.PROMOTED

    refetched = Job.fetch(LEGACY_ID, connection=connection)
    second = promote_due_job(registry, refetched, queue, deadline=deadline)
    assert second.status is PromotionStatus.ALREADY_CLAIMED

    assert connection.lrange(queue.key, 0, -1) == [LEGACY_ID.encode()]
    assert connection.zscore(registry.key, LEGACY_ID) is None


def test_concurrent_promoters_claim_each_member_once():
    connection = fakeredis.FakeRedis()
    registry_a = ScheduledJobRegistry('race', connection=connection)
    registry_b = ScheduledJobRegistry('race', connection=connection)
    queue_a = Queue('race', connection=connection)
    queue_b = Queue('race', connection=connection)
    job = Job.create('tests.fixtures.say_hello', id='race-job', connection=connection)
    job.save()
    connection.zadd(registry_a.key, {'race-job': WHOLE_SECOND})

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as executor:
        future_a = executor.submit(promote_due_jobs, registry_a, queue_a, deadline=WHOLE_SECOND + 1)
        future_b = executor.submit(promote_due_jobs, registry_b, queue_b, deadline=WHOLE_SECOND + 1)
        batch_a = future_a.result(timeout=10)
        batch_b = future_b.result(timeout=10)

    statuses = [outcome.status for batch in (batch_a, batch_b) for outcome in batch.outcomes]
    queue_ids = connection.lrange(queue_a.key, 0, -1)
    assert queue_ids == [b'race-job'], (statuses, queue_ids)
    assert connection.llen(queue_a.key) == 1
    assert connection.zcard(registry_a.key) == 0
    assert sum(status is PromotionStatus.PROMOTED for status in statuses) == 1
    assert all(
        status
        in {
            PromotionStatus.PROMOTED,
            PromotionStatus.CONTENTED,
            PromotionStatus.ALREADY_CLAIMED,
        }
        for status in statuses
    ), statuses


def test_rqscheduler_main_loop_uses_migration_promotion_with_fakeredis():
    from rq.scheduler import RQScheduler

    connection = fakeredis.FakeRedis()
    queue = Queue('scheduler-integration', connection=connection)
    job = queue.enqueue_at(datetime(2019, 1, 1, tzinfo=UTC), 'tests.fixtures.say_hello')

    scheduler = RQScheduler([queue], connection=connection, name='fakeredis-migration-scheduler')
    scheduler._connection = connection
    scheduler.prepare_registries([queue.name])
    scheduler.enqueue_scheduled_jobs()

    assert queue.job_ids == [job.id]
    assert len(ScheduledJobRegistry(queue=queue)) == 0
    job.refresh()
    assert job.get_status() is JobStatus.QUEUED
