"""Tests for the stale-reference cleanup budget in ``Queue.dequeue_any``.

These tests run against a controllable fakeredis connection. A small wrapper
around ``FakeRedis`` lets a test inject another worker's actions at precise
moments (between the head read and the fetch of its job hash) and turn a queue
read into an error, without any real threading or wall-clock waiting.
"""

from __future__ import annotations

import unittest

import fakeredis

from rq import Queue
from rq.exceptions import DequeueTimeout, StaleJobCleanupLimit
from rq.job import Job
from rq.utils import as_text
from tests.fixtures import say_hello


class ControlledRedis:
    """Redis proxy that supports scripted ``lpop`` side effects and instant
    ``blpop`` timeouts.

    ``lpop_errors`` maps a queue key to the number of times its read must raise
    instead of returning a value. ``fetch_scripts`` maps a job id to callables
    that run while that job's fetch is in flight (after the head was popped),
    which is where another worker's claim can be interleaved.

    ``simulated_time`` is advanced by the blocking ``blpop`` so the "wait" costs
    no real time while still being observable by the test.
    """

    def __init__(self):
        self._redis = fakeredis.FakeRedis()
        self.lpop_errors: dict[str, int] = {}
        self.lpop_calls: list[str] = []
        self.blpop_calls: list[tuple] = []
        self.simulated_time = 0.0
        # Scripts run once, keyed by the job id whose fetch triggers them.
        self.fetch_scripts: dict[str, list] = {}

    def __getattr__(self, name):
        return getattr(self._redis, name)

    def lpop(self, key, *args, **kwargs):
        key = as_text(key)
        self.lpop_calls.append(key)
        remaining = self.lpop_errors.get(key, 0)
        if remaining:
            self.lpop_errors[key] = remaining - 1
            raise ConnectionRefusedError(f'scripted read failure on {key}')
        return self._redis.lpop(key, *args, **kwargs)

    def blpop(self, keys, timeout=0):
        self.blpop_calls.append((tuple(as_text(k) for k in keys), timeout))
        self.simulated_time += float(timeout or 0)
        return self._redis.blpop(keys, timeout)

    def run_fetch_scripts(self, job_id):
        scripts = self.fetch_scripts.get(job_id)
        if scripts:
            scripts.pop(0)()


