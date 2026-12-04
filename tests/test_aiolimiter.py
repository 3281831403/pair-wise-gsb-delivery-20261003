# SPDX-License-Identifier: MIT
# Copyright (c) 2019-2026 Martijn Pieters
# Licensed under the MIT license as detailed in LICENSE.txt

import asyncio
from collections.abc import Callable, Collection, Coroutine
from heapq import heappush
from typing import Any, TypeVar
from unittest import mock

import pytest
from dunamai import Version
from typing_extensions import Self

from aiolimiter import (
    AsyncLimiter,
    ImpossibleCapacityError,
    ReconfigurationError,
)

# max number of wait_for rounds when waiting for all events to settle
MAX_WAIT_FOR_ITER = 5

T = TypeVar("T")


def test_version() -> None:
    # the version is taken from metadata
    from aiolimiter import __version__

    assert __version__

    vcs_version = Version.from_git().serialize()

    # pyproject bumps to -alpha.0, -beta.1, etc., but releases a0, b1
    # We don't really need to care about those, just verify that sorta
    # the right version is used.
    assert __version__ == vcs_version


def test_attributes() -> None:
    limiter = AsyncLimiter(42, 81)
    assert limiter.max_rate == 42
    assert limiter.time_period == 81


async def test_has_capacity() -> None:
    limiter = AsyncLimiter(1)
    assert limiter.has_capacity()
    assert not limiter.has_capacity(42)

    await limiter.acquire()
    assert not limiter.has_capacity()


@pytest.mark.parametrize("amount", [-1, float("-inf"), float("nan"), 42])
async def test_acquire_boundary_checks(amount: float) -> None:
    limiter = AsyncLimiter(1)
    with pytest.raises(ValueError):
        await limiter.acquire(amount)


async def acquire_task(limiter: AsyncLimiter) -> None:
    await limiter.acquire()


async def async_contextmanager_task(limiter: AsyncLimiter) -> None:
    async with limiter:
        pass


async def wait_for_n_done(
    tasks: Collection[asyncio.Task[T]], n: int
) -> set[asyncio.Task[T]]:
    """Wait for n (or more) tasks to have completed."""
    iteration = 0
    remainder = len(tasks) - n
    pending_count = len(tasks)
    pending: set[asyncio.Task[T]] = set()
    while iteration <= MAX_WAIT_FOR_ITER:
        iteration += 1
        _, pending = await asyncio.wait(
            tasks, timeout=0, return_when=asyncio.FIRST_COMPLETED
        )
        if len(pending) <= remainder:
            break
        if len(pending) < pending_count:
            iteration = 0
            pending_count = len(pending)
    assert len(pending) <= remainder
    return pending


class MockLoopTime:
    def __init__(self) -> None:
        self.current_time = 0
        event_loop = asyncio.get_running_loop()
        self.patch = mock.patch.object(event_loop, "time", self.mocked_time)

    def mocked_time(self) -> int:
        return self.current_time

    def __enter__(self) -> Self:
        self.patch.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.patch.stop()


async def test_acquire_zero_and_fractional_amounts() -> None:
    limiter = AsyncLimiter(1)
    with MockLoopTime():
        await limiter.acquire(0)
        assert limiter.has_capacity(1)
        await limiter.acquire(0.5)
        assert limiter.has_capacity(0.5)
        assert not limiter.has_capacity(1)


@pytest.mark.parametrize("task", [acquire_task, async_contextmanager_task])
async def test_acquire(
    task: Callable[[AsyncLimiter], Coroutine[Any, Any, None]],
) -> None:
    # capacity released every 2 seconds
    limiter = AsyncLimiter(5, 10)

    with MockLoopTime() as mocked_time:
        tasks = [asyncio.ensure_future(task(limiter)) for _ in range(10)]

        pending = await wait_for_n_done(tasks, 5)
        assert len(pending) == 5

        mocked_time.current_time = 3  # releases capacity for one and some buffer
        assert limiter.has_capacity()

        pending = await wait_for_n_done(pending, 1)
        assert len(pending) == 4

        mocked_time.current_time = 7  # releases capacity for two more, plus buffer
        pending = await wait_for_n_done(pending, 2)
        assert len(pending) == 2

        mocked_time.current_time = 11  # releases the remainder
        pending = await wait_for_n_done(pending, 2)
        assert len(pending) == 0


async def test_acquire_wait_time() -> None:
    limiter = AsyncLimiter(3, 3)

    with MockLoopTime() as mocked_time:
        # Fill the bucket with an amount of 1
        await limiter.acquire(1)

        # Acquiring an amount of 3 now should take 1 second
        task = asyncio.ensure_future(limiter.acquire(3))
        pending = await wait_for_n_done([task], 0)
        assert pending

        mocked_time.current_time = 1
        pending = await wait_for_n_done([task], 1)
        assert not pending


