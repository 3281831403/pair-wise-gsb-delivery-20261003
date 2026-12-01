"""Concurrency tests for ``ReadyJobRegistry.cleanup()``.

These tests run entirely against a local Redis double (``fakeredis``) so they need
no running Redis server. Two client connections share one ``FakeServer``: the
worker running the scan and a second client acting as a producer / another worker.

Interleavings are injected deterministically at the claim-check cut
(``Pipeline.zscore``), never with sleeps. A deterministic job id is always
re-registered with the *same* sorted-set score, so the assertions do not rely on a
score (visibility-time) change to tell registry generations apart.

The three numbers asserted throughout mean:
  - cleanup return / count: the jobs this scan actually enqueued onto the queue;
  - the ready index (``rq:ready:<queue>``): registrations still awaiting a later
    scan, including new generations a stale scan was not allowed to touch;
  - the queue list: the real enqueue result, where each id must appear at most once.
"""

from unittest import TestCase
from unittest import mock

import pytest

import fakeredis
from redis.client import Pipeline

from rq.job import Job, JobStatus
from rq.queue import Queue
from rq.registry import clean_registries
from tests.fixtures import say_hello

pytest.importorskip('fakeredis')

# Fixed visibility time reused across generations: the new registration must not be
# distinguished from the old one by a different score.
SCORE = 1_700_000_000.0


