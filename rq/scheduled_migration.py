"""Deterministic conventions for migrating RQ's scheduled sorted set.

The migration window can contain two score encodings at the same time:

* legacy workers write integer Unix seconds through
  ``calendar.timegm(datetime.utctimetuple())``;
* new producers write UTC float seconds with microsecond precision.

Redis sorted sets order by score first and by member bytes for equal scores.
The rules in this module keep that ordering stable while allowing several
promoters (a Worker scheduler and an application-triggered promotion, for
example) to share one fixed read boundary.

A round captures ``deadline`` once. Every page and every promotion check in
that round uses that same inclusive boundary; advancing the clock never adds
new entries to the already selected round.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from redis.exceptions import WatchError

from .job import Job
from .utils import current_timestamp_with_microseconds

if TYPE_CHECKING:
    from .queue import Queue
    from .registry import ScheduledJobRegistry


logger = logging.getLogger('rq.scheduled_migration')


class PromotionStatus(str, Enum):
    """Result of attempting to move one scheduled job into a queue."""

    PROMOTED = 'promoted'
    ALREADY_CLAIMED = 'already_claimed'
    NOT_DUE = 'not_due'
    CONTENTED = 'contented'
    STALE_MEMBER = 'stale_member'
    RATE_LIMITED = 'rate_limited'
    FAILED = 'failed'


@dataclass(frozen=True)
class PromotionOutcome:
    """The outcome of one scheduled-job promotion attempt."""

    job_id: str
    status: PromotionStatus
    error: Exception | None = None

    @property
    def moved_to_queue(self) -> bool:
        return self.status in {PromotionStatus.PROMOTED, PromotionStatus.RATE_LIMITED}


@dataclass
class PromotionBatch:
    """All per-job outcomes from one fixed-deadline promotion page."""

    deadline: float
    outcomes: list[PromotionOutcome] = field(default_factory=list)

    @property
    def promoted_job_ids(self) -> list[str]:
        return [outcome.job_id for outcome in self.outcomes if outcome.moved_to_queue]

    @property
    def failed_outcomes(self) -> list[PromotionOutcome]:
        return [outcome for outcome in self.outcomes if outcome.status is PromotionStatus.FAILED]


def freeze_deadline(deadline: float | None = None) -> float:
    """Returns the inclusive boundary for a scheduling round.

    Pass an explicit value in tests and demonstrations with a controlled
    clock. Production callers can omit it to capture the current high-resolution
    UTC timestamp once.
    """
    return float(deadline if deadline is not None else current_timestamp_with_microseconds())


def read_due_page(
    registry: ScheduledJobRegistry,
    deadline: float,
    page_size: int = 1000,
    page: int = 0,
) -> list[str]:
    """Reads one zero-based page of due job IDs at a fixed deadline.

    Pages use Redis' native score/member ordering: ascending score, then
    lexicographic job ID for equal scores. The deadline is inclusive and must
    not change while paging through one migration round.
    """
    if page < 0:
        raise ValueError('page must be non-negative')
    return registry.get_jobs_to_schedule(deadline, chunk_size=page_size, offset=page * page_size)


def iter_due_pages(
    registry: ScheduledJobRegistry,
    deadline: float,
    page_size: int = 1000,
) -> Iterator[list[str]]:
    """Yields all pages visible at one fixed deadline without sleeping."""
    page = 0
    while True:
        job_ids = read_due_page(registry, deadline, page_size=page_size, page=page)
        if not job_ids:
            break
        yield job_ids
        if len(job_ids) < page_size:
            break
        page += 1


def promote_due_job(
    registry: ScheduledJobRegistry,
    job: Job,
    queue: Queue,
    *,
    deadline: float | None = None,
    at_front: bool | None = None,
) -> PromotionOutcome:
    """Atomically claims and enqueues one normal scheduled job.

    The WATCH/MULTI transaction rechecks the sorted-set membership and the
    fixed deadline, then appends RQ's normal queue enqueue commands and the
    registry removal. If another promoter wins the claim first, Redis raises
    ``WatchError`` and this call reports ``CONTENTED`` without pushing a second
    queue entry. A failed enqueue/transaction leaves the scheduled member in
    place, so another scheduler can retry with the same deadline.
    """
    job_id = job.id
    boundary = freeze_deadline(deadline)
    should_enqueue_at_front = job.should_enqueue_at_front() if at_front is None else at_front

    try:
        with queue.connection.pipeline() as pipeline:
            pipeline.watch(registry.key)
            current_score = pipeline.zscore(registry.key, job_id)

            if current_score is None:
                pipeline.unwatch()
                return PromotionOutcome(job_id, PromotionStatus.ALREADY_CLAIMED)
            if float(current_score) > boundary:
                pipeline.unwatch()
                return PromotionOutcome(job_id, PromotionStatus.NOT_DUE)

            pipeline.multi()
            queue._enqueue_job(job, pipeline=pipeline, at_front=should_enqueue_at_front)
            registry.remove(job_id, pipeline=pipeline)
            pipeline.execute()
    except WatchError:
        logger.info('Scheduled job %s was claimed by another promoter', job_id)
        return PromotionOutcome(job_id, PromotionStatus.CONTENTED)
    except Exception as exc:  # noqa: BLE001 - failed claims remain retryable
        logger.exception('Failed to promote scheduled job %s; leaving it in the registry', job_id)
        return PromotionOutcome(job_id, PromotionStatus.FAILED, error=exc)

    return PromotionOutcome(job_id, PromotionStatus.PROMOTED)


def promote_rate_limited_due_job(
    registry: ScheduledJobRegistry,
    job: Job,
    queue: Queue,
    *,
    at_front: bool | None = None,
) -> PromotionOutcome:
    """Moves a rate-limited scheduled job through RQ's rate-limit path."""
    job_id = job.id
    should_enqueue_at_front = job.should_enqueue_at_front() if at_front is None else at_front
    try:
        with registry.connection.pipeline() as pipeline:
            registry.remove(job_id, pipeline=pipeline)
            queue._enqueue_rate_limited_job(
                job, pipeline=pipeline, at_front=should_enqueue_at_front
            )
            pipeline.execute()
    except Exception as exc:  # noqa: BLE001 - failed claims remain retryable
        logger.exception('Failed to promote rate-limited scheduled job %s', job_id)
        return PromotionOutcome(job_id, PromotionStatus.FAILED, error=exc)
    return PromotionOutcome(job_id, PromotionStatus.RATE_LIMITED)


