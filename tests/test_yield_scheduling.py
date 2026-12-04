# SPDX-License-Identifier: MIT
# Copyright (c) 2019-2026 Martijn Pieters
# Licensed under the MIT license as detailed in LICENSE.txt

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any, cast
from unittest import mock

import pytest

from aiolimiter import AsyncLimiter


class ManualTimer:
    def __init__(self, when: float) -> None:
        self.at = when
        self.stopped = False

    def when(self) -> float:
        return self.at

    def cancelled(self) -> bool:
        return self.stopped

    def cancel(self) -> None:
        self.stopped = True


class ManualFuture:
    """Minimal future driven entirely by the fast-forward clock harness."""

    def __init__(self, loop: "ManualClock") -> None:
        self.loop = loop
        self.finished = False

    def done(self) -> bool:
        return self.finished

    def get_loop(self) -> "ManualClock":
        return self.loop

    def set_result(self, result: object) -> None:
        self.finished = True

    def add_done_callback(self, fn: object) -> None:
        # The harness drives coroutines explicitly, so callbacks are not used.
        pass

    def __await__(self) -> Any:
        if not self.finished:
            yield self


class ManualClock:
    """Clock whose time is advanced manually; timers are inert records."""

    def __init__(self, at: float = 0) -> None:
        self.now = at
        self.closed = False

    def time(self) -> float:
        return self.now

    def is_closed(self) -> bool:
        return self.closed

    def call_at(self, at: float, fn: object) -> ManualTimer:
        return ManualTimer(at)

    def create_future(self) -> ManualFuture:
        return ManualFuture(self)

    def call_soon(self, fn: object, *args: object) -> None:
        pass


def drive(coroutine: Coroutine[Any, Any, Any]) -> Any:
    """Advance a coroutine until it suspends on a future or returns."""
    try:
        return coroutine.send(None)
    except StopIteration:
        return None


class ManualHarness:
    """Drive an AsyncLimiter with a fast-forward clock and record completions.

    Each recorded event is ``(time, tag, level_after_deduction)``, so the real
    scheduling order *and* the actual bucket deductions are observable.
    """

    def __init__(self, yield_passes: int | None = 1) -> None:
        self.clock = ManualClock()
        self.limiter = AsyncLimiter(4, 4, yield_passes=yield_passes)
        self.limiter._event_loop = cast(Any, self.clock)
        # Fill the bucket to the brim before queueing any mixed requests.
        assert drive(self.limiter.acquire(4)) is None
        self.jobs: list[list[Any]] = []
        self.events: list[tuple[int, str, float]] = []

    def add(self, tag: str, amount: float) -> None:
        coroutine = self.limiter.acquire(amount)
        waiter = drive(coroutine)
        self.jobs.append([tag, coroutine, waiter])

    def tick(self, time: int) -> None:
        self.clock.now = time
        self.limiter._wake_next()
        for job in list(self.jobs):
            tag, coroutine, waiter = job
            if waiter is not None and waiter.done():
                job[2] = drive(coroutine)
                if job[2] is None:
                    self.events.append((time, tag, self.limiter._level))
                    self.jobs.remove(job)

    def run_to(self, last_time: int) -> None:
        for time in range(1, last_time + 1):
            self.tick(time)

    def close(self) -> None:
        for _tag, coroutine, _waiter in self.jobs:
            coroutine.close()


def test_default_mode_is_bounded_yield_with_one_pass() -> None:
    limiter = AsyncLimiter(4, 4)
    assert limiter.yield_passes == 1
    legacy = AsyncLimiter(4, 4, yield_passes=None)
    assert legacy.yield_passes is None
    strict = AsyncLimiter(4, 4, yield_passes=0)
    assert strict.yield_passes == 0


@pytest.mark.parametrize(
    ("yield_passes", "expected"),
    [
        (1, [(1, "S1"), (4, "L"), (5, "S2")]),
        (0, [(3, "L"), (4, "S1"), (5, "S2")]),
        (2, [(1, "S1"), (2, "S2"), (5, "L")]),
        (None, [(1, "S1"), (2, "S2"), (5, "L")]),
    ],
)
def test_deciding_scenario_modes(
    yield_passes: int | None, expected: list[tuple[int, str]]
) -> None:
    harness = ManualHarness(yield_passes=yield_passes)
    try:
        harness.add("L", 3)
        harness.add("S1", 1)
        harness.add("S2", 1)
        harness.run_to(7)
        assert [(time, tag) for time, tag, _level in harness.events] == expected
        # Every granted request deducted its amount; the ledger never exceeds
        # capacity and ends at the full level after the last deduction.
        assert harness.limiter._level == pytest.approx(4.0)
        assert harness.jobs == []
    finally:
        harness.close()


def test_one_pass_only_then_reservation_protects_large() -> None:
    harness = ManualHarness(yield_passes=1)
    try:
        harness.add("L", 3)
        harness.add("S1", 1)
        harness.add("S2", 1)

        harness.tick(1)
        assert harness.events == [(1, "S1", pytest.approx(4.0))]
        assert harness.limiter._yield_used == 1

        # At t=2 a unit has leaked and S2 physically fits, but the pass budget
        # is spent: the repeated evaluation must not release S2 or count again.
        harness.clock.now = 2
        assert harness.limiter.has_capacity(1) is True
        for _ in range(5):
            harness.limiter._wake_next()
        assert harness.limiter._yield_used == 1
        s2 = next(job for job in harness.jobs if job[0] == "S2")
        assert s2[2] is not None and not s2[2].done()

        # The probe read itself changes no accounting and grants nothing.
        assert harness.limiter.has_capacity(1) is True
        assert harness.limiter._yield_used == 1

        harness.tick(2)
        assert [event[1] for event in harness.events] == ["S1"]

        harness.run_to(5)
        assert [(time, tag) for time, tag, _level in harness.events] == [
            (1, "S1"),
            (4, "L"),
            (5, "S2"),
        ]
    finally:
        harness.close()