class ReadyRegistryConcurrencyTestCase(TestCase):
    """Cases on a shared in-process Redis double (no external Redis required)."""

    def setUp(self):
        self.server = fakeredis.FakeServer()
        # The worker that runs the cleanup scan.
        self.connection = fakeredis.FakeRedis(server=self.server)
        # A separate client: a producer and/or a second worker at the same cut.
        self.other = fakeredis.FakeRedis(server=self.server)
        self.queue = Queue(connection=self.connection)
        self.registry = self.queue.ready_job_registry
        self.ready_key = self.registry.key

    def tearDown(self):
        self.connection.close()
        self.other.close()

    def _create_ready_job(self, job_id: str) -> Job:
        job = Job.create(
            say_hello, id=job_id, connection=self.connection, origin=self.queue.name,
            status=JobStatus.READY_TO_ENQUEUE,
        )
        job.save()
        return job

    def _hook_claim_check(self, callbacks):
        """Run ``callbacks[member](pipe)`` once, inside this worker's claim check.

        Only pipelines owned by the scanning connection are intercepted, so nested
        pipelines opened by the second client inside a callback are left alone.
        """
        original_zscore = Pipeline.zscore

        def intercepted_zscore(pipe, name, member):
            value = original_zscore(pipe, name, member)
            if (
                pipe.connection_pool is self.connection.connection_pool
                and name == self.ready_key
                and value is not None
                and member in callbacks
                and not getattr(pipe, f'_fired_{member}', False)
            ):
                setattr(pipe, f'_fired_{member}', True)
                callbacks[member](pipe)
            return value

        return mock.patch('redis.client.Pipeline.zscore', intercepted_zscore)

    def test_stale_scan_preserves_reregistered_x_and_concedes_z_once(self):
        """First scan sees x missing, y missing and z executable.

        Before the scan commits: the producer overwrites x's registration (same
        score, no job hash yet) and another worker drains z through the normal
        ``enqueue_jobs`` entry point. The stale scan may remove y, must leave the
        new x for a later check, and must never enqueue z a second time — including
        across a second scan.
        """
        self.connection.zadd(
            self.ready_key, {'x': SCORE, 'y': SCORE + 1, 'z': SCORE + 2}
        )
        # x and y are dangling entries: their job hashes no longer exist.
        self._create_ready_job('z')

        def overwrite_x(_pipe):
            self.other.zrem(self.ready_key, 'x')
            self.other.zadd(self.ready_key, {'x': SCORE})

        def other_worker_claims_z(_pipe):
            claimed = Queue(connection=self.other).ready_job_registry.enqueue_jobs(['z'])
            # The competing worker owns the single enqueue.
            assert [job.id for job in claimed] == ['z']

        with self._hook_claim_check({'x': overwrite_x, 'z': other_worker_claims_z}):
            first = self.registry.cleanup()

        # Cleanup enqueued nothing itself: z was conceded, x/y are not enqueueable.
        assert [job.id for job in first] == []
        # y was genuinely expired and is gone; the new x registration survives.
        assert self.connection.zscore(self.ready_key, 'y') is None
        assert self.connection.zscore(self.ready_key, 'x') == SCORE
        # z left the ready index and reached the queue exactly once.
        assert self.connection.zscore(self.ready_key, 'z') is None
        assert self.connection.lrange(self.queue.key, 0, -1).count(b'z') == 1

        # A second scan still cannot touch x (the producer keeps re-registering at
        # the same score) and cannot duplicate z.
        with self._hook_claim_check({'x': overwrite_x}):
            second = self.registry.cleanup()

        assert [job.id for job in second] == []
        assert self.connection.zscore(self.ready_key, 'x') == SCORE
        assert self.connection.lrange(self.queue.key, 0, -1).count(b'z') == 1

        # Once the new generation materializes as a READY_TO_ENQUEUE job and the
        # producer stops contending, a later check enqueues x exactly once.
        self._create_ready_job('x')
        third = self.registry.cleanup()
        assert [job.id for job in third] == ['x']
        assert self.connection.zcard(self.ready_key) == 0
        queue_ids = self.connection.lrange(self.queue.key, 0, -1)
        assert queue_ids.count(b'x') == 1
        assert queue_ids.count(b'z') == 1
        assert Job.fetch('x', connection=self.connection).get_status() == JobStatus.QUEUED

    def test_reused_id_survives_delete_and_reregister_with_identical_score(self):
        """Deleting the old generation and reusing x mid-scan keeps the new entry.

        The old job hash exists when the batch is read; between read and commit it is
        deleted and the id is re-registered with the identical score. The stale scan
        must not enqueue or remove the new generation, while an unchanged healthy
        item in the same batch is enqueued normally.
        """
        old_generation = self._create_ready_job('x')
        self.connection.zadd(self.ready_key, {'x': SCORE})
        no_change = self._create_ready_job('n')
        self.connection.zadd(self.ready_key, {'n': SCORE + 5})

        def replace_generation(_pipe):
            old_generation.delete()
            self.other.zrem(self.ready_key, 'x')
            self.other.zadd(self.ready_key, {'x': SCORE})

        with self._hook_claim_check({'x': replace_generation}):
            enqueued = self.registry.cleanup()

        # Only the unchanged item is enqueued; x is reserved for a later check.
        assert sorted(job.id for job in enqueued) == ['n']
        assert self.connection.zscore(self.ready_key, 'x') == SCORE
        queue_ids = self.connection.lrange(self.queue.key, 0, -1)
        assert queue_ids.count(b'n') == 1
        assert queue_ids.count(b'x') == 0

        # The next generation appears and is enqueued exactly once; n is not duplicated.
        self._create_ready_job('x')
        again = self.registry.cleanup()
        assert sorted(job.id for job in again) == ['x']
        assert self.connection.zcard(self.ready_key) == 0
        queue_ids = self.connection.lrange(self.queue.key, 0, -1)
        assert queue_ids == [b'n', b'x']
        assert Job.fetch('x', connection=self.connection).get_status() == JobStatus.QUEUED

    def test_uncontended_stale_entries_are_removed(self):
        """Without contention, a missing job hash and a wrong status are dropped."""
        # Dangling entry: job hash never created.
        self.connection.zadd(self.ready_key, {'missing': SCORE})
        # Wrong status: registry says ready, the job says canceled.
        stale = self._create_ready_job('stale')
        stale.set_status(JobStatus.CANCELED)
        self.connection.zadd(self.ready_key, {'stale': SCORE + 1})

        enqueued = self.registry.cleanup()

        assert enqueued == []
        assert self.connection.zcard(self.ready_key) == 0
        assert self.connection.lrange(self.queue.key, 0, -1) == []

    def test_worker_maintenance_entry_point_recovers_ready_job(self):
        """The normal worker maintenance path (clean_registries) drains the registry."""
        job = self.queue.enqueue(say_hello)
        self.queue.remove(job)
        job.set_status(JobStatus.READY_TO_ENQUEUE)
        self.registry.add(job)

        clean_registries(self.queue)

        assert self.connection.zcard(self.ready_key) == 0
        assert self.queue.get_job_ids() == [job.id]
        assert Job.fetch(job.id, connection=self.connection).get_status() == JobStatus.QUEUED

    def test_normal_dependent_drain_preserves_enqueue_order(self):
        """The regular dependent entry point still enqueues in dependency order."""
        parent = self.queue.enqueue(say_hello)
        first = Job.create(
            say_hello, id='dep_first', depends_on=parent,
            connection=self.connection, origin=self.queue.name,
        )
        second = Job.create(
            say_hello, id='dep_second', depends_on=parent,
            connection=self.connection, origin=self.queue.name,
        )
        for dependent in (first, second):
            dependent.register_dependency()
            dependent.save()
            dependent.set_status(JobStatus.DEFERRED)
            self.queue.deferred_job_registry.add(dependent)

        ready_by_queue = self.queue.enqueue_dependents(parent)

        # Both dependents are drained through ReadyJobRegistry.enqueue_jobs.
        assert set(ready_by_queue[self.queue.name]) == {'dep_first', 'dep_second'}
        assert self.connection.zcard(self.ready_key) == 0
        queue_ids = self.queue.get_job_ids()
        assert queue_ids[0] == parent.id
        assert set(queue_ids[1:]) == {'dep_first', 'dep_second'}
        for dependent_id in ('dep_first', 'dep_second'):
            status = Job.fetch(dependent_id, connection=self.connection).get_status()
            assert status == JobStatus.QUEUED