def promote_due_jobs(
    registry: ScheduledJobRegistry,
    queue: Queue,
    *,
    deadline: float | None = None,
    chunk_size: int = 1000,
    job_class: type[Job] | None = None,
) -> PromotionBatch:
    """Promotes one due page using a single fixed deadline.

    This is the shared convention for Worker scheduler polling and explicit
    application-triggered promotion. Only the first ``chunk_size`` IDs at or
    below ``deadline`` are read; callers can start another round after the
    clock advances or after processing the page.
    """
    boundary = freeze_deadline(deadline)
    job_ids = registry.get_jobs_to_schedule(boundary, chunk_size=chunk_size)
    batch = PromotionBatch(deadline=boundary)
    if not job_ids:
        return batch

    resolved_job_class = job_class or registry.job_class
    jobs = resolved_job_class.fetch_many(
        job_ids, connection=registry.connection, serializer=registry.serializer
    )

    for job_id, job in zip(job_ids, jobs, strict=True):
        if job is None:
            registry.connection.zrem(registry.key, job_id)
            batch.outcomes.append(PromotionOutcome(job_id, PromotionStatus.STALE_MEMBER))
            continue

        if job.has_rate_limit:
            outcome = promote_rate_limited_due_job(registry, job, queue)
        else:
            outcome = promote_due_job(registry, job, queue, deadline=boundary)
        batch.outcomes.append(outcome)

    return batch


def describe_scheduled_set(registry: ScheduledJobRegistry) -> list[dict[str, Any]]:
    """Returns the raw sorted-set contents in Redis score/member order."""
    entries = registry.connection.zrange(registry.key, 0, -1, withscores=True)
    return [
        {'job_id': member.decode('utf-8') if isinstance(member, bytes) else member, 'score': float(score)}
        for member, score in entries
    ]
