# SPDX-License-Identifier: MIT
# Copyright (c) 2019-2026 Martijn Pieters
# Licensed under the MIT license as detailed in LICENSE.txt

from __future__ import annotations

import asyncio
import os
import sys
import warnings
from collections import deque
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from functools import partial
from heapq import heappop, heappush
from itertools import count
from types import TracebackType

LIMITER_REUSED_ACROSS_LOOPS_WARNING = (
    "This AsyncLimiter instance is being re-used across loops. Please create "
    "a new limiter per event loop as re-use can lead to undefined behaviour."
)

if sys.version_info >= (3, 12):  # pragma: no cover
    _warn_reuse = partial(
        warnings.warn,
        message=LIMITER_REUSED_ACROSS_LOOPS_WARNING,
        category=RuntimeWarning,
        skip_file_prefixes=(os.path.dirname(__file__),),
    )
else:  # pragma: no cover
    # no support for dynamic stack levels, disable stack location
    _warn_reuse = partial(
        warnings.warn,
        message=LIMITER_REUSED_ACROSS_LOOPS_WARNING,
        category=RuntimeWarning,
        stacklevel=0,
    )


class _BucketEntry:
    """Bookkeeping for a single acquisition, for FIFO leak attribution."""

    __slots__ = ("remaining",)

    def __init__(self, amount: float) -> None:
        # how much of this acquisition has not yet dripped out of the bucket
        self.remaining = amount


@dataclass(frozen=True)
class ReservationResult:
    """The outcome of settling or cancelling a :class:`Reservation`.

    Instances are immutable and can be inspected at any time; repeated
    settlement attempts return the same result object.

    """

    amount: float  #: The total reserved amount.
    used: float  #: The amount kept in the bucket as actually used.
    returned: float  #: The unused, not-yet-leaked amount handed back.
    leaked: float  #: The amount that had already dripped out before closing.
    cancelled: bool  #: True if the reservation was cancelled, not settled.


class Reservation:
    """A reserved amount of limiter capacity, to be settled against actual use.

    Returned by :meth:`AsyncLimiter.reserve`. Call :meth:`settle` with the
    actually used amount once known, or :meth:`cancel` to release the
    reservation entirely. Either keeps the used part in the bucket and
    immediately returns the part that was neither used nor already leaked,
    so other tasks can acquire it sooner.

    Only the first call to :meth:`settle` or :meth:`cancel` takes effect;
    subsequent calls return the same :class:`ReservationResult` without
    changing the limiter again.

    """

    __slots__ = ("_entry", "_limiter", "_result", "amount")

    amount: float  #: The total reserved amount.

    def __init__(
        self, limiter: AsyncLimiter, entry: _BucketEntry, amount: float
    ) -> None:
        self._limiter = limiter
        self._entry: _BucketEntry | None = entry
        self.amount = amount
        self._result: ReservationResult | None = None

    @property
    def pending(self) -> bool:
        """Whether the reservation is still open."""
        return self._result is None

    @property
    def result(self) -> ReservationResult | None:
        """The settlement result, or ``None`` while still pending."""
        return self._result

    @property
    def leaked(self) -> float:
        """How much of the reservation has dripped out of the bucket.

        While pending, this reflects the state as of the last time the
        limiter leaked; once closed, the value frozen in the result.

        """
        if self._result is not None:
            return self._result.leaked
        entry = self._entry
        assert entry is not None
        return self.amount - entry.remaining

    @property
    def remaining(self) -> float:
        """How much of the reservation is still held in the bucket."""
        if self._result is not None:
            return 0.0
        entry = self._entry
        assert entry is not None
        return entry.remaining

    def settle(self, used: float) -> ReservationResult:
        """Settle the reservation against the actually used amount.

        Keeps `used` (capped at what has not yet leaked) in the bucket and
        returns the unused remainder to the limiter. Capacity that already
        dripped out can no longer be counted towards `used`.

        :param used: How much of the reservation was actually consumed.
        :exception: Raises :exc:`ValueError` if `used` is not a number
           between zero and the reserved amount, inclusive.

        """
        if self._result is not None:
            return self._result
        if not 0 <= used <= self.amount:
            raise ValueError(
                "Used amount must be a number between 0 and the reserved amount"
            )
        return self._finalize(used, cancelled=False)

    def cancel(self) -> ReservationResult:
        """Cancel the reservation, returning everything not yet leaked."""
        if self._result is not None:
            return self._result
        return self._finalize(0.0, cancelled=True)

    def _finalize(self, used: float, cancelled: bool) -> ReservationResult:
        limiter = self._limiter
        limiter._leak()
        entry = self._entry
        assert entry is not None
        remaining = entry.remaining
        kept = min(used, remaining)
        returned = remaining - kept
        entry.remaining = kept
        limiter._level = max(limiter._level - returned, 0.0)
        # the kept part stays in the bucket as an anonymous entry
        self._entry = None
        self._result = result = ReservationResult(
            amount=self.amount,
            used=kept,
            returned=returned,
            leaked=self.amount - remaining,
            cancelled=cancelled,
        )
        # the returned capacity may be enough to resume a waiting task
        limiter._wake_next()
        return result


