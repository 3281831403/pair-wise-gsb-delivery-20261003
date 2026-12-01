"""Deterministic acceptance tests for generation-fenced FailedJobRegistry requeue."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fakeredis import FakeRedis
from redis.client import Pipeline

from rq import Queue
from rq.exceptions import InvalidJobOperation, NoSuchJobError
from rq.job import Job, JobStatus
from rq.registry import FailedJobRegistry, RequeueStatus
from rq.results import Result
from rq.serializers import JSONSerializer

FIXED_TTL = 10_000_000
GEN_1_MARKER = 'FIXED-FAILURE-GENERATION-1'
GEN_2_MARKER = 'FIXED-FAILURE-GENERATION-2'


@pytest.fixture
def connection():
    redis = FakeRedis()
    yield redis
    redis.close()


def _queue(connection, name: str = 'jobs', serializer=None) -> Queue:
    return Queue(name, connection=connection, serializer=serializer)


def _register_failure(connection, queue: Queue, job_id: str, marker: str) -> int:
    job = Job.fetch(job_id, connection=connection)
    job.set_status(JobStatus.FAILED)
    registry = FailedJobRegistry(queue=queue)
    registry.add(job, ttl=FIXED_TTL, exc_string=marker)
    Result.create_failure(job, FIXED_TTL, exc_string=marker)
    return registry.get_failure_generation(job_id)  # type: ignore[return-value]


def _latest_exc(connection, job_id: str) -> str | None:
    result = Result.fetch_latest(Job.fetch(job_id, connection=connection))
    return result.exc_string if result is not None else None


def _commit_then_lose_ack_wrapper(fired: dict):
    original_execute = Pipeline.execute

    def execute(self, *args, **kwargs):
        stack = list(self.command_stack)
        command_names = [entry[0][0] for entry in stack]
        is_handoff_commit = any(name in ('LPUSH', 'RPUSH') for name in command_names) and 'ZREM' in command_names
        response = original_execute(self, *args, **kwargs)
        if is_handoff_commit and not fired['lost']:
            fired['lost'] = True
            raise ConnectionError('client lost acknowledgement after commit')
        return response

    return execute


class TestRequeueAcceptance:
    def test_enqueue_failing_before_commit_changes_nothing(self, connection):
        queue = _queue(connection)
        job = queue.enqueue(len, [1], job_id='x')
        queue.remove('x')
        job.set_status(JobStatus.FAILED)
        registry = FailedJobRegistry(queue=queue)

        generation = _register_failure(connection, queue, 'x', GEN_1_MARKER)
        assert generation == 1
        score_before = connection.zscore(registry.key, 'x')

        with patch.object(Queue, '_enqueue_job', side_effect=ConnectionError('enqueue fixture')) as enqueue:
            with pytest.raises(ConnectionError, match='enqueue fixture'):
                registry.requeue('x')
            assert enqueue.call_count == 1

        assert connection.zscore(registry.key, 'x') == score_before
        assert registry.get_failure_generation('x') == 1
        assert _latest_exc(connection, 'x') == GEN_1_MARKER
        assert Job.fetch('x', connection=connection).get_status() == JobStatus.FAILED
        assert queue.job_ids == []

        requeued = registry.requeue('x')
        assert requeued.id == 'x'
        assert queue.job_ids == ['x']
        assert queue.job_ids.count('x') == 1
        assert connection.zscore(registry.key, 'x') is None
        assert Job.fetch('x', connection=connection).get_status() == JobStatus.QUEUED

    def test_committed_handoff_lost_ack_retry_is_idempotent(self, connection):
        queue = _queue(connection)
        queue.enqueue(len, [1], job_id='x')
        queue.remove('x')
        registry = FailedJobRegistry(queue=queue)
        generation = _register_failure(connection, queue, 'x', GEN_1_MARKER)

        fired = {'lost': False}
        with patch.object(Pipeline, 'execute', _commit_then_lose_ack_wrapper(fired)):
            with pytest.raises(ConnectionError, match='lost acknowledgement'):
                registry.requeue_with_result('x', expected_generation=generation)

        assert fired['lost'] is True
        assert queue.job_ids == ['x']
        assert connection.lrange(queue.key, 0, -1) == [b'x']
        assert connection.zscore(registry.key, 'x') is None
        assert connection.hget(Job.key_for('x'), registry.requeue_generation_field) == b'1'

        retry = registry.requeue_with_result('x', expected_generation=generation)
        assert retry.status is RequeueStatus.ALREADY_REQUEUED
        assert retry.handed_off is True
        assert retry.generation == generation
        assert retry.job is not None and retry.job.id == 'x'
        assert queue.job_ids == ['x']
        assert connection.lrange(queue.key, 0, -1) == [b'x']

        legacy_retry = registry.requeue('x')
        assert legacy_retry.id == 'x'
        assert queue.job_ids == ['x']

    def test_delayed_early_signal_after_second_generation_keeps_new_failure(self, connection):
        queue = _queue(connection)
        queue.enqueue(len, [1], job_id='x')
        queue.remove('x')
        registry = FailedJobRegistry(queue=queue)

        generation_1 = _register_failure(connection, queue, 'x', GEN_1_MARKER)
        assert generation_1 == 1

        generation_2 = _register_failure(connection, queue, 'x', GEN_2_MARKER)
        assert generation_2 == 2
        score_generation_2 = connection.zscore(registry.key, 'x')
        assert _latest_exc(connection, 'x') == GEN_2_MARKER

        stale = registry.requeue_with_result('x', expected_generation=generation_1)
        assert stale.status is RequeueStatus.STALE_FAILURE
        assert stale.handed_off is False
        assert stale.generation == generation_2

        assert connection.zscore(registry.key, 'x') == score_generation_2
        assert registry.get_failure_generation('x') == generation_2
        assert _latest_exc(connection, 'x') == GEN_2_MARKER
        assert Job.fetch('x', connection=connection).get_status() == JobStatus.FAILED
        assert queue.job_ids == []

        current = registry.requeue_with_result('x', expected_generation=generation_2, at_front=True)
        assert current.status is RequeueStatus.REQUEUED
        assert queue.job_ids == ['x']
        assert connection.zscore(registry.key, 'x') is None

        late_old = registry.requeue_with_result('x', expected_generation=generation_1)
        assert late_old.status is RequeueStatus.STALE_FAILURE
        assert queue.job_ids == ['x']

        retry_current = registry.requeue_with_result('x', expected_generation=generation_2)
        assert retry_current.status is RequeueStatus.ALREADY_REQUEUED
        assert queue.job_ids == ['x']

    def test_integrated_failure_loss_retry_and_second_generation(self, connection):
        queue = _queue(connection)
        queue.enqueue(len, [1], job_id='x')
        queue.remove('x')
        registry = FailedJobRegistry(queue=queue)
        generation_1 = _register_failure(connection, queue, 'x', GEN_1_MARKER)

        with patch.object(Queue, '_enqueue_job', side_effect=ConnectionError('before commit')):
            with pytest.raises(ConnectionError, match='before commit'):
                registry.requeue_with_result('x', expected_generation=generation_1)

        assert registry.get_failure_generation('x') == generation_1
        assert _latest_exc(connection, 'x') == GEN_1_MARKER

        fired = {'lost': False}
        with patch.object(Pipeline, 'execute', _commit_then_lose_ack_wrapper(fired)):
            with pytest.raises(ConnectionError, match='lost acknowledgement'):
                registry.requeue_with_result('x', expected_generation=generation_1)

        assert fired['lost'] is True
        assert queue.job_ids == ['x']

        lost_retry = registry.requeue_with_result('x', expected_generation=generation_1)
        assert lost_retry.status is RequeueStatus.ALREADY_REQUEUED
        assert queue.job_ids == ['x']

        assert connection.lpop(queue.key) == b'x'
        assert queue.job_ids == []

        requeued_job = Job.fetch('x', connection=connection)
        registry.add(requeued_job, ttl=FIXED_TTL, exc_string=GEN_2_MARKER)
        Result.create_failure(requeued_job, FIXED_TTL, exc_string=GEN_2_MARKER)
        generation_2 = registry.get_failure_generation('x')
        assert generation_2 == 2

        stale_old_signal = registry.requeue_with_result('x', expected_generation=generation_1)
        assert stale_old_signal.status is RequeueStatus.STALE_FAILURE
        assert _latest_exc(connection, 'x') == GEN_2_MARKER
        assert connection.zscore(registry.key, 'x') is not None
        assert queue.job_ids == []

        current = registry.requeue_with_result('x', expected_generation=generation_2)
        assert current.status is RequeueStatus.REQUEUED
        assert queue.job_ids == ['x']
        assert connection.lrange(queue.key, 0, -1) == [b'x']

        old_after_handoff = registry.requeue_with_result('x', expected_generation=generation_1)
        assert old_after_handoff.status is RequeueStatus.STALE_FAILURE
        retry_current = registry.requeue_with_result('x', expected_generation=generation_2)
        assert retry_current.status is RequeueStatus.ALREADY_REQUEUED
        assert queue.job_ids == ['x']

    @pytest.mark.parametrize(
        ('at_front', 'expected_order'),
        [
            (True, ['x', 'normal-a', 'normal-b']),
            (False, ['normal-a', 'normal-b', 'x']),
        ],
    )
    def test_requeue_moves_only_target_around_sandwich_jobs(self, connection, at_front, expected_order):
        queue_name = 'duty-queue'
        queue = _queue(connection, name=queue_name)
        registry = FailedJobRegistry(queue=queue)

        queue.enqueue(len, [1], job_id='normal-a')
        queue.enqueue(len, [2], job_id='normal-b')
        assert queue.job_ids == ['normal-a', 'normal-b']

        target = queue.enqueue(len, [1], job_id='x')
        queue.remove('x')
        target.set_status(JobStatus.FAILED)
        registry.add(target, ttl=FIXED_TTL, exc_string='X-FAILURE-DETAIL')

        result = registry.requeue_with_result('x', at_front=at_front)
        assert result.status is RequeueStatus.REQUEUED
        assert result.at_front is at_front
        assert result.queue_name == queue_name

        assert queue.job_ids == expected_order
        assert [entry.decode() for entry in connection.lrange(queue.key, 0, -1)] == expected_order
        assert connection.zscore(registry.key, 'x') is None
        assert registry.get_job_ids(cleanup=False) == []

        for sentinel_id in ('normal-a', 'normal-b'):
            sentinel = queue.fetch_job(sentinel_id)
            assert sentinel is not None
            assert sentinel.get_status() == JobStatus.QUEUED

    def test_legacy_errors_for_unregistered_and_unknown_ids_preserved(self, connection):
        queue = Queue(connection=connection)
        queued_job = queue.enqueue(len, [1], job_id='normal-queued')
        registry = FailedJobRegistry(connection=connection)

        with pytest.raises(InvalidJobOperation):
            registry.requeue('normal-queued')
        with pytest.raises(InvalidJobOperation):
            registry.requeue(queued_job)
        with pytest.raises(NoSuchJobError):
            registry.requeue('never-existed')

        failed = queue.enqueue(len, [1], job_id='failed-x')
        queue.remove('failed-x')
        failed.set_status(JobStatus.FAILED)
        failed.failed_job_registry.add(failed, ttl=FIXED_TTL, exc_string='JOB-REQUEUE-DETAIL')
        requeued = failed.requeue(at_front=True)
        assert isinstance(requeued, Job)
        assert requeued.id == 'failed-x'
        assert queue.job_ids == ['failed-x', 'normal-queued']

    def test_non_default_queue_with_json_serializer_round_trip(self, connection):
        serializer = JSONSerializer()
        queue = _queue(connection, name='serialized-duty', serializer=serializer)
        registry = FailedJobRegistry(queue=queue)

        job = queue.enqueue(len, 4, job_id='json-x')
        queue.remove('json-x')
        job.set_status(JobStatus.FAILED)
        registry.add(job, ttl=FIXED_TTL, exc_string='JSON-FAILURE')

        result = registry.requeue_with_result('json-x')
        assert result.status is RequeueStatus.REQUEUED
        assert queue.job_ids == ['json-x']

        fetched = queue.fetch_job('json-x')
        assert fetched is not None
        assert fetched.args == [4]
        assert fetched.get_status() == JobStatus.QUEUED

    def test_result_status_string_values_are_stable(self, connection):
        queue = _queue(connection)
        queue.enqueue(len, [1], job_id='y')
        queue.remove('y')
        registry = FailedJobRegistry(queue=queue)
        generation = _register_failure(connection, queue, 'y', GEN_1_MARKER)

        first = registry.requeue_with_result('y')
        assert first.status.value == 'requeued'
        assert first.status == 'requeued'

        second = registry.requeue_with_result('y', expected_generation=generation)
        assert second.status.value == 'already_requeued'
        assert second.status == 'already_requeued'