class DequeueBudgetTestCase(unittest.TestCase):
    def setUp(self):
        self.connection = ControlledRedis()
        self.primary = Queue('primary', connection=self.connection)
        self.secondary = Queue('secondary', connection=self.connection)

    def _stale_ids(self, queue, count):
        """Push job IDs that have no backing job hash (expired references)."""
        ids = [f'stale-{queue.name}-{index}' for index in range(count)]
        for job_id in ids:
            queue.push_job_id(job_id)
        return ids

    def _queue_ids(self, queue):
        return [as_text(value) for value in self.connection.lrange(queue.key, 0, -1)]

    # ------------------------------------------------------------------ legacy
    def test_legacy_mode_ignores_budget_and_keeps_return_contract(self):
        """Without dequeue_budget, stale refs are dropped without limit and the
        classic (job, queue) / None return values are preserved."""
        stale_ids = self._stale_ids(self.primary, 3)
        valid_job = self.primary.enqueue(say_hello)

        job, queue = Queue.dequeue_any([self.primary, self.secondary], None, connection=self.connection)
        self.assertEqual(job.id, valid_job.id)
        self.assertEqual(queue, self.primary)
        self.assertEqual(self._queue_ids(self.primary), [])
        self.assertNotIn(stale_ids[0], self._queue_ids(self.primary))

        # All-empty still returns None (no budget exception ever raised).
        self.assertIsNone(
            Queue.dequeue_any([self.primary, self.secondary], None, connection=self.connection, dequeue_budget=5)
        )

    def test_legacy_blocking_timeout_semantics_unchanged(self):
        """Blocking waits keep raising DequeueTimeout and cost no budget."""
        with self.assertRaises(DequeueTimeout):
            Queue.dequeue_any(
                [self.primary, self.secondary], 1, connection=self.connection, dequeue_budget=2
            )
        self.assertEqual(self.connection.simulated_time, 1.0)
        self.assertEqual(self.connection.blpop_calls, [((self.primary.key, self.secondary.key), 1)])

    # --------------------------------------------------------------- the story
    def test_budget_limits_cleanup_and_continuation_with_interleaved_worker(self):
        """Two stale refs + a valid job on primary, one valid job on secondary.

        First call may clean one reference and must report the source and the
        exact removal count. Continuation on the same connection then faces
        another worker whose action is inserted after the head is read but
        before its job hash is checked: it claims the valid primary job. The
        loop then re-checks primary, finds it empty and only then moves on;
        while primary still held work the budget blocked any fall-through, so
        the secondary queue can never mask priority work.
        """
        original_fetch = Job.fetch.__func__
        stale_primary = self._stale_ids(self.primary, 2)
        primary_job = self.primary.enqueue(say_hello, 'primary')
        secondary_job = self.secondary.enqueue(say_hello, 'secondary')
        other_worker_seen: list[str] = []

        def fetch_with_other_worker(cls, job_id, connection=None, serializer=None):
            connection.run_fetch_scripts(job_id)
            return original_fetch(cls, job_id, connection=connection, serializer=serializer)

        # --- first call: budget of one -------------------------------
        with self.assertRaises(StaleJobCleanupLimit) as ctx:
            Queue.dequeue_any(
                [self.primary, self.secondary],
                None,
                connection=self.connection,
                dequeue_budget=1,
            )
        self.assertEqual(ctx.exception.removed, 1)
        self.assertEqual(ctx.exception.queue_key, self.primary.key)
        # Exactly one stale reference is gone; the rest of primary is untouched
        # and the secondary queue was never consulted.
        self.assertEqual(self._queue_ids(self.primary), [stale_primary[1], primary_job.id])
        self.assertEqual(self._queue_ids(self.secondary), [secondary_job.id])

        # --- continuation: interleave another worker ----------------
        # The head is stale_primary[1]; while its fetch is in flight (after the
        # head read, before the missing hash settles the verdict) the other
        # worker claims the only remaining record, the valid primary job.
        def other_worker_claims_primary_job():
            other_worker_seen.append(primary_job.id)
            claimed = self.connection._redis.lpop(self.primary.key)
            self.assertEqual(as_text(claimed), primary_job.id)

        self.connection.fetch_scripts[stale_primary[1]] = [other_worker_claims_primary_job]

        # Relaxed budget (2) for the continuation: the stale head is confirmed
        # bad (one slot spent). After the other worker's claim, the repeated
        # lpop finds an empty primary without spending another slot; only then
        # does normal priority order lead the call to the secondary job. While
        # primary still held work the budget blocked any such fall-through.
        Job.fetch = classmethod(fetch_with_other_worker)
        try:
            result = Queue.dequeue_any(
                [self.primary, self.secondary],
                None,
                connection=self.connection,
                dequeue_budget=2,
            )
        finally:
            Job.fetch = classmethod(original_fetch)
        # Empty primary after the interleaved claim reads as "no work", not as
        # another cleanup, so nothing extra is billed before secondary is read.
        job, queue = result
        self.assertEqual(job.id, secondary_job.id)
        self.assertEqual(queue, self.secondary)
        self.assertEqual(other_worker_seen, [primary_job.id])
        self.assertEqual(self._queue_ids(self.primary), [])
        # The secondary job is only reached once primary is empty; while
        # primary still held work the budget exception blocked any fall-through.
        self.assertEqual(self._queue_ids(self.secondary), [])
        # Reads this call: our stale-head pop, the other worker's claim (same
        # connection wrapper), our empty re-check on primary and then the
        # secondary queue once primary is confirmed empty.
        self.assertEqual(
            self.connection.lpop_calls,
            [self.primary.key, self.primary.key, self.primary.key, self.secondary.key],
        )

    def test_exhausted_budget_does_not_fall_through_to_secondary_queue(self):
        """When the budget is spent on primary, a ready secondary job must not
        be returned as if primary had no work."""
        self._stale_ids(self.primary, 1)
        secondary_job = self.secondary.enqueue(say_hello, 'secondary')

        with self.assertRaises(StaleJobCleanupLimit) as ctx:
            Queue.dequeue_any(
                [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
            )
        self.assertEqual(ctx.exception.removed, 1)
        self.assertEqual(self._queue_ids(self.primary), [])
        self.assertEqual(self._queue_ids(self.secondary), [secondary_job.id])

    def test_no_stale_references_budget_does_not_change_order(self):
        """With clean queues the budget is invisible and priority order holds."""
        primary_job = self.primary.enqueue(say_hello, 'primary')
        secondary_job = self.secondary.enqueue(say_hello, 'secondary')

        job, queue = Queue.dequeue_any(
            [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
        )
        self.assertEqual((job.id, queue.name), (primary_job.id, 'primary'))

        job, queue = Queue.dequeue_any(
            [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
        )
        self.assertEqual((job.id, queue.name), (secondary_job.id, 'secondary'))
        self.assertIsNone(
            Queue.dequeue_any(
                [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
            )
        )

    # ----------------------------------------------------------------- variants
    def test_zero_budget_stops_on_first_confirmed_stale_reference(self):
        """Budget 0: the first stale head is already popped when confirmed, and
        the call stops immediately with removed=1 (it cannot scan onward)."""
        stale_ids = self._stale_ids(self.primary, 2)
        primary_job = self.primary.enqueue(say_hello)

        with self.assertRaises(StaleJobCleanupLimit) as ctx:
            Queue.dequeue_any(
                [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=0
            )
        self.assertEqual(ctx.exception.removed, 1)
        self.assertEqual(ctx.exception.queue_key, self.primary.key)
        self.assertEqual(self._queue_ids(self.primary), [stale_ids[1], primary_job.id])

    def test_relaxed_budget_cleans_then_returns_valid_job(self):
        """A budget larger than the stale count cleans everything and then
        returns the valid job in the same call."""
        stale_ids = self._stale_ids(self.primary, 2)
        primary_job = self.primary.enqueue(say_hello)

        job, queue = Queue.dequeue_any(
            [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=5
        )
        self.assertEqual(job.id, primary_job.id)
        self.assertEqual(queue, self.primary)
        self.assertEqual(self._queue_ids(self.primary), [])
        self.assertTrue(all(job_id not in self._queue_ids(self.primary) for job_id in stale_ids))

    def test_read_error_is_not_counted_as_removal(self):
        """A Redis read error propagates and must not spend the budget; nothing
        is reported as removed and the queue contents are preserved."""
        primary_job = self.primary.enqueue(say_hello)
        self.connection.lpop_errors[self.primary.key] = 1

        with self.assertRaises(ConnectionRefusedError):
            Queue.dequeue_any(
                [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
            )
        self.assertEqual(self._queue_ids(self.primary), [primary_job.id])
        # A retry after the transient error dequeues normally, budget intact.
        job, queue = Queue.dequeue_any(
            [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
        )
        self.assertEqual(job.id, primary_job.id)
        self.assertEqual(queue, self.primary)

    def test_fetch_error_is_not_counted_as_removal(self):
        """An error while rebuilding/fetching the job (other than
        NoSuchJobError) propagates and does not count as a stale cleanup."""
        primary_job = self.primary.enqueue(say_hello)
        secondary_job = self.secondary.enqueue(say_hello, 'secondary')
        original_fetch = Queue._fetch_dequeued_job.__func__
        calls = {'count': 0}

        def flaky_fetch(cls, connection, queue_key, job_id, **kwargs):
            calls['count'] += 1
            if calls['count'] == 1:
                error = RuntimeError('scripted fetch failure')
                error.job_id = job_id
                error.queue = queue_key
                raise error
            return original_fetch(cls, connection, queue_key, job_id, **kwargs)

        Queue._fetch_dequeued_job = classmethod(flaky_fetch)
        try:
            with self.assertRaises(RuntimeError):
                Queue.dequeue_any(
                    [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
                )
            # The popped reference stays accounted for by Redis semantics but no
            # StaleJobCleanupLimit was raised; secondary was never reached.
            self.assertEqual(self._queue_ids(self.secondary), [secondary_job.id])

            job, queue = Queue.dequeue_any(
                [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
            )
            self.assertEqual(job.id, secondary_job.id)
            self.assertEqual(queue, self.secondary)
        finally:
            Queue._fetch_dequeued_job = classmethod(original_fetch)

    def test_blocking_wait_after_cleanup_keeps_budget_unspent(self):
        """A blocking wait that times out before any element is popped does not
        count against the budget; a later stale reference still gets the full
        quota."""
        with self.assertRaises(DequeueTimeout):
            Queue.dequeue_any(
                [self.primary, self.secondary], 1, connection=self.connection, dequeue_budget=1
            )

        stale_ids = self._stale_ids(self.primary, 1)
        with self.assertRaises(StaleJobCleanupLimit) as ctx:
            Queue.dequeue_any(
                [self.primary, self.secondary], None, connection=self.connection, dequeue_budget=1
            )
        self.assertEqual(ctx.exception.removed, 1)
        self.assertEqual(self._queue_ids(self.primary), [])
        self.assertNotIn(stale_ids[0], self._queue_ids(self.primary))


if __name__ == '__main__':
    unittest.main()
