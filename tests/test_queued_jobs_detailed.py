import pytest

from arq.connections import ArqRedis
from arq.constants import job_key_prefix
from arq.jobs import serialize_job


class FakeArqRedis(ArqRedis):
    """
    Local async stand-in for redis that lets a test decide what happens
    between the queue index read and the job body reads.
    """

    def __init__(self) -> None:
        super().__init__()
        self.queue = []
        self.bodies = {}
        self.after_index_read = None
        self.mutations = []

    def add_job(self, job_id, function, args=(), kwargs=None, enqueue_time_ms=1000, score=None):
        self.bodies[job_id] = serialize_job(function, args, kwargs or {}, None, enqueue_time_ms)
        self.queue.append((job_id, enqueue_time_ms if score is None else score))

    def remove_body(self, job_id):
        del self.bodies[job_id]

    async def zrange(self, name, start=0, end=-1, withscores=False, **kwargs):
        snapshot = list(self.queue)
        if self.after_index_read is not None:
            self.after_index_read()
        return [(job_id.encode(), score) for job_id, score in snapshot]

    async def get(self, key):
        return self.bodies.get(key[len(job_key_prefix) :])

    async def zadd(self, *args, **kwargs):
        self.mutations.append(('zadd', args, kwargs))

    async def zrem(self, *args, **kwargs):
        self.mutations.append(('zrem', args, kwargs))

    async def psetex(self, *args, **kwargs):
        self.mutations.append(('psetex', args, kwargs))

    async def delete(self, *args, **kwargs):
        self.mutations.append(('delete', args, kwargs))


def abc_queue() -> FakeArqRedis:
    redis = FakeArqRedis()
    redis.add_job('a', 'foobar', args=(1,), kwargs={'x': 2}, enqueue_time_ms=1000)
    redis.add_job('b', 'foobar', args=(3,), kwargs={'y': 4}, enqueue_time_ms=2000)
    redis.add_job('c', 'foobar', args=(5,), kwargs={'z': 6}, enqueue_time_ms=3000)
    return redis


async def test_all_bodies_present():
    redis = abc_queue()
    infos = await redis.queued_jobs_detailed()
    assert [i.job_id for i in infos] == ['a', 'b', 'c']
    assert [i.score for i in infos] == [1000, 2000, 3000]
    assert [i.missing for i in infos] == [False, False, False]
    assert [i.id_reused for i in infos] == [False, False, False]
    assert infos[0].job_def.args == (1,)
    assert infos[0].job_def.kwargs == {'x': 2}
    assert infos[0].job_def.score == 1000
    assert infos[0].job_def.job_id == 'a'
    # agrees with the strict read when nothing changes in between
    assert [i.job_def for i in infos] == await redis.queued_jobs()


async def test_body_missing_after_index_read():
    redis = abc_queue()
    # a worker picks up 'b' after the index is read but before the bodies are fetched
    redis.after_index_read = lambda: redis.remove_body('b')

    infos = await redis.queued_jobs_detailed()
    assert [i.job_id for i in infos] == ['a', 'b', 'c']

    missing = infos[1]
    assert missing.missing is True
    assert missing.job_def is None
    assert missing.score == 2000  # the observed score is kept

    for info, args, kwargs, score in [(infos[0], (1,), {'x': 2}, 1000), (infos[2], (5,), {'z': 6}, 3000)]:
        assert info.missing is False
        assert info.job_def.args == args
        assert info.job_def.kwargs == kwargs
        assert info.job_def.score == score


async def test_strict_read_still_fails_on_missing_body():
    redis = abc_queue()
    redis.after_index_read = lambda: redis.remove_body('b')
    with pytest.raises(RuntimeError, match='job "arq:job:b" not found'):
        await redis.queued_jobs()


async def test_job_id_reused_after_index_read():
    redis = abc_queue()
    # 'b' is picked up and its ID reused for a newer job before the bodies are fetched
    redis.after_index_read = lambda: redis.bodies.update(
        b=serialize_job('other', (9,), {}, None, 5000)
    )

    infos = await redis.queued_jobs_detailed()
    reused = infos[1]
    assert reused.missing is False
    assert reused.job_def.function == 'other'
    assert reused.score == 2000  # the stale observed score is kept as-is
    assert reused.id_reused is True  # ... but flagged, so it is not used to describe the new job
    assert [infos[0].id_reused, infos[2].id_reused] == [False, False]


async def test_deferred_job_not_reported_as_reused():
    redis = abc_queue()
    redis.add_job('d', 'foobar', enqueue_time_ms=4000, score=9000)  # deferred: score > enqueue time
    infos = await redis.queued_jobs_detailed()
    assert infos[3].id_reused is False


async def test_read_is_read_only():
    redis = abc_queue()
    redis.after_index_read = lambda: redis.remove_body('b')
    queue_before = list(redis.queue)

    await redis.queued_jobs_detailed()

    assert redis.mutations == []
    assert redis.queue == queue_before
    # the only change to the bodies is the simulated worker pickup above
    assert set(redis.bodies) == {'a', 'c'}
