#!/usr/bin/env python
"""Deterministic migration demonstration for mixed-second scheduled scores.

Run with the project virtual environment:

    .venv\\Scripts\\python.exe examples\\migration_subsecond_demo.py

The script uses ``fakeredis`` and a manually advanced clock. It does not start
Redis, sleep, or depend on wall-clock scheduling.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    import fakeredis
except ImportError as exc:  # pragma: no cover - helper for a missing demo dependency
    raise SystemExit('This demonstration requires fakeredis: pip install fakeredis') from exc

from rq import Queue
from rq.job import Job, JobStatus
from rq.registry import ScheduledJobRegistry
from rq.scheduled_migration import (
    PromotionStatus,
    promote_due_job,
    promote_due_jobs,
    read_due_page,
)
from rq.utils import as_text, datetime_from_timestamp, timestamp_from_datetime

from migration_subsecond_support import BUSINESS_SEEN_KEY, record_business_sighting

logging.getLogger('rq.scheduled_migration').setLevel(logging.CRITICAL)

UTC = timezone.utc
ANCHOR = datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC)
WHOLE_SECOND_SCORE = timestamp_from_datetime(ANCHOR)
EXACT_AT = ANCHOR + timedelta(microseconds=500_000)
LATER_AT = ANCHOR + timedelta(microseconds=750_000)
EXACT_DEADLINE = timestamp_from_datetime(EXACT_AT)
LATER_DEADLINE = timestamp_from_datetime(LATER_AT)

QUEUE_NAME = 'migration-subsecond'

LEGACY_ID = 'job-legacy-whole-second'
EXACT_ID = 'job-subsecond-exact-boundary'
LATER_ID = 'job-subsecond-later'

LEGACY_LABEL = 'legacy-whole-second'
EXACT_LABEL = 'subsecond-exact-at-boundary'
LATER_LABEL = 'subsecond-slightly-later'

FIRST_PROMOTER = 'worker-polling-promoter'
SECOND_PROMOTER = 'application-explicit-promoter'


class ControlledClock:
    def __init__(self, moment: datetime):
        self.moment = moment

    def timestamp(self) -> float:
        return self.moment.timestamp()

    def advance(self, *, microseconds: int = 0) -> None:
        self.moment += timedelta(microseconds=microseconds)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f'  PASS: {message}')


def format_timestamp(score: float) -> str:
    return datetime_from_timestamp(score).isoformat()


def show_scheduled_set(registry: ScheduledJobRegistry) -> list[dict[str, object]]:
    entries = registry.connection.zrange(registry.key, 0, -1, withscores=True)
    rows: list[dict[str, object]] = []
    print(f'\nScheduled sorted set: {registry.key}')
    if not entries:
        print('  <empty>')
    for member, score in entries:
        job_id = as_text(member)
        score_value = float(score)
        rows.append({'job_id': job_id, 'score': score_value})
        print(f'  {score_value:>18.6f}  {job_id:<38} {format_timestamp(score_value)}')
    return rows


def show_queue(queue: Queue, title: str = 'Actual queue list') -> list[str]:
    queue_ids = [as_text(job_id) for job_id in queue.connection.lrange(queue.key, 0, -1)]
    print(f'\n{title}: {queue.key}')
    print(f'  {queue_ids}')
    return queue_ids


def show_business_seen(connection: fakeredis.FakeRedis) -> list[str]:
    seen = [as_text(value) for value in connection.lrange(BUSINESS_SEEN_KEY, 0, -1)]
    print(f'\nBusiness-side records: {BUSINESS_SEEN_KEY}')
    print(f'  {seen}')
    return seen


class DemoPromoter:
    def __init__(self, name: str, registry: ScheduledJobRegistry, queue: Queue):
        self.name = name
        self.registry = registry
        self.queue = queue

    def promote(self, deadline: float, chunk_size: int = 10):
        print(f'\n{self.name}: using fixed deadline {deadline:.6f} ({format_timestamp(deadline)})')
        batch = promote_due_jobs(
            self.registry,
            self.queue,
            deadline=deadline,
            chunk_size=chunk_size,
        )
        for outcome in batch.outcomes:
            detail = f' error={outcome.error!r}' if outcome.error else ''
            print(f'  {outcome.job_id}: {outcome.status.value}{detail}')
        return batch


class BusinessConsumer:
    def __init__(self, queue: Queue):
        self.queue = queue
        self.connection = queue.connection

    def drain(self) -> list[str]:
        observed: list[str] = []
        while True:
            popped = Queue.lpop([self.queue.key], None, connection=self.connection)
            if popped is None:
                break
            _, raw_job_id = popped
            job_id = as_text(raw_job_id)
            job = Job.fetch(job_id, connection=self.connection)
            result = job.perform()
            observed.append(str(result))
            print(f'  business consumer saw {job_id}: {result}')
        return observed


def main() -> int:
    clock = ControlledClock(EXACT_AT)
    connection = fakeredis.FakeRedis()
    queue = Queue(QUEUE_NAME, connection=connection)
    registry = ScheduledJobRegistry(queue=queue)
    connection.delete(BUSINESS_SEEN_KEY)
    connection.sadd(Queue.redis_queues_keys, queue.key)

    print('RQ mixed-precision delayed-queue migration demo')
    print(f'Controlled clock starts at {clock.moment.isoformat()}')
    print(f'Fixed boundary C = {EXACT_DEADLINE:.6f} ({EXACT_AT.isoformat()})')
    print(f'Later boundary D = {LATER_DEADLINE:.6f} ({LATER_AT.isoformat()})')

    print('\nPreparing one legacy integer-score reservation...')
    legacy_job = queue.create_job(
        record_business_sighting,
        args=(LEGACY_LABEL,),
        job_id=LEGACY_ID,
        status=JobStatus.SCHEDULED,
    )
    legacy_job.save()
    connection.zadd(registry.key, {LEGACY_ID: int(WHOLE_SECOND_SCORE)})

    print('Preparing two microsecond reservations in the same second...')
    queue.enqueue_at(EXACT_AT, record_business_sighting, EXACT_LABEL, job_id=EXACT_ID)
    queue.enqueue_at(LATER_AT, record_business_sighting, LATER_LABEL, job_id=LATER_ID)

    initial_rows = show_scheduled_set(registry)
    check(
        [row['job_id'] for row in initial_rows] == [LEGACY_ID, EXACT_ID, LATER_ID],
        'Redis score ordering is legacy second, exact subsecond, later subsecond',
    )
    check(bool(initial_rows[0]['score'].is_integer()), 'legacy item retains an integer score')
    check(registry.get_scheduled_time(LEGACY_ID) == ANCHOR, 'legacy reservation rereads to the whole second')
    check(registry.get_scheduled_time(EXACT_ID) == EXACT_AT, 'exact subsecond reservation preserves microseconds')
    check(registry.get_scheduled_time(LATER_ID) == LATER_AT, 'later subsecond reservation preserves microseconds')

    print('\n== Stage 1: paged reads without advancing the boundary ==')
    deadline = clock.timestamp()
    first_page = read_due_page(registry, deadline, page_size=1, page=0)
    second_page = read_due_page(registry, deadline, page_size=1, page=1)
    print(f'First page  (limit=1, offset=0): {first_page}')
    print(f'Next page   (limit=1, offset=1): {second_page}')
    check(first_page == [LEGACY_ID], 'first one-item page returns the earliest legacy item')
    check(second_page == [EXACT_ID], 'next page at the same deadline returns the exact-boundary subsecond item')
    check(
        read_due_page(registry, deadline, page_size=10) == [LEGACY_ID, EXACT_ID],
        'the slightly later subsecond item is excluded from boundary C',
    )

    print('\n== Stage 2: first promotion fails after the registration is visible ==')
    legacy_to_retry = Job.fetch(LEGACY_ID, connection=connection)
    enqueue_calls = 0

    def failing_enqueue(self, job, pipeline=None, at_front=False, unique=False):
        nonlocal enqueue_calls
        enqueue_calls += 1
        visible_score = connection.zscore(registry.key, LEGACY_ID)
        print(f'  {FIRST_PROMOTER} calls RQ enqueue; scheduled score is visible: {visible_score}')
        raise RuntimeError('simulated enqueue failure during migration promotion')

    with patch.object(Queue, '_enqueue_job', failing_enqueue):
        first_outcome = promote_due_job(
            registry,
            legacy_to_retry,
            queue,
            deadline=deadline,
        )
    print(f'  First promotion result: {first_outcome.status.value}; error={first_outcome.error!r}')
    check(enqueue_calls == 1, 'the failing enqueue path was attempted once')
    check(first_outcome.status is PromotionStatus.FAILED, 'failure is returned as a retryable outcome')
    check(connection.zscore(registry.key, LEGACY_ID) == WHOLE_SECOND_SCORE, 'failed item remains in the scheduled set')
    check(show_queue(queue, 'Queue after failed first promotion') == [], 'failed promotion adds no queue entry')

    print('\n== Stage 3: another scheduler continues with the same deadline ==')
    second_promoter = DemoPromoter(SECOND_PROMOTER, registry, queue)
    second_batch = second_promoter.promote(deadline, chunk_size=10)
    check(
        second_batch.promoted_job_ids == [LEGACY_ID, EXACT_ID],
        'second scheduler claims failed legacy and exact item in order',
    )
    check(second_batch.failed_outcomes == [], 'second scheduler has no failures')
    check(
        show_queue(queue, 'Queue after same-deadline recovery') == [LEGACY_ID, EXACT_ID],
        'actual queue order matches scheduled score order',
    )
    remaining = show_scheduled_set(registry)
    check([row['job_id'] for row in remaining] == [LATER_ID], 'only the later subsecond item remains at boundary C')

    print('\n== Stage 4: advance the controlled clock past the later boundary ==')
    clock.advance(microseconds=250_000)
    later_deadline = clock.timestamp()
    print(f'Clock now {clock.moment.isoformat()} -> deadline {later_deadline:.6f}')
    later_page = read_due_page(registry, later_deadline, page_size=1)
    print(f'Next-round one-item page: {later_page}')
    check(later_page == [LATER_ID], 'the later item becomes due only after its boundary is crossed')
    later_batch = DemoPromoter(FIRST_PROMOTER, registry, queue).promote(later_deadline)
    check(later_batch.promoted_job_ids == [LATER_ID], 'later item is promoted in the next round')
    check(show_scheduled_set(registry) == [], 'scheduled set is empty after the final round')
    final_queue_ids = show_queue(queue, 'Final actual queue order')
    check(
        final_queue_ids == [LEGACY_ID, EXACT_ID, LATER_ID],
        'queue contains each promoted job exactly once and in time order',
    )

    print('\n== Stage 5: business side consumes the queue ==')
    consumer = BusinessConsumer(queue)
    consumed_labels = consumer.drain()
    business_seen = show_business_seen(connection)
    check(consumed_labels == [LEGACY_LABEL, EXACT_LABEL, LATER_LABEL], 'business worker sees jobs in queue order')
    check(business_seen == [LEGACY_LABEL, EXACT_LABEL, LATER_LABEL], 'business-side Redis records match consumed order')
    check(connection.lrange(queue.key, 0, -1) == [], 'business consumer drained every queue entry')

    print('\nDemo completed successfully.')
    print('Convention: one inclusive float deadline per round; microsecond scores;')
    print('offset pages preserve Redis tie order; claim/enqueue/remove is transactional;')
    print('failed members remain for another scheduler using the same deadline.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