async def test_decreasing_acquire() -> None:
    limiter = AsyncLimiter(3, 3)
    with MockLoopTime() as mocked_time:
        # Fill the bucket with an amount of 1
        await limiter.acquire(1)

        # Acquiring an amount of 3 would take 1 second
        task = asyncio.ensure_future(limiter.acquire(3))
        pending = await wait_for_n_done([task], 0)
        assert pending

        # _Unless_ a lower amount is acquired in-between
        # increasing the wait time to 2 seconds
        await limiter.acquire(1)

        mocked_time.current_time = 1
        pending = await wait_for_n_done([task], 0)
        assert pending

        mocked_time.current_time = 2
        pending = await wait_for_n_done([task], 1)
        assert not pending


async def test_task_cancelled() -> None:
    limiter = AsyncLimiter(3, 3)
    with MockLoopTime() as mocked_time:
        # Fill the bucket with an amount of 1
        await limiter.acquire(1)

        # Two tasks asking for an amount of 3 would take 4 seconds
        tasks = [asyncio.ensure_future(limiter.acquire(3)) for _ in range(2)]
        pending = await wait_for_n_done(tasks, 0)
        assert pending

        # But if the first one is cancelled, it should only take 1 second for
        # the second to finish
        tasks[0].cancel()
        mocked_time.current_time = 1
        pending = await wait_for_n_done(tasks[1:], 1)
        assert not pending


def test_multiple_loops() -> None:
    limiter = AsyncLimiter(1, 1)

    async def task():
        # ensure a task has to wait
        tasks = [asyncio.ensure_future(limiter.acquire()) for _ in range(5)]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=0)

    asyncio.run(task())

    with pytest.warns(
        RuntimeWarning,
        match="This AsyncLimiter instance is being re-used across loops.",
    ):
        asyncio.run(task())


async def test_reconfigure_keeps_ledger_and_rejects_impossible_waiter() -> None:
    # capacity 10, leaking 1 per second, bucket filled to the brim
    limiter = AsyncLimiter(10, 10)
    with MockLoopTime() as mocked_time:
        for _ in range(10):
            await limiter.acquire()
        assert limiter._level == 10
        assert not limiter.reconfigured

        # two requests queue up while the bucket is full
        big_task = asyncio.ensure_future(limiter.acquire(8))
        small_task = asyncio.ensure_future(limiter.acquire(1))
        pending = await wait_for_n_done([big_task, small_task], 0)
        assert len(pending) == 2

        # after 4 seconds at the old rate of 1/sec, 4 units have leaked
        mocked_time.current_time = 4
        assert limiter.reconfigure(6, 3) is True

        # new cap 6, leak rate 2/sec; the 6 outstanding units carry over
        assert limiter.max_rate == 6
        assert limiter.time_period == 3
        assert limiter._rate_per_sec == 2
        assert limiter._level == 6
        assert limiter._last_check == 4
        assert limiter.reconfigured
        assert not limiter.has_capacity()

        # the 8-unit request can never fit the new cap and is terminated
        with pytest.raises(ImpossibleCapacityError) as exc_info:
            await big_task
        assert exc_info.value.amount == 8
        assert exc_info.value.max_rate == 6

        # it is removed from the queue, the 1-unit request stays waiting
        assert len(limiter._waiters) == 1
        assert not small_task.done()

        # one rescheduled timer, set at the new leak rate (0.5 seconds away)
        handle = limiter._waker_handle
        assert handle is not None
        assert not handle.cancelled()
        assert handle.when() == 4.5

        # advancing to the scheduled wake time and driving the scheduler
        # manually (the mocked clock does not fire real timers) grants the
        # small request at the new rate
        mocked_time.current_time = 5
        limiter._wake_next()
        pending = await wait_for_n_done([small_task], 1)
        assert not pending


async def test_reconfigure_matches_the_documented_switch_scenario() -> None:
    # the exact scenario: cap 10 at 1 unit/sec, full bucket; after 4
    # seconds switch to cap 6 at 2 units/sec
    limiter = AsyncLimiter(10, 10)
    with MockLoopTime() as mocked_time:
        for _ in range(10):
            await limiter.acquire()

        queued_eight = asyncio.ensure_future(limiter.acquire(8))
        queued_one = asyncio.ensure_future(limiter.acquire(1))
        await wait_for_n_done([queued_eight, queued_one], 0)

        mocked_time.current_time = 4
        limiter.reconfigure(6, 3)

        # 6 units still owed, so no capacity is available right away
        assert limiter._level == 6
        assert not limiter.has_capacity()

        with pytest.raises(ImpossibleCapacityError):
            await queued_eight

        # the 1-unit request is the sole survivor, scheduled at 2/sec
        assert len(limiter._waiters) == 1
        handle = limiter._waker_handle
        assert handle is not None
        assert handle.when() == 4.5
        mocked_time.current_time = 5
        limiter._wake_next()
        assert not await wait_for_n_done([queued_one], 1)


