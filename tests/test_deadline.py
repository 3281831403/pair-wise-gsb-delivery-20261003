from __future__ import annotations

import threading
import time
from typing import TypeVar, cast

import pytest

from pykka import (
    Deadline,
    DeadlineExceeded,
    Future,
    ThreadingFuture,
    Timeout,
    get_all,
)

T = TypeVar("T")


class FakeClock:
    """Controllable stand-in for a monotonic clock."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ScriptedFuture(Future[T]):
    """A future that resolves at a scripted clock time, without real threads.

    Every wait is simulated by advancing the shared controllable clock, so
    deadline budget sharing can be observed deterministically. The timeout
    argument each `get()` call is given is recorded in `waits`.
    """

    def __init__(
        self,
        clock: FakeClock,
        *,
        ready_at: float | None = None,
        value: T | None = None,
        exception: BaseException | None = None,
    ) -> None:
        super().__init__()
        self._clock = clock
        self._ready_at = ready_at
        self._value = value
        self._exception = exception
        self.waits: list[float | None] = []

    def get(
        self,
        *,
        timeout: float | None = None,
        deadline: Deadline | None = None,
    ) -> T:
        if timeout is not None and deadline is not None:
            msg = "Pass either 'timeout' or 'deadline', not both"
            raise ValueError(msg)

        if deadline is not None:
            budget = deadline.remaining
            self.waits.append(budget)
            if self._ready_at is None or self._clock.now + budget < self._ready_at:
                self._clock.advance(budget)
                msg = f"deadline of {deadline.when} reached"
                raise Timeout(msg)
            self._clock.advance(max(0.0, self._ready_at - self._clock.now))
        elif timeout is not None:
            self.waits.append(timeout)
            if self._ready_at is None or self._clock.now + timeout < self._ready_at:
                self._clock.advance(timeout)
                msg = f"{timeout} seconds"
                raise Timeout(msg)
            self._clock.advance(max(0.0, self._ready_at - self._clock.now))
        else:
            self.waits.append(None)
            if self._ready_at is None:
                msg = "scripted future never completes and no timeout was given"
                raise RuntimeError(msg)
            self._clock.advance(max(0.0, self._ready_at - self._clock.now))

        if self._exception is not None:
            raise self._exception
        return cast("T", self._value)


def test_get_all_uses_one_absolute_budget_and_keeps_futures_readable() -> None:
    clock = FakeClock()
    deadline = Deadline.after(5, clock=clock)
    first = ScriptedFuture[str](clock, ready_at=4, value="A")
    second = ScriptedFuture[str](clock, ready_at=6, value="B")

    with pytest.raises(DeadlineExceeded) as exc_info:
        get_all([first, second], deadline=deadline)

    exc = exc_info.value
    assert clock.now == 5
    assert exc.results == ["A"]
    assert exc.unfinished == [second]
    assert exc.deadline is deadline
    # DeadlineExceeded stays compatible with code catching plain Timeout.
    assert isinstance(exc, Timeout)
    # The first future spent 4 of the 5 seconds; the second got the 1s rest.
    assert first.waits == [5.0]
    assert second.waits == [1.0]

    # Exhausting the budget ends only the collection: the already collected
    # result is still readable...
    assert first.get(timeout=0) == "A"
    # ...and the unfinished future can still be read by its original caller.
    assert second.get(timeout=2) == "B"
    assert clock.now == 6
    assert second.waits == [1.0, 2.0]


def test_nested_collections_share_the_remaining_budget() -> None:
    clock = FakeClock()
    deadline = Deadline.after(5, clock=clock)

    first_group = [
        ScriptedFuture[str](clock, ready_at=1, value="g1"),
        ScriptedFuture[str](clock, ready_at=3, value="g2"),
    ]
    assert get_all(first_group, deadline=deadline) == ["g1", "g2"]
    assert clock.now == 3

    next_future = ScriptedFuture[str](clock)  # Never completes.
    with pytest.raises(DeadlineExceeded) as exc_info:
        get_all([next_future], deadline=deadline)

    # The outer deadline still had 5 - 3 = 2 seconds of total budget left.
    assert next_future.waits == [2.0]
    assert clock.now == 5
    assert exc_info.value.results == []
    assert exc_info.value.unfinished == [next_future]


def test_ready_results_are_retained_and_duplicate_inputs_keep_both_positions() -> None:
    clock = FakeClock()
    deadline = Deadline.after(5, clock=clock)
    ready = ScriptedFuture[str](clock, ready_at=0, value="R")
    pending = ScriptedFuture[str](clock, ready_at=6, value="P")

    with pytest.raises(DeadlineExceeded) as exc_info:
        get_all([ready, ready, pending], deadline=deadline)

    exc = exc_info.value
    # Both references to the completed future survive as two positions...
    assert exc.results == ["R", "R"]
    # ...and only the still incomplete future is reported as unfinished.
    assert exc.unfinished == [pending]
    assert clock.now == 5
    # The ready future keeps being readable by the original caller.
    assert ready.get(timeout=0) == "R"
    # The pending one remains usable under a fresh wait.
    assert pending.get(timeout=2) == "P"


def test_business_timeout_is_distinct_from_deadline_exhaustion() -> None:
    clock = FakeClock()
    deadline = Deadline.after(5, clock=clock)
    failed = ScriptedFuture[str](clock, ready_at=0, exception=Timeout("boom"))
    pending = ScriptedFuture[str](clock)

    with pytest.raises(Timeout) as exc_info:
        get_all([failed, pending], deadline=deadline)

    assert not isinstance(exc_info.value, DeadlineExceeded)
    assert str(exc_info.value) == "boom"
    # A failing future does not consume the shared waiting budget...
    assert clock.now == 0
    assert deadline.remaining == 5.0
    # ...and it keeps raising its own business result on every read.
    with pytest.raises(Timeout, match="boom"):
        failed.get(timeout=0)

    # The end of the waiting budget is still reported separately afterwards.
    with pytest.raises(DeadlineExceeded) as exhausted:
        get_all([pending], deadline=deadline)
    assert exhausted.value.unfinished == [pending]
    assert clock.now == 5


def test_relative_timeout_keeps_the_per_future_behavior() -> None:
    clock = FakeClock()
    first = ScriptedFuture[str](clock)  # Never completes.
    second = ScriptedFuture[str](clock, ready_at=6, value="B")

    with pytest.raises(Timeout) as exc_info:
        get_all([first, second], timeout=10)

    assert not isinstance(exc_info.value, DeadlineExceeded)
    # Every future gets the full per-call timeout, and the collection stops
    # at the first failure without touching the rest.
    assert first.waits == [10.0]
    assert second.waits == []
    assert clock.now == 10

    # The second future still gets its own independent timeout budget.
    assert second.get(timeout=10) == "B"
    assert second.waits == [10.0]
    assert clock.now == 10


def test_timeout_and_deadline_cannot_be_combined() -> None:
    clock = FakeClock()
    deadline = Deadline.after(1, clock=clock)
    future = ScriptedFuture[str](clock)

    with pytest.raises(ValueError, match=r"timeout.*deadline"):
        get_all([future], timeout=1, deadline=deadline)
    with pytest.raises(ValueError, match=r"timeout.*deadline"):
        future.get(timeout=1, deadline=deadline)


def test_get_all_returns_results_in_input_order() -> None:
    clock = FakeClock()
    deadline = Deadline.after(10, clock=clock)
    futures = [
        ScriptedFuture[str](clock, ready_at=2, value="A"),
        ScriptedFuture[str](clock, ready_at=1, value="B"),
        ScriptedFuture[str](clock, ready_at=3, value="C"),
    ]

    assert get_all(futures, deadline=deadline) == ["A", "B", "C"]
    assert get_all([], deadline=deadline) == []
    assert clock.now == 3


def test_deadline_reports_remaining_budget_and_expiry_from_its_clock() -> None:
    clock = FakeClock()
    deadline = Deadline.after(5, clock=clock)

    assert deadline.when == 5
    assert deadline.clock is clock
    assert deadline.remaining == 5.0
    assert deadline.is_expired is False

    clock.advance(3)
    assert deadline.remaining == 2.0
    assert deadline.is_expired is False

    clock.advance(2)
    assert deadline.remaining == 0.0
    assert deadline.is_expired is True

    clock.advance(4)
    assert deadline.remaining == 0.0  # Never goes negative.
    assert deadline.is_expired is True


def test_deadline_at_uses_an_absolute_time() -> None:
    clock = FakeClock(10)
    deadline = Deadline.at(12, clock=clock)

    assert deadline.when == 12
    assert deadline.remaining == 2.0
    assert deadline.is_expired is False

    clock.advance(2)
    assert deadline.remaining == 0.0
    assert deadline.is_expired is True


def test_deadline_defaults_to_the_monotonic_clock() -> None:
    deadline = Deadline.after(1)

    assert deadline.clock is time.monotonic
    assert deadline.is_expired is False
    assert 0 < deadline.remaining <= 1
    assert repr(deadline).startswith("<pykka.Deadline:")


def test_threading_future_honors_a_deadline_and_keeps_partial_results() -> None:
    first = ThreadingFuture[str]()
    second = ThreadingFuture[str]()
    first.set("A")
    deadline = Deadline.after(2)

    with pytest.raises(DeadlineExceeded) as exc_info:
        get_all([first, second], deadline=deadline)

    exc = exc_info.value
    assert exc.results == ["A"]
    assert exc.unfinished == [second]
    assert exc.deadline is deadline

    # Budget exhaustion does not cancel or modify the underlying futures.
    second.set("B")
    assert second.get(timeout=1) == "B"
    assert first.get(timeout=0) == "A"


def test_threading_future_get_raises_on_an_expired_deadline() -> None:
    future = ThreadingFuture[str]()
    # A monotonic clock reading of zero is always in the past.
    deadline = Deadline.at(0.0)
    assert deadline.is_expired

    with pytest.raises(Timeout) as exc_info:
        future.get(deadline=deadline)
    assert not isinstance(exc_info.value, DeadlineExceeded)

    with pytest.raises(ValueError, match=r"timeout.*deadline"):
        future.get(timeout=1, deadline=deadline)


def test_get_hook_receives_the_remaining_deadline_budget() -> None:
    clock = FakeClock()
    deadline = Deadline.after(5, clock=clock)
    seen: list[float | None] = []

    def hook(timeout: float | None) -> float:
        seen.append(timeout)
        assert timeout is not None
        return timeout

    future = ThreadingFuture[float]()
    future.set_get_hook(hook)
    clock.advance(3)

    assert future.get(deadline=deadline) == 2.0
    assert seen == [2.0]
    # The hook result is cached, as with regular timeout-based gets.
    assert future.get(deadline=deadline) == 2.0
    assert seen == [2.0]


def _set_after(future: ThreadingFuture[str], value: str, delay: float) -> None:
    time.sleep(delay)
    future.set(value)


def test_real_threading_futures_share_one_deadline_budget_end_to_end() -> None:
    first = ThreadingFuture[str]()
    second = ThreadingFuture[str]()
    # The first result arrives in 0.1s; the second needs longer than the
    # whole 0.4s budget.
    threading.Thread(target=_set_after, args=(first, "A", 0.1), daemon=True).start()
    threading.Thread(target=_set_after, args=(second, "B", 0.8), daemon=True).start()
    deadline = Deadline.after(0.4)

    started = time.monotonic()
    with pytest.raises(DeadlineExceeded) as exc_info:
        get_all([first, second], deadline=deadline)
    elapsed = time.monotonic() - started

    # The collection stops at the deadline, not at the second future's delay.
    assert 0.35 <= elapsed < 0.7
    assert exc_info.value.results == ["A"]
    assert exc_info.value.unfinished == [second]

    # Nothing was cancelled: the original caller can still wait out B.
    assert second.get(timeout=2) == "B"
    assert first.get(timeout=0) == "A"