class AsyncLimiter(AbstractAsyncContextManager[None]):
    """A leaky bucket rate limiter.

    This is an :ref:`asynchronous context manager <async-context-managers>`;
    when used with :keyword:`async with`, entering the context acquires
    capacity::

        limiter = AsyncLimiter(10)
        for foo in bar:
            async with limiter:
                # process foo elements at 10 items per minute

    Use :meth:`reserve` instead of :meth:`acquire` when the actual amount
    only becomes known later; settling the reservation then hands unused
    capacity back to the limiter.

    :param max_rate: Allow up to `max_rate` / `time_period` acquisitions before
       blocking.
    :param time_period: duration, in seconds, of the time period in which to
       limit the rate. Note that up to `max_rate` acquisitions are allowed
       within this time period in a burst.

    """

    __slots__ = (
        "_entries",
        "_event_loop",
        "_last_check",
        "_level",
        "_next_count",
        "_rate_per_sec",
        "_waiters",
        "_waker_handle",
        "max_rate",
        "time_period",
    )

    max_rate: float  #: The configured `max_rate` value for this limiter.
    time_period: float  #: The configured `time_period` value for this limiter.

    def __init__(self, max_rate: float, time_period: float = 60) -> None:
        self.max_rate = max_rate
        self.time_period = time_period
        self._rate_per_sec = max_rate / time_period
        self._level = 0.0
        self._last_check = 0.0
        # acquisitions not yet fully leaked, oldest first
        self._entries: deque[_BucketEntry] = deque()

        # timer until next waiter can resume
        self._waker_handle: asyncio.TimerHandle | None = None
        # min-heap with (amount requested, order, future) for waiting tasks
        self._waiters: list[tuple[float, int, asyncio.Future[None]]] = []
        # counter used to order waiting tasks
        self._next_count = partial(next, count())

    @property
    def _loop(self) -> asyncio.AbstractEventLoop:
        self._event_loop: asyncio.AbstractEventLoop
        try:
            loop = self._event_loop
            if loop.is_closed():
                # limiter is being reused across loops; make a best-effort
                # attempt at recovery. Existing waiters are ditched, with
                # the assumption that they are no longer viable.
                loop = self._event_loop = asyncio.get_running_loop()
                self._waiters = [
                    (amt, cnt, fut)
                    for amt, cnt, fut in self._waiters
                    if fut.get_loop() == loop
                ]
                _warn_reuse()

        except AttributeError:
            loop = self._event_loop = asyncio.get_running_loop()
        return loop

    def _leak(self) -> None:
        """Drip out capacity from the bucket."""
        now = self._loop.time()
        if self._level:
            # drip out enough level for the elapsed time since
            # we last checked
            elapsed = now - self._last_check
            decrement = elapsed * self._rate_per_sec
            self._level = max(self._level - decrement, 0)
            self._drain_entries(decrement)
        self._last_check = now

    def _drain_entries(self, decrement: float) -> None:
        """Attribute dripped-out capacity to acquisitions, oldest first."""
        entries = self._entries
        while entries:
            first = entries[0]
            if first.remaining <= decrement:
                decrement -= first.remaining
                entries.popleft()
            else:
                first.remaining -= decrement
                break

    def has_capacity(self, amount: float = 1) -> bool:
        """Check if there is enough capacity remaining in the limiter.

        :param amount: How much capacity you need to be available.

        """
        self._leak()
        return self._level + amount <= self.max_rate

    async def acquire(self, amount: float = 1) -> None:
        """Acquire capacity in the limiter.

        If the limit has been reached, blocks until enough capacity has been
        freed before returning.

        :param amount: How much capacity you need to be available.
        :exception: Raises :exc:`ValueError` if `amount` is not a number
           between zero and :attr:`max_rate`, inclusive.

        """
        await self._acquire_entry(amount)

    async def reserve(self, amount: float = 1) -> Reservation:
        """Reserve capacity in the limiter, to be settled against actual use.

        Like :meth:`acquire`, blocks until enough capacity has been freed
        before returning, but hands back a :class:`Reservation`. Settle the
        reservation once the actual usage is known to return the unused,
        not-yet-leaked remainder to the limiter.

        :param amount: How much capacity you need to be available.
        :exception: Raises :exc:`ValueError` if `amount` is not a number
           between zero and :attr:`max_rate`, inclusive.

        """
        return Reservation(self, await self._acquire_entry(amount), amount)

    async def _acquire_entry(self, amount: float) -> _BucketEntry:
        if not 0 <= amount <= self.max_rate:
            raise ValueError(
                "Amount must be a number between 0 and the maximum capacity"
            )

        loop = self._loop
        while not self.has_capacity(amount):
            # Add a future to the _waiters heapq to be notified when capacity
            # has come up. The future callback uses call_soon so other tasks
            # are checked *after* completing capacity acquisition in this task.
            fut = loop.create_future()
            fut.add_done_callback(partial(loop.call_soon, self._wake_next))
            heappush(self._waiters, (amount, self._next_count(), fut))
            self._wake_next()
            await fut

        self._level += amount
        entry = _BucketEntry(amount)
        self._entries.append(entry)
        # reset the waker to account for the new, lower level.
        self._wake_next()
        return entry

    def _wake_next(self, *_args: object) -> None:
        """Wake the next waiting future or set a timer."""
        # clear timer and any cancelled futures at the top of the heap
        heap, handle, self._waker_handle = self._waiters, self._waker_handle, None
        if handle is not None:
            handle.cancel()
        while heap and heap[0][-1].done():
            heappop(heap)

        if not heap:
            # nothing left waiting
            return

        amount, _, fut = heap[0]
        self._leak()
        needed = amount - self.max_rate + self._level
        if needed <= 0:
            heappop(heap)
            fut.set_result(None)
            # fut.set_result triggers another _wake_next call
            return

        wake_next_at = self._last_check + (1 / self._rate_per_sec * needed)
        self._waker_handle = self._loop.call_at(wake_next_at, self._wake_next)

    def __repr__(self) -> str:  # pragma: no cover
        args = f"max_rate={self.max_rate!r}, time_period={self.time_period!r}"
        state = f"level: {self._level:f}, waiters: {len(self._waiters)}"
        if (handle := self._waker_handle) and not handle.cancelled():
            microseconds = int((handle.when() - self._loop.time()) * 10**6)
            if microseconds > 0:
                state += f", waking in {microseconds} \N{MICRO SIGN}s"
        return f"<AsyncLimiter({args}) at {id(self):#x} [{state}]>"

    async def __aenter__(self) -> None:
        await self.acquire()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        pass
