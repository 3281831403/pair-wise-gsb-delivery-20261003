# SPDX-License-Identifier: MIT
# Copyright (c) 2019-2026 Martijn Pieters
# Licensed under the MIT license as detailed in LICENSE.txt

from __future__ import annotations

import asyncio
import os
import sys
import warnings
from contextlib import AbstractAsyncContextManager
from functools import partial
from heapq import heapify, heappop, heappush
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


class AsyncLimiter(AbstractAsyncContextManager[None]):
    """A leaky bucket rate limiter.

    This is an :ref:`asynchronous context manager <async-context-managers>`;
    when used with :keyword:`async with`, entering the context acquires
    capacity::

        limiter = AsyncLimiter(10)
        for foo in bar:
            async with limiter:
                # process foo elements at 10 items per minute

    :param max_rate: Allow up to `max_rate` / `time_period` acquisitions before
       blocking.
    :param time_period: duration, in seconds, of the time period in which to
       limit the rate. Note that up to `max_rate` acquisitions are allowed
       within this time period in a burst.
    :param yield_passes: Optional bounded-overtaking budget for mixed request
       sizes. When given a non-negative integer (the default is ``1``), the
       scheduler protects the oldest waiting request (the head of the queue):
       while that request cannot yet be satisfied, smaller requests that can
       complete with capacity that has since leaked out may overtake it at
       most ``yield_passes`` times per protected head epoch. Once the budget
       is spent, freed capacity is reserved for the waiting head instead of
       being taken by another immediately completable small request. Use
       ``0`` for strict first-in-first-out head protection. Pass ``None`` to
       select the original amount-priority scheduling, which always serves the
       smallest requested amount first and can let a steady stream of small
       requests starve a large one.

    """

    __slots__ = (
        "_event_loop",
        "_last_check",
        "_level",
        "_next_count",
        "_rate_per_sec",
        "_waiters",
        "_waker_handle",
        "_yield_head_seq",
        "_yield_used",
        "max_rate",
        "time_period",
        "yield_passes",
    )

    max_rate: float  #: The configured `max_rate` value for this limiter.
    time_period: float  #: The configured `time_period` value for this limiter.
    yield_passes: (
        int | None
    )  #: Configured bounded-overtaking budget, or ``None`` for amount priority.

    def __init__(
        self,
        max_rate: float,
        time_period: float = 60,
        *,
        yield_passes: int | None = 1,
    ) -> None:
        if yield_passes is not None and (
            isinstance(yield_passes, bool)
            or not isinstance(yield_passes, int)
            or yield_passes < 0
        ):
            raise ValueError("yield_passes must be a non-negative integer or None")
        self.max_rate = max_rate
        self.time_period = time_period
        self.yield_passes = yield_passes
        self._rate_per_sec = max_rate / time_period
        self._level = 0.0
        self._last_check = 0.0

        # timer until next waiter can resume
        self._waker_handle: asyncio.TimerHandle | None = None
        # min-heap with (amount requested, order, future) for waiting tasks
        self._waiters: list[tuple[float, int, asyncio.Future[None]]] = []
        # counter used to order waiting tasks
        self._next_count = partial(next, count())
        # number of overtaking passes spent in the current protected-head epoch
        self._yield_used = 0
        # enqueue order counter of the currently protected queue head
        self._yield_head_seq: int | None = None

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
                self._yield_used = 0
                self._yield_head_seq = None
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
        self._last_check = now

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
        if not 0 <= amount <= self.max_rate:
            raise ValueError(
                "Amount must be a number between 0 and the maximum capacity"
            )

        loop = self._loop
        # ``has_waited`` marks a request that was released by the scheduler.
        # A fresh arrival in bounded-yield mode joins the queue whenever other
        # requests are waiting, so a bare capacity probe cannot let it bypass
        # the pass budget and the reservation for the protected head.
        has_waited = False
        while True:
            if has_waited or amount == 0:
                # The scheduler already applied the policy when waking this
                # request; just confirm the bucket still has room. Zero-amount
                # requests never need to wait.
                can_acquire = self.has_capacity(amount)
            elif self.yield_passes is not None and self._waiters:
                # Contention present: enqueue and let ``_wake_next`` decide
                # whether this request may overtake the protected head.
                can_acquire = False
            else:
                can_acquire = self.has_capacity(amount)
            if can_acquire:
                break

            # Add a future to the _waiters heapq to be notified when capacity
            # has come up. The future callback uses call_soon so other tasks
            # are checked *after* completing capacity acquisition in this task.
            fut = loop.create_future()
            fut.add_done_callback(partial(loop.call_soon, self._wake_next))
            heappush(self._waiters, (amount, self._next_count(), fut))
            self._wake_next()
            await fut
            has_waited = True

        self._level += amount
        # reset the waker to account for the new, lower level.
        self._wake_next()

    def _wake_next(self, *_args: object) -> None:
        """Wake the next waiting future or (re)arm the timer.

        Dispatches to the scheduling policy selected by :attr:`yield_passes`:
        ``None`` keeps the original amount-priority heap ordering, while an
        integer enables the bounded-overtaking policy.
        """
        yield_passes = self.yield_passes
        if yield_passes is None:
            self._wake_next_amount()
        else:
            self._wake_next_yield(yield_passes)

    def _wake_next_amount(self) -> None:
        """Original scheduling: always service the smallest requested amount."""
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

    def _release_waiter(self, entry: tuple[float, int, asyncio.Future[None]]) -> None:
        """Remove a granted waiter and resolve its future exactly once."""
        heap = self._waiters
        heap.remove(entry)
        heapify(heap)
        entry[-1].set_result(None)
        # fut.set_result triggers another _wake_next call via its callback

    def _wake_next_yield(self, yield_passes: int) -> None:
        """Bounded-overtaking scheduling with a protected queue head.

        The oldest live waiter (by enqueue order) is the protected head. While
        that head cannot yet be satisfied, later requests that can complete
        with the currently leaked capacity may overtake it, but only up to
        ``yield_passes`` times per protected-head epoch. Once the budget is
        spent, freed capacity is reserved for the head. Cancelled entries are
        swept from the whole queue so they no longer hold a position or the
        reservation, and removing a head starts a fresh epoch immediately.
        """
        heap, handle, self._waker_handle = self._waiters, self._waker_handle, None
        if handle is not None:
            handle.cancel()

        # Drop finished/cancelled entries anywhere in the queue; repeated
        # evaluations must not count a cancelled wait as a yielded pass.
        live = [entry for entry in heap if not entry[-1].done()]
        if len(live) != len(heap):
            heap[:] = live
            heapify(heap)

        if not heap:
            # nothing left waiting; reset accounting for the next wave
            self._yield_used = 0
            self._yield_head_seq = None
            return

        self._leak()

        head = min(heap, key=lambda entry: entry[1])
        head_seq = head[1]
        if self._yield_head_seq != head_seq:
            # The previous head was granted or cancelled; a new epoch starts.
            self._yield_head_seq = head_seq
            self._yield_used = 0

        head_amount = head[0]
        head_needed = head_amount - self.max_rate + self._level
        if head_needed <= 0:
            # The protected head can complete now; it always goes first.
            self._release_waiter(head)
            return

        # The head still needs more capacity. Spend a yield only on a later
        # request that can actually be granted right now; the counter moves
        # once here, when the real grant happens, so re-triggered checks cannot
        # count the same pass repeatedly.
        if self._yield_used < yield_passes:
            completable = [
                entry
                for entry in heap
                if entry[1] != head_seq and entry[0] - self.max_rate + self._level <= 0
            ]
            if completable:
                overtaken = min(completable, key=lambda entry: entry[1])
                self._yield_used += 1
                self._release_waiter(overtaken)
                return

        # Arm for the earliest event that changes the schedule: the protected
        # head becoming satisfiable, or - while the pass budget remains - the
        # first later request becoming completable from leaking capacity.
        next_needed = head_needed
        if self._yield_used < yield_passes:
            for amount, seq, _future in heap:
                if seq == head_seq:
                    continue
                needed = amount - self.max_rate + self._level
                if needed > 0:
                    next_needed = min(next_needed, needed)
        wake_next_at = self._last_check + next_needed / self._rate_per_sec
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