def test_yield_rule_stays_consistent_with_multiple_large_requests() -> None:
    harness = ManualHarness(yield_passes=1)
    try:
        harness.add("L1", 3)
        harness.add("L2", 3)
        harness.add("S", 1)
        harness.run_to(8)
        assert [(time, tag) for time, tag, _level in harness.events] == [
            (1, "S"),
            (4, "L1"),
            (7, "L2"),
        ]
        assert harness.limiter._yield_used == 0
        assert harness.limiter._yield_head_seq is None
    finally:
        harness.close()


@pytest.mark.parametrize("bad", [-1, 1.5, "1", True])
def test_yield_passes_validation(bad: Any) -> None:
    with pytest.raises(ValueError):
        AsyncLimiter(1, 1, yield_passes=bad)


class MockLoopTime:
    """Patch the running loop clock so timers advance with ``current_time``."""

    def __init__(self) -> None:
        self.current_time = 0
        event_loop = asyncio.get_running_loop()
        self.patch = mock.patch.object(event_loop, "time", self.mocked_time)

    def mocked_time(self) -> int:
        return self.current_time

    def __enter__(self) -> "MockLoopTime":
        self.patch.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.patch.stop()


async def pump(rounds: int = 8) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


async def pump_until(predicate: Callable[[], bool], rounds: int = 60) -> bool:
    for _ in range(rounds):
        if predicate():
            return True
        await asyncio.sleep(0)
    return predicate()


async def acquire_recorded(
    limiter: AsyncLimiter,
    amount: float,
    tag: str,
    sink: dict[str, int],
    clock: "MockLoopTime",
) -> None:
    # Record the mocked clock inside the acquiring task step, immediately after
    # the formal deduction, so later clock advances cannot skew the witness.
    await limiter.acquire(amount)
    sink[tag] = clock.current_time


async def test_canonical_scenario_with_real_event_loop_clock() -> None:
    limiter = AsyncLimiter(4, 4, yield_passes=1)
    done_at: dict[str, int] = {}
    with MockLoopTime() as clock:
        await limiter.acquire(4)
        tasks: dict[str, asyncio.Task[None]] = {}
        for tag, amount in [("L", 3), ("S1", 1), ("S2", 1)]:
            task = asyncio.ensure_future(
                acquire_recorded(limiter, amount, tag, done_at, clock)
            )
            tasks[tag] = task
        await pump()

        clock.current_time = 1
        assert await pump_until(lambda: tasks["S1"].done())
        assert not tasks["L"].done() and not tasks["S2"].done()

        clock.current_time = 2
        await pump()
        assert not tasks["S2"].done() and not tasks["L"].done()

        clock.current_time = 4
        assert await pump_until(lambda: tasks["L"].done())
        assert not tasks["S2"].done()

        clock.current_time = 5
        assert await pump_until(lambda: all(task.done() for task in tasks.values()))

        assert done_at == {"S1": 1, "L": 4, "S2": 5}
        assert limiter._level == pytest.approx(4.0)


async def test_cancelled_large_reevaluates_small_immediately() -> None:
    limiter = AsyncLimiter(4, 4, yield_passes=1)
    done_at: dict[str, int] = {}
    with MockLoopTime() as clock:
        await limiter.acquire(4)
        large = asyncio.ensure_future(limiter.acquire(3))
        small_one = asyncio.ensure_future(
            acquire_recorded(limiter, 1, "S1", done_at, clock)
        )
        small_two = asyncio.ensure_future(
            acquire_recorded(limiter, 1, "S2", done_at, clock)
        )
        await pump()

        clock.current_time = 1
        assert await pump_until(lambda: small_one.done())
        assert done_at["S1"] == 1
        assert not small_two.done() and not large.done()

        clock.current_time = 2
        await pump()
        assert not small_two.done() and not large.done()

        # Cancel L before its formal deduction; its old timer must not hold S2
        # until L's originally computed wake time (t=4).
        large.cancel()
        assert await pump_until(lambda: small_two.done())

        assert large.cancelled()
        assert small_two.done()
        assert done_at["S2"] == 2
        assert limiter._waker_handle is None


async def test_new_small_arrival_respects_exhausted_budget() -> None:
    limiter = AsyncLimiter(4, 4, yield_passes=1)
    with MockLoopTime() as clock:
        await limiter.acquire(4)
        large = asyncio.ensure_future(limiter.acquire(3))
        first_small = asyncio.ensure_future(limiter.acquire(1))
        second_small = asyncio.ensure_future(limiter.acquire(1))
        await pump()

        clock.current_time = 1
        assert await pump_until(lambda: first_small.done())

        # Budget spent: a fresh small arriving with leaked capacity available
        # must queue behind the rule instead of taking the reserved unit.
        clock.current_time = 2
        new_small = asyncio.ensure_future(limiter.acquire(1))
        await pump()
        assert not second_small.done()
        assert not new_small.done()
        assert not large.done()
        assert limiter._yield_used == 1

        clock.current_time = 4
        assert await pump_until(lambda: large.done())
        clock.current_time = 5
        assert await pump_until(lambda: second_small.done())
        assert not new_small.done()

        clock.current_time = 6
        assert await pump_until(lambda: new_small.done())
        assert all(
            task.done()
            for task in (large, first_small, second_small, new_small)
        )
