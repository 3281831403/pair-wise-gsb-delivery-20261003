"""
Tests for ArqRedis.enqueue_job_intent using a local stand-in for the redis transaction,
so neither a real redis server nor pytest-asyncio is required.
"""

import asyncio
from typing import Any, Callable, Optional

import pytest
from redis.exceptions import WatchError

from arq.connections import ArqRedis, EnqueueResult, EnqueueStatus
from arq.constants import default_queue_name, enqueue_transaction_retries, expires_extra_ms, job_key_prefix
from arq.jobs import Job, deserialize_job
from arq.utils import ms_to_datetime


class LocalPipeline:
    """
    Local stand-in for a redis transaction pipeline, implementing just the commands
    used when enqueueing a job.
    """

    def __init__(self, store: 'LocalRedis'):
        self.store = store
        self.commands: list[tuple] = []

    async def __aenter__(self) -> 'LocalPipeline':
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        pass

    async def watch(self, *keys: str) -> None:
        pass

    async def reset(self) -> None:
        self.commands.clear()

    async def exists(self, *keys: str) -> int:
        return sum(key in self.store.keys for key in keys)

    def multi(self) -> None:
        pass

    def psetex(self, key: str, time_ms: int, value: bytes) -> None:
        self.commands.append(('psetex', key, time_ms, value))

    def zadd(self, name: str, mapping: dict) -> None:
        self.commands.append(('zadd', name, mapping))

    async def execute(self) -> list:
        self.store.execute_calls += 1
        if self.store.execute_calls <= self.store.watch_failures:
            if self.store.on_watch_error is not None:
                self.store.on_watch_error(self.store)
            raise WatchError('simulated concurrent modification of the watched key')
        for command in self.commands:
            if command[0] == 'psetex':
                _, key, time_ms, value = command
                self.store.keys[key] = (time_ms, value)
            else:
                _, name, mapping = command
                self.store.zsets.setdefault(name, {}).update(mapping)
        return [True] * len(self.commands)


class LocalRedis:
    """
    Local stand-in for the redis server state behind ArqRedis.
    """

    def __init__(self) -> None:
        self.keys: dict[str, tuple[int, bytes]] = {}
        self.zsets: dict[str, dict] = {}
        self.watch_failures = 0
        self.on_watch_error: Optional[Callable[['LocalRedis'], None]] = None
        self.execute_calls = 0

    def pipeline(self, transaction: bool = True) -> LocalPipeline:
        assert transaction
        return LocalPipeline(self)


def local_arq_redis() -> tuple[ArqRedis, LocalRedis]:
    local = LocalRedis()
    redis = ArqRedis()
    redis.pipeline = local.pipeline  # type: ignore[method-assign]
    return redis, local


def test_retry_after_watch_error_keeps_original_schedule(monkeypatch: pytest.MonkeyPatch):
    t0 = 1_700_000_000_000
    clock = iter([t0, t0 + 600])  # by the second attempt the local clock has moved on 600ms
    monkeypatch.setattr('arq.connections.timestamp_ms', lambda: next(clock))

    redis, local = local_arq_redis()
    local.watch_failures = 1  # first transaction aborted, e.g. by a concurrent cleanup, no job landed

    result = asyncio.run(redis.enqueue_job_intent('foobar', 1, x=2, _job_id='job1', _defer_by=1))

    assert result == EnqueueResult(job_id='job1', score=t0 + 1000, status=EnqueueStatus.enqueued)
    # queue score is still t0 + 1s, not (t0 + 600ms) + 1s
    assert local.zsets[default_queue_name] == {'job1': t0 + 1000}
    expires_ms, payload = local.keys[job_key_prefix + 'job1']
    # absolute expiry keeps the original plan too
    assert expires_ms == 1000 + expires_extra_ms
    # the stored payload matches the originally serialized intent
    job_def = deserialize_job(payload)
    assert job_def.function == 'foobar'
    assert job_def.args == (1,)
    assert job_def.kwargs == {'x': 2}
    assert job_def.enqueue_time == ms_to_datetime(t0)


def test_existing_job_is_not_rewritten():
    redis, local = local_arq_redis()
    local.keys[job_key_prefix + 'job2'] = (1000, b'existing-payload')

    result = asyncio.run(redis.enqueue_job_intent('foobar', _job_id='job2'))

    assert result.status is EnqueueStatus.already_exists
    assert result.job_id == 'job2'
    assert local.execute_calls == 0
    assert local.keys[job_key_prefix + 'job2'] == (1000, b'existing-payload')
    assert local.zsets == {}


def test_concurrent_enqueue_deduped_on_retry():
    redis, local = local_arq_redis()
    local.watch_failures = 1

    def competing_enqueue(store: LocalRedis) -> None:
        # another producer lands the same job while our transaction is aborted
        store.keys[job_key_prefix + 'job3'] = (1000, b'competing-payload')
        store.zsets.setdefault(default_queue_name, {})['job3'] = 123

    local.on_watch_error = competing_enqueue

    result = asyncio.run(redis.enqueue_job_intent('foobar', _job_id='job3'))

    assert result.status is EnqueueStatus.already_exists
    # the competing job is left untouched
    assert local.keys[job_key_prefix + 'job3'] == (1000, b'competing-payload')
    assert local.zsets[default_queue_name] == {'job3': 123}


def test_unknown_after_retries_exhausted():
    redis, local = local_arq_redis()
    local.watch_failures = enqueue_transaction_retries + 1

    result = asyncio.run(redis.enqueue_job_intent('foobar', _job_id='job4'))

    assert result.status is EnqueueStatus.unknown
    assert result.job_id == 'job4'
    assert local.execute_calls == enqueue_transaction_retries
    assert job_key_prefix + 'job4' not in local.keys


def test_enqueue_job_still_returns_job_or_none():
    redis, local = local_arq_redis()

    job = asyncio.run(redis.enqueue_job('foobar', _job_id='job5'))
    assert isinstance(job, Job)
    assert job.job_id == 'job5'

    # same ID again: already exists
    assert asyncio.run(redis.enqueue_job('foobar', _job_id='job5')) is None

    # transaction never confirmed: None rather than an exception
    local.watch_failures = enqueue_transaction_retries + 1
    assert asyncio.run(redis.enqueue_job('foobar', _job_id='job6')) is None
