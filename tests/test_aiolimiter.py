# SPDX-License-Identifier: MIT
# Copyright (c) 2019-2026 Martijn Pieters
# Licensed under the MIT license as detailed in LICENSE.txt

import asyncio
from collections.abc import Callable, Collection, Coroutine
from typing import Any, TypeVar
from unittest import mock

import pytest
from dunamai import Version
from typing_extensions import Self

from aiolimiter import AsyncLimiter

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


async def test_reservation_settle_returns_unused_capacity() -> None:
    limiter = AsyncLimiter(10, 10)  # 1 unit of capacity per second
    with MockLoopTime() as mocked_time:
        # reserve 5 up front, then a regular acquire of 3
        reservation = await limiter.reserve(5)
        await limiter.acquire(3)
        assert not limiter.has_capacity(3)

        mocked_time.current_time = 2  # 2 units drip out of the bucket
        result = reservation.settle(2)

        # the 2 leaked units are attributed to the oldest entry, the
        # reservation, so of the 5 reserved only 3 remain; 2 are kept as
        # used and the 1 unused, unleaked unit is returned to the limiter
        assert result.amount == 5
        assert result.used == 2
        assert result.returned == 1
        assert result.leaked == 2
        assert not result.cancelled
        assert reservation.result is result
        assert not reservation.pending

        # level is 5: 2 kept by the settlement plus the regular 3
        assert limiter.has_capacity(5)
        assert not limiter.has_capacity(6)
        # the regular acquire's bookkeeping was not clobbered
        assert [entry.remaining for entry in limiter._entries] == [2, 3]


async def test_reservation_settle_is_idempotent() -> None:
    limiter = AsyncLimiter(10, 10)
    with MockLoopTime():
        reservation = await limiter.reserve(5)
        result = reservation.settle(2)
        level = limiter._level

        # submitting the same outcome again changes nothing
        assert reservation.settle(2) is result
        # nor does a (retried) cancellation re-use the reservation
        assert reservation.cancel() is result
        assert limiter._level == level
        assert [entry.remaining for entry in limiter._entries] == [2]


@pytest.mark.parametrize("decision", ["settle", "cancel"])
async def test_reservation_first_decision_wins(decision: str) -> None:
    limiter = AsyncLimiter(10, 10)
    with MockLoopTime():
        reservation = await limiter.reserve(4)

        if decision == "settle":
            result = reservation.settle(3)
            assert not result.cancelled
            assert result.used == 3
            assert result.returned == 1
            assert reservation.cancel() is result
        else:
            result = reservation.cancel()
            assert result.cancelled
            assert result.used == 0
            assert result.returned == 4
            assert reservation.settle(3) is result

        # the losing call did not alter the bucket level
        assert limiter._level == result.used


async def test_reservation_fifo_leak_attribution() -> None:
    limiter = AsyncLimiter(10, 10)  # 1 unit of capacity per second
    with MockLoopTime() as mocked_time:
        first = await limiter.reserve(4)
        second = await limiter.reserve(4)

        mocked_time.current_time = 3  # 3 units drip out of the bucket
        limiter.has_capacity()  # trigger the leak

        # leaked capacity comes out of the oldest reservation first
        assert first.leaked == 3
        assert second.leaked == 0
        assert first.remaining == 1
        assert second.remaining == 4

        # the first reservation can no longer count leaked capacity as used
        first_result = first.settle(4)
        assert first_result.used == 1
        assert first_result.returned == 0
        assert first_result.leaked == 3

        # the second reservation is unaffected and returns its unused part
        second_result = second.settle(2)
        assert second_result.used == 2
        assert second_result.returned == 2
        assert second_result.leaked == 0

        # 3 kept in total (1 + 2), 2 returned to the limiter
        assert limiter._level == 3
        assert limiter.has_capacity(7)
        assert not limiter.has_capacity(8)


async def test_reservation_cancel_returns_capacity_to_waiter() -> None:
    limiter = AsyncLimiter(5, 10)
    with MockLoopTime():
        reservation = await limiter.reserve(5)

        # a regular acquire now has to wait for capacity
        task = asyncio.ensure_future(limiter.acquire(3))
        pending = await wait_for_n_done([task], 0)
        assert pending

        # settling with 2 used returns 3, which goes to the waiting task
        result = reservation.settle(2)
        assert result.returned == 3
        pending = await wait_for_n_done([task], 1)
        assert not pending


@pytest.mark.parametrize("amount", [-1, float("-inf"), float("nan"), 42])
async def test_reserve_boundary_checks(amount: float) -> None:
    limiter = AsyncLimiter(1)
    with pytest.raises(ValueError):
        await limiter.reserve(amount)


@pytest.mark.parametrize("used", [-1, float("-inf"), float("nan"), 42])
async def test_reservation_settle_boundary_checks(used: float) -> None:
    limiter = AsyncLimiter(10)
    reservation = await limiter.reserve(5)
    with pytest.raises(ValueError):
        reservation.settle(used)
    # a failed settle leaves the reservation open
    assert reservation.pending