async def test_reconfigure_terminates_all_oversized_waiters() -> None:
    limiter = AsyncLimiter(10, 1)  # leak rate 10/sec, cap 10
    with MockLoopTime() as mocked_time:
        await limiter.acquire(10)
        tasks = [
            asyncio.ensure_future(limiter.acquire(amount))
            for amount in (3, 8, 2, 7)
        ]
        pending = await wait_for_n_done(tasks, 0)
        assert len(pending) == 4

        loop = asyncio.get_running_loop()
        scheduled: list[asyncio.TimerHandle] = []
        real_call_at = loop.call_at

        def recording_call_at(
            when: float, callback: object, *args: object, **kwargs: object
        ) -> asyncio.TimerHandle:
            handle = real_call_at(when, callback, *args, **kwargs)
            handle.cancel()  # never let real wall-clock time fire it
            scheduled.append(handle)
            return handle

        with mock.patch.object(loop, "call_at", recording_call_at):
            # cap drops to 6 and the leak rate slows to 1 unit per second
            limiter.reconfigure(6, 6)

            # only feasible requests remain, still a heap ordered by amount
            assert [amount for amount, _, _ in limiter._waiters] == [2, 3]
            oversized = (tasks[1], tasks[3])
            survivors = (tasks[0], tasks[2])
            assert all(not task.done() for task in survivors)
            # the rescheduled timer reflects the new 1 unit/second rate
            assert scheduled[-1].when() == 6

            # fire the scheduler manually as the mocked clock advances;
            # surviving requests are granted in amount order
            mocked_time.current_time = 6
            limiter._wake_next()
            pending = await wait_for_n_done(survivors, 1)
            assert len(pending) == 1
            # the amount-2 acquisition is booked back onto the ledger
            assert limiter._level == 6
            # the amount-3 waiter needs 3 more units at 1/sec, so its
            # single timer is rescheduled three seconds after the wake
            assert scheduled[-1].when() == 9

            mocked_time.current_time = 9
            limiter._wake_next()
            pending = await wait_for_n_done(survivors, 2)
            assert not pending
            # level leaked from 6 to 3 before the amount-3 acquisition is
            # booked, bringing the ledger back up to 6
            assert limiter._level == 6

        # every task now reports its outcome: survivors succeed, the rest
        # learn why their requests can never be granted
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert [type(r) for r in results] == [
            type(None),
            ImpossibleCapacityError,
            type(None),
            ImpossibleCapacityError,
        ]
        for task in oversized:
            assert isinstance(task.exception(), ImpossibleCapacityError)


async def test_reconfigure_removes_cancelled_waiters() -> None:
    limiter = AsyncLimiter(2)
    with MockLoopTime():
        await limiter.acquire(2)
        tasks = [asyncio.ensure_future(limiter.acquire(1)) for _ in range(3)]
        pending = await wait_for_n_done(tasks, 0)
        assert len(pending) == 3

        tasks[0].cancel()
        tasks[2].cancel()
        # let the cancellations land on the waiter futures
        _, pending_tasks = await asyncio.wait(
            [tasks[0], tasks[2]], timeout=0
        )
        assert not pending_tasks
        # one surviving waiter and one cancelled future still in the heap;
        # pruning is deferred to the reconfiguration
        assert len(limiter._waiters) == 2
        assert sum(fut.done() for _, _, fut in limiter._waiters) == 1

        limiter.reconfigure(5)

        # the cancelled futures are pruned and the survivor now fits the
        # larger bucket, so it is woken immediately with no timer left
        assert limiter._waiters == []
        assert limiter._waker_handle is None
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert [type(r) for r in results] == [
            asyncio.CancelledError,
            type(None),
            asyncio.CancelledError,
        ]


