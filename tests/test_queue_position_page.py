from unittest.mock import patch

import pytest

from rq import Queue
from rq.job import Job

fakeredis = pytest.importorskip('fakeredis')


class RecordingRedis(fakeredis.FakeRedis):
    """FakeRedis that records list commands and can mutate between list/hash reads."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.list_commands = []
        self.after_lrange = None

    def llen(self, key):
        self.list_commands.append(('llen', key))
        return super().llen(key)

    def lrange(self, key, start, end):
        result = super().lrange(key, start, end)
        self.list_commands.append(('lrange', key, start, end))
        callback, self.after_lrange = self.after_lrange, None
        if callback is not None:
            callback()
        return result

    def _list_command(self, command, *args, **kwargs):
        self.list_commands.append((command, *args))
        return getattr(super(), command)(*args, **kwargs)

    def lpop(self, *args, **kwargs):
        return self._list_command('lpop', *args, **kwargs)

    def rpop(self, *args, **kwargs):
        return self._list_command('rpop', *args, **kwargs)

    def lpush(self, *args, **kwargs):
        return self._list_command('lpush', *args, **kwargs)

    def rpush(self, *args, **kwargs):
        return self._list_command('rpush', *args, **kwargs)

    def lrem(self, *args, **kwargs):
        return self._list_command('lrem', *args, **kwargs)

    def lset(self, *args, **kwargs):
        return self._list_command('lset', *args, **kwargs)

    def ltrim(self, *args, **kwargs):
        return self._list_command('ltrim', *args, **kwargs)

    def linsert(self, *args, **kwargs):
        return self._list_command('linsert', *args, **kwargs)

    def lmove(self, *args, **kwargs):
        return self._list_command('lmove', *args, **kwargs)


def make_queue(redis=None, name='jobs'):
    return Queue(name, connection=redis or RecordingRedis())


def enqueue_jobs(queue, *job_ids):
    for job_id in job_ids:
        queue.enqueue(len, [1], job_id=job_id)


def job_ids(page):
    return [job.id if job is not None else None for job in page]


def test_position_page_preserves_missing_slots_without_writes():
    redis = RecordingRedis()
    queue = make_queue(redis)
    enqueue_jobs(queue, 'a', 'lost', 'b', 'c')
    redis.delete('rq:job:lost')
    redis.list_commands.clear()

    first = queue.get_jobs(0, 2, preserve_missing=True)
    second = queue.get_jobs(2, 2, preserve_missing=True)

    assert job_ids(first) == ['a', None]
    assert first.job_ids == ['a', 'lost']
    assert first.positions == [0, 1]
    assert first.missing_positions == [1]
    assert job_ids(second) == ['b', 'c']
    assert queue.get_job_ids() == ['a', 'lost', 'b', 'c']
    assert {command[0] for command in redis.list_commands} <= {'llen', 'lrange'}
    assert not any(command[0] in {'lpop', 'rpop', 'lrem', 'lset', 'ltrim'} for command in redis.list_commands)


def test_position_page_does_not_adopt_a_job_from_another_queue():
    redis = RecordingRedis()
    queue = make_queue(redis)
    other = make_queue(redis, name='other')
    other_job = other.enqueue(len, [1], job_id='foreign')
    redis.rpush(queue.key, other_job.id)
    redis.list_commands.clear()

    page = queue.get_jobs_page(0, 1)

    assert job_ids(page) == [None]
    assert page.job_ids == ['foreign']
    assert queue.get_job_ids() == ['foreign']
    assert Job.exists(other_job.id, connection=redis)
    assert {command[0] for command in redis.list_commands} <= {'llen', 'lrange'}


def test_monitor_read_failure_does_not_remove_queue_entries():
    redis = RecordingRedis()
    queue = make_queue(redis)
    enqueue_jobs(queue, 'a', 'b')
    before = queue.get_job_ids()

    with patch.object(Job, 'fetch_many', side_effect=RuntimeError('monitor read failed')):
        with pytest.raises(RuntimeError, match='monitor read failed'):
            queue.get_jobs_page(0, 2)

    assert queue.get_job_ids() == before


def test_cursor_continues_after_head_claim_and_tail_requeue():
    redis = RecordingRedis()
    queue = make_queue(redis)
    enqueue_jobs(queue, 'a', 'lost', 'b', 'c')
    redis.delete('rq:job:lost')

    first = queue.get_jobs_page(0, 2)
    redis.lpop(queue.key)
    redis.lrem(queue.key, 0, 'b')
    redis.rpush(queue.key, 'b')

    second = queue.get_jobs_page(length=2, cursor=first.next_cursor)

    assert job_ids(first) == ['a', None]
    assert job_ids(second) == ['c', 'b']
    assert second.positions == [1, 2]
    assert second.cursor_status == 'shifted'
    assert second.can_continue
    assert not second.refresh_required
    assert 'a' not in queue.get_job_ids()


def test_mixed_page_is_visible_but_its_anchor_can_still_continue():
    redis = RecordingRedis()
    queue = make_queue(redis)
    enqueue_jobs(queue, 'a', 'lost', 'b', 'c')
    redis.delete('rq:job:lost')
    redis.after_lrange = lambda: redis.lpop(queue.key)

    first = queue.get_jobs_page(0, 2)

    assert job_ids(first) == ['a', None]
    assert first.snapshot_changed
    assert first.mixed_view
    assert not first.page_positions_unchanged
    assert first.anchor_moved
    assert first.can_continue
    assert not first.refresh_required

    redis.lrem(queue.key, 0, 'b')
    redis.rpush(queue.key, 'b')
    second = queue.get_jobs_page(length=2, cursor=first.next_cursor)
    assert job_ids(second) == ['c', 'b']


def test_requeued_displayed_job_invalidates_the_cursor():
    redis = RecordingRedis()
    queue = make_queue(redis)
    enqueue_jobs(queue, 'a', 'lost', 'b', 'c')
    redis.delete('rq:job:lost')
    first = queue.get_jobs_page(0, 2)

    redis.rpush(queue.key, 'a')
    second = queue.get_jobs_page(length=2, cursor=first.next_cursor)

    assert job_ids(second) == []
    assert second.cursor_status == 'invalid'
    assert second.refresh_required
    assert second.refresh_reason == 'seen-job-moved-after-anchor'
    assert second.restart_position == 0
    assert second.next_cursor is None


def test_tail_append_keeps_page_positions_and_allows_stable_continuation():
    redis = RecordingRedis()
    queue = make_queue(redis)
    enqueue_jobs(queue, 'a', 'lost', 'b', 'c', 'd')
    redis.lrem(queue.key, 0, 'd')
    redis.delete('rq:job:lost')
    redis.after_lrange = lambda: redis.rpush(queue.key, 'd')

    first = queue.get_jobs_page(0, 2)

    assert job_ids(first) == ['a', None]
    assert first.snapshot_changed
    assert not first.mixed_view
    assert first.page_positions_unchanged
    assert not first.anchor_moved
    assert first.can_continue
    assert not first.refresh_required

    second = queue.get_jobs_page(length=2, cursor=first.next_cursor)
    third = queue.get_jobs_page(length=2, cursor=second.next_cursor)

    assert job_ids(second) == ['b', 'c']
    assert job_ids(third) == ['d']
    assert second.cursor_status == 'stable'