@pytest.mark.parametrize(
    ("max_rate", "time_period"),
    [
        (0, 1),
        (-1, 1),
        (1, 0),
        (1, -1),
        (float("nan"), 1),
        (1, float("nan")),
        (float("inf"), 1),
        (1, float("inf")),
    ],
)
async def test_reconfigure_rejects_invalid_settings(
    max_rate: float, time_period: float
) -> None:
    limiter = AsyncLimiter(10, 10)
    with MockLoopTime() as mocked_time:
        for _ in range(10):
            await limiter.acquire()
        waiting = asyncio.ensure_future(limiter.acquire(5))
        await wait_for_n_done([waiting], 0)
        old_handle = limiter._waker_handle

        mocked_time.current_time = 2
        with pytest.raises(ReconfigurationError):
            limiter.reconfigure(max_rate, time_period)

        # old wait, ledger and timer carry on under the previous settings
        assert limiter.max_rate == 10
        assert limiter.time_period == 10
        assert limiter._rate_per_sec == 1
        assert limiter._level == 10
        assert limiter._last_check == 0
        assert not limiter.reconfigured
        assert len(limiter._waiters) == 1
        assert limiter._waker_handle is old_handle
        assert not old_handle.cancelled()
        assert not waiting.done()

        # the old timer still serves the waiter under the old configuration
        mocked_time.current_time = 5
        limiter._wake_next()
        pending = await wait_for_n_done([waiting], 1)
        assert not pending


async def test_reconfigure_settles_at_old_rate_across_intervals() -> None:
    limiter = AsyncLimiter(10, 10)
    with MockLoopTime() as mocked_time:
        for _ in range(10):
            await limiter.acquire()

        mocked_time.current_time = 2
        limiter.reconfigure(8, 4)  # old rate: 1/sec
        assert limiter._level == 8  # 10 - 2

        mocked_time.current_time = 4
        limiter.reconfigure(10, 10)  # current rate: 2/sec
        assert limiter._level == 4  # 8 - 2 * 2

        mocked_time.current_time = 5
        assert limiter.has_capacity(7)  # level 3, so 3 + 7 == 10
        assert not limiter.has_capacity(8)


async def test_reconfigure_is_idempotent_at_the_same_instant() -> None:
    limiter = AsyncLimiter(10, 10)
    with MockLoopTime() as mocked_time:
        for _ in range(10):
            await limiter.acquire()

        mocked_time.current_time = 3
        limiter.reconfigure(6, 3)
        assert limiter._level == 7
        # a synchronous read at the same boundary must not leak again
        assert not limiter.has_capacity()
        assert limiter._level == 7
        assert limiter._last_check == 3

        # reconfiguring again at the same instant changes nothing in the
        # ledger; with no waiters there is nothing to schedule
        limiter.reconfigure(6, 3)
        assert limiter._level == 7
        assert limiter._last_check == 3
        assert limiter._waker_handle is None


async def test_reconfigure_replaces_scheduled_timer_at_boundary() -> None:
    limiter = AsyncLimiter(4, 4)  # leak rate 1/sec
    with MockLoopTime() as mocked_time:
        await limiter.acquire(4)
        loop = asyncio.get_running_loop()
        # register an explicit waiter without yielding to the loop so no
        # real-world timer can fire while the mocked clock stands still
        waiter = loop.create_future()
        heappush(limiter._waiters, (2, limiter._next_count(), waiter))
        limiter._wake_next()

        old_handle = limiter._waker_handle
        assert old_handle is not None
        # level 4, amount 2: need 2 units at 1/sec, so 2 seconds away
        assert old_handle.when() == 2

        # switch at t=1, exactly one old-rate second before the timer fires
        mocked_time.current_time = 1
        limiter.reconfigure(4, 2)  # rate doubles to 2/sec

        assert old_handle.cancelled()
        new_handle = limiter._waker_handle
        assert new_handle is not None
        assert new_handle is not old_handle
        # level settles to 3 at the boundary; one more unit must leak at
        # 2/sec, so the new timer is 0.5 seconds after the switch
        assert new_handle.when() == 1.5
        assert not waiter.done()


async def test_reconfigure_can_wake_waiters_immediately() -> None:
    limiter = AsyncLimiter(2)
    with MockLoopTime() as mocked_time:
        await limiter.acquire(2)
        waiting = asyncio.ensure_future(limiter.acquire(1))
        await wait_for_n_done([waiting], 0)

        mocked_time.current_time = 1
        limiter.reconfigure(10, 10)  # level leaks to 1 under the old rate

        # enough capacity now exists, so no new timer is needed
        assert limiter._waker_handle is None
        pending = await wait_for_n_done([waiting], 1)
        assert not pending


def test_reconfigure_without_bound_event_loop() -> None:
    limiter = AsyncLimiter(10, 10)
    assert limiter.reconfigure(6, 3) is True
    assert limiter.max_rate == 6
    assert limiter.time_period == 3
    assert limiter._rate_per_sec == 2
    assert limiter.reconfigured
    assert limiter._waker_handle is None
