from __future__ import annotations

import asyncio
import importlib.metadata
import sys
import threading
from asyncio import QueueEmpty as AsyncQueueEmpty
from asyncio import QueueFull as AsyncQueueFull
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from heapq import heapify, heappop, heappush
from itertools import count
from queue import Empty as SyncQueueEmpty
from queue import Full as SyncQueueFull
from time import monotonic
from typing import Any, Generic, Protocol, TypeVar, cast

if sys.version_info >= (3, 13):
    from asyncio import QueueShutDown as AsyncQueueShutDown
    from queue import ShutDown as SyncQueueShutDown
else:
    # Python 3.11-3.12 stdlib queues have no shutdown support,
    # provide compatible replacements.

    class AsyncQueueShutDown(Exception):
        """Raised when put/get is called on a shut-down async queue."""

    class SyncQueueShutDown(Exception):
        """Raised when put/get is called on a shut-down sync queue."""


__version__ = importlib.metadata.version("janus")
__all__ = (
    "Queue",
    "PriorityQueue",
    "LifoQueue",
    "SyncQueue",
    "SyncQueueEmpty",
    "SyncQueueFull",
    "SyncQueueShutDown",
    "AsyncQueue",
    "AsyncQueueEmpty",
    "AsyncQueueFull",
    "AsyncQueueShutDown",
    "BaseQueue",
    "PriorityReceipt",
    "PriorityRegistration",
    "PriorityTicket",
    "PriorityHandle",
    "PriorityStatus",
    "PriorityChangeKind",
    "PriorityIdentityEvent",
    "PriorityUpdateResult",
)


class SupportsLT(Protocol):
    def __lt__(self, other: Any) -> bool: ...


class SupportsGT(Protocol):
    def __gt__(self, other: Any) -> bool: ...


RichComparableT = TypeVar("RichComparableT", bound=SupportsGT | SupportsLT)

T = TypeVar("T")
OptFloat = float | None


def _normalize_priority_registration(
    priority: Any,
    item: Any | None,
    key: Any | None,
    identity: Any | None,
) -> tuple[Any, Any, Any | None]:
    if item is None and isinstance(priority, tuple) and len(priority) == 2:
        priority, item = priority
    if key is None:
        key = identity
    return priority, item, key


def _registration_identity(
    parent: Queue[Any], key: Any | None
) -> PriorityReceipt[Any] | None:
    if key is None:
        return None
    getter = getattr(parent, "_get_active_priority_identity", None)
    if getter is None:
        return None
    return getter(key)


class BaseQueue(Protocol[T]):
    @property
    def maxsize(self) -> int: ...

    @property
    def closed(self) -> bool: ...

    def task_done(self) -> None: ...

    def qsize(self) -> int: ...

    @property
    def unfinished_tasks(self) -> int: ...

    def empty(self) -> bool: ...

    def full(self) -> bool: ...

    def put_nowait(self, item: T) -> None: ...

    def get_nowait(self) -> T: ...

    def shutdown(self, immediate: bool = False) -> None: ...


class SyncQueue(BaseQueue[T], Protocol[T]):
    def put(self, item: T, block: bool = True, timeout: OptFloat = None) -> None: ...

    def get(self, block: bool = True, timeout: OptFloat = None) -> T: ...

    def join(self) -> None: ...


class AsyncQueue(BaseQueue[T], Protocol[T]):
    async def put(self, item: T) -> None: ...

    async def get(self) -> T: ...

    async def join(self) -> None: ...


class Queue(Generic[T]):
    _loop: asyncio.AbstractEventLoop | None = None

    def __init__(self, maxsize: int = 0) -> None:
        self._maxsize = maxsize
        self._is_shutdown = False

        self._init(maxsize)

        self._unfinished_tasks = 0

        self._sync_mutex = threading.Lock()
        self._sync_not_empty = threading.Condition(self._sync_mutex)
        self._sync_not_empty_waiting = 0
        self._sync_not_full = threading.Condition(self._sync_mutex)
        self._sync_not_full_waiting = 0
        self._sync_tasks_done = threading.Condition(self._sync_mutex)
        self._sync_tasks_done_waiting = 0

        self._async_mutex = asyncio.Lock()
        self._async_not_empty = asyncio.Condition(self._async_mutex)
        self._async_not_empty_waiting = 0
        self._async_not_full = asyncio.Condition(self._async_mutex)
        self._async_not_full_waiting = 0
        self._async_tasks_done = asyncio.Condition(self._async_mutex)
        self._async_tasks_done_waiting = 0

        self._pending: deque[asyncio.Future[None]] = deque()

        self._sync_queue = _SyncQueueProxy(self)
        self._async_queue = _AsyncQueueProxy(self)

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        # Warning!
        # The function should be called when self._sync_mutex is locked,
        # otherwise the code is not thread-safe
        loop = asyncio.get_running_loop()

        if self._loop is None:
            self._loop = loop
        if loop is not self._loop:
            raise RuntimeError(f"{self!r} is bound to a different event loop")
        return loop

    def shutdown(self, immediate: bool = False) -> None:
        """Shut-down the queue, making queue gets and puts raise an exception.

        By default, gets will only raise once the queue is empty. Set
        'immediate' to True to make gets raise immediately instead.

        All blocked callers of put() and get() will be unblocked. If
        'immediate', a task is marked as done for each item remaining in
        the queue, which may unblock callers of join().

        The raise exception is SyncQueueShutDown for sync api and AsyncQueueShutDown
        for async one.
        """
        with self._sync_mutex:
            self._is_shutdown = True
            if immediate:
                while self._qsize():
                    self._discard_item()
                    if self._unfinished_tasks > 0:
                        self._unfinished_tasks -= 1
                # release all blocked threads in `join()`
                if self._sync_tasks_done_waiting:
                    self._sync_tasks_done.notify_all()
                if self._async_tasks_done_waiting:
                    self._notify_async(self._async_tasks_done.notify_all)
            # All getters need to re-check queue-empty to raise ShutDown
            if self._sync_not_empty_waiting:
                self._sync_not_empty.notify_all()
            if self._sync_not_full_waiting:
                self._sync_not_full.notify_all()
            if self._async_not_empty_waiting:
                self._notify_async(self._async_not_empty.notify_all)
            if self._async_not_full_waiting:
                self._notify_async(self._async_not_full.notify_all)

    def close(self) -> None:
        """Close the queue.

        The method is a shortcut for .shutdown(immediate=True)
        """
        self.shutdown(immediate=True)

    async def wait_closed(self) -> None:
        """Wait for finishing all pending activities"""
        # should be called from loop after close().
        # Nobody should put/get at this point,
        # so lock acquiring is not required
        if not self._is_shutdown:
            raise RuntimeError("Waiting for non-closed queue")
        # give a chance for the task-done callbacks
        # of async tasks created inside
        # _notify_async()
        # methods to be executed.
        await asyncio.sleep(0)
        if not self._pending:
            return
        await asyncio.wait(self._pending)

    async def aclose(self) -> None:
        """Shutdown the queue and wait for actual shutting down"""
        self.close()
        await self.wait_closed()

    @property
    def closed(self) -> bool:
        return self._is_shutdown and not self._pending

    @property
    def maxsize(self) -> int:
        return self._maxsize

    @property
    def sync_q(self) -> "_SyncQueueProxy[T]":
        return self._sync_queue

    @property
    def async_q(self) -> "_AsyncQueueProxy[T]":
        return self._async_queue

    # Override these methods to implement other queue organizations
    # (e.g. stack or priority queue).
    # These will only be called with appropriate locks held

    def _init(self, maxsize: int) -> None:
        self._queue: deque[T] = deque()

    def _qsize(self) -> int:
        return len(self._queue)

    # Put a new item in the queue
    def _put(self, item: T) -> None:
        self._queue.append(item)

    # Get an item from the queue
    def _get(self) -> T:
        return self._queue.popleft()

    # Remove an item during immediate shutdown.  The default organization
    # treats this exactly like a normal retrieval; priority queues use the
    # hook to distinguish discarded registrations from claimed ones.
    def _discard_item(self) -> T:
        return self._get()

    def _put_internal(self, item: T) -> None:
        self._put(item)
        self._unfinished_tasks += 1

    async def _do_async_notifier(self, method: Callable[[], None]) -> None:
        async with self._async_mutex:
            method()

    def _setup_async_notifier(
        self, loop: asyncio.AbstractEventLoop, method: Callable[[], None]
    ) -> None:
        task = loop.create_task(self._do_async_notifier(method))
        task.add_done_callback(self._pending.remove)
        self._pending.append(task)

    def _notify_async(self, method: Callable[[], None]) -> None:
        # Warning!
        # The function should be called when self._sync_mutex is locked,
        # otherwise the code is not thread-safe
        loop = self._loop
        if loop is None or loop.is_closed():
            # async API is not available, nothing to notify
            return
        loop.call_soon_threadsafe(self._setup_async_notifier, loop, method)


class _SyncQueueProxy(SyncQueue[T]):
    """Create a queue object with a given maximum size.

    If maxsize is <= 0, the queue size is infinite.
    """

    def __init__(self, parent: Queue[T]):
        self._parent = parent

    @property
    def maxsize(self) -> int:
        return self._parent._maxsize

    @property
    def closed(self) -> bool:
        return self._parent.closed

    def task_done(self) -> None:
        """Indicate that a formerly enqueued task is complete.

        Used by Queue consumer threads.  For each get() used to fetch a task,
        a subsequent call to task_done() tells the queue that the processing
        on the task is complete.

        If a join() is currently blocking, it will resume when all items
        have been processed (meaning that a task_done() call was received
        for every item that had been put() into the queue).

        Raises a ValueError if called more times than there were items
        placed in the queue.
        """
        parent = self._parent
        with parent._sync_tasks_done:
            unfinished = parent._unfinished_tasks - 1
            if unfinished <= 0:
                if unfinished < 0:
                    raise ValueError("task_done() called too many times")
                if parent._sync_tasks_done_waiting:
                    parent._sync_tasks_done.notify_all()
                if parent._async_tasks_done_waiting:
                    parent._notify_async(parent._async_tasks_done.notify_all)
            parent._unfinished_tasks = unfinished

    def join(self) -> None:
        """Blocks until all items in the Queue have been gotten and processed.

        The count of unfinished tasks goes up whenever an item is added to the
        queue. The count goes down whenever a consumer thread calls task_done()
        to indicate the item was retrieved and all work on it is complete.

        When the count of unfinished tasks drops to zero, join() unblocks.
        """
        parent = self._parent
        with parent._sync_tasks_done:
            while parent._unfinished_tasks:
                parent._sync_tasks_done_waiting += 1
                try:
                    parent._sync_tasks_done.wait()
                finally:
                    parent._sync_tasks_done_waiting -= 1

    def qsize(self) -> int:
        """Return the approximate size of the queue (not reliable!)."""
        return self._parent._qsize()

    @property
    def unfinished_tasks(self) -> int:
        """Return the number of unfinished tasks."""
        return self._parent._unfinished_tasks

    def empty(self) -> bool:
        """Return True if the queue is empty, False otherwise (not reliable!).

        This method is likely to be removed at some point.  Use qsize() == 0
        as a direct substitute, but be aware that either approach risks a race
        condition where a queue can grow before the result of empty() or
        qsize() can be used.

        To create code that needs to wait for all queued tasks to be
        completed, the preferred technique is to use the join() method.
        """
        return not self._parent._qsize()

    def full(self) -> bool:
        """Return True if the queue is full, False otherwise (not reliable!).

        This method is likely to be removed at some point.  Use qsize() >= n
        as a direct substitute, but be aware that either approach risks a race
        condition where a queue can shrink before the result of full() or
        qsize() can be used.
        """
        parent = self._parent
        return 0 < parent._maxsize <= parent._qsize()

    def put(self, item: T, block: bool = True, timeout: OptFloat = None) -> None:
        """Put an item into the queue.

        If optional args 'block' is true and 'timeout' is None (the default),
        block if necessary until a free slot is available. If 'timeout' is
        a non-negative number, it blocks at most 'timeout' seconds and raises
        the Full exception if no free slot was available within that time.
        Otherwise ('block' is false), put an item on the queue if a free slot
        is immediately available, else raise the Full exception ('timeout'
        is ignored in that case).
        """
        parent = self._parent
        with parent._sync_not_full:
            if parent._is_shutdown:
                raise SyncQueueShutDown
            if parent._maxsize > 0:
                if not block:
                    if parent._qsize() >= parent._maxsize:
                        raise SyncQueueFull
                elif timeout is None:
                    while parent._qsize() >= parent._maxsize:
                        parent._sync_not_full_waiting += 1
                        try:
                            parent._sync_not_full.wait()
                        finally:
                            parent._sync_not_full_waiting -= 1
                        if parent._is_shutdown:
                            raise SyncQueueShutDown
                elif timeout < 0:
                    raise ValueError("'timeout' must be a non-negative number")
                else:
                    endtime = monotonic() + timeout
                    while parent._qsize() >= parent._maxsize:
                        remaining = endtime - monotonic()
                        if remaining <= 0.0:
                            raise SyncQueueFull
                        parent._sync_not_full_waiting += 1
                        try:
                            parent._sync_not_full.wait(remaining)
                        finally:
                            parent._sync_not_full_waiting -= 1
                        if parent._is_shutdown:
                            raise SyncQueueShutDown
            parent._put_internal(item)
            if parent._sync_not_empty_waiting:
                parent._sync_not_empty.notify()
            if parent._async_not_empty_waiting:
                parent._notify_async(parent._async_not_empty.notify)

    def get(self, block: bool = True, timeout: OptFloat = None) -> T:
        """Remove and return an item from the queue.

        If optional args 'block' is true and 'timeout' is None (the default),
        block if necessary until an item is available. If 'timeout' is
        a non-negative number, it blocks at most 'timeout' seconds and raises
        the Empty exception if no item was available within that time.
        Otherwise ('block' is false), return an item if one is immediately
        available, else raise the Empty exception ('timeout' is ignored
        in that case).
        """
        parent = self._parent
        with parent._sync_not_empty:
            if parent._is_shutdown and not parent._qsize():
                raise SyncQueueShutDown
            if not block:
                if not parent._qsize():
                    raise SyncQueueEmpty
            elif timeout is None:
                while not parent._qsize():
                    parent._sync_not_empty_waiting += 1
                    try:
                        parent._sync_not_empty.wait()
                    finally:
                        parent._sync_not_empty_waiting -= 1
                    if parent._is_shutdown and not parent._qsize():
                        raise SyncQueueShutDown
            elif timeout < 0:
                raise ValueError("'timeout' must be a non-negative number")
            else:
                endtime = monotonic() + timeout
                while not parent._qsize():
                    remaining = endtime - monotonic()
                    if remaining <= 0.0:
                        raise SyncQueueEmpty
                    parent._sync_not_empty_waiting += 1
                    try:
                        parent._sync_not_empty.wait(remaining)
                    finally:
                        parent._sync_not_empty_waiting -= 1
                    if parent._is_shutdown and not parent._qsize():
                        raise SyncQueueShutDown
            item = parent._get()
            if parent._sync_not_full_waiting:
                parent._sync_not_full.notify()
            if parent._async_not_full_waiting:
                parent._notify_async(parent._async_not_full.notify)
            return item

    def put_nowait(self, item: T) -> None:
        """Put an item into the queue without blocking.

        Only enqueue the item if a free slot is immediately available.
        Otherwise raise the Full exception.
        """
        return self.put(item, block=False)

    def register(
        self,
        priority: Any,
        item: T | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
        block: bool = True,
        timeout: OptFloat = None,
    ) -> PriorityReceipt[T]:
        """Register one prioritized work item and return its receipt.

        The receipt is the stable identity used by
        ``PriorityReceipt.update_priority()``.  Registrations without an
        explicit ``key`` remain independent even when their priority and
        payload compare equal.
        """
        priority, normalized_item, key = _normalize_priority_registration(
            priority, item, key, identity
        )
        existing = _registration_identity(self._parent, key)
        if existing is not None:
            existing.resubmit(priority)
            return cast(PriorityReceipt[T], existing)
        receipt = PriorityReceipt(
            cast(Any, self._parent), priority, cast(T, normalized_item), key=key
        )
        try:
            self.put(cast(T, receipt), block=block, timeout=timeout)
        except Exception:
            cast(Any, self._parent)._forget_priority_receipt(receipt)
            raise
        return receipt

    def register_nowait(
        self,
        priority: Any,
        item: T | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
    ) -> PriorityReceipt[T]:
        """Register one prioritized work item without blocking."""
        return self.register(
            priority,
            item,
            key=key,
            identity=identity,
            block=False,
        )

    def register_priority(
        self,
        priority: Any,
        item: T | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
    ) -> PriorityReceipt[T]:
        """Alias for :meth:`register_nowait`."""
        return self.register_nowait(priority, item, key=key, identity=identity)

    def get_nowait(self) -> T:
        """Remove and return an item from the queue without blocking.

        Only get an item if one is immediately available. Otherwise
        raise the Empty exception.
        """
        return self.get(block=False)

    def shutdown(self, immediate: bool = False) -> None:
        """Shut-down the queue, making queue gets and puts raise an exception.

        By default, gets will only raise once the queue is empty. Set
        'immediate' to True to make gets raise immediately instead.

        All blocked callers of put() and get() will be unblocked. If
        'immediate', a task is marked as done for each item remaining in
        the queue, which may unblock callers of join().

        The raise exception is SyncQueueShutDown for sync api and AsyncQueueShutDown
        for async one.
        """
        self._parent.shutdown(immediate)


class _AsyncQueueProxy(AsyncQueue[T]):
    """Create a queue object with a given maximum size.

    If maxsize is <= 0, the queue size is infinite.
    """

    def __init__(self, parent: Queue[T]):
        self._parent = parent

    @property
    def closed(self) -> bool:
        parent = self._parent
        return parent.closed

    def qsize(self) -> int:
        """Number of items in the queue."""
        parent = self._parent
        return parent._qsize()

    @property
    def unfinished_tasks(self) -> int:
        """Return the number of unfinished tasks."""
        parent = self._parent
        return parent._unfinished_tasks

    @property
    def maxsize(self) -> int:
        """Number of items allowed in the queue."""
        parent = self._parent
        return parent._maxsize

    def empty(self) -> bool:
        """Return True if the queue is empty, False otherwise."""
        return self.qsize() == 0

    def full(self) -> bool:
        """Return True if there are maxsize items in the queue.

        Note: if the Queue was initialized with maxsize=0 (the default),
        then full() is never True.
        """
        parent = self._parent
        if parent._maxsize <= 0:
            return False
        else:
            return parent._qsize() >= parent._maxsize

    async def put(self, item: T) -> None:
        """Put an item into the queue.

        Put an item into the queue. If the queue is full, wait until a free
        slot is available before adding item.

        This method is a coroutine.
        """
        parent = self._parent
        async with parent._async_not_full:
            with parent._sync_mutex:
                if parent._is_shutdown:
                    raise AsyncQueueShutDown
                parent._get_loop()  # check the event loop
                while 0 < parent._maxsize <= parent._qsize():
                    parent._async_not_full_waiting += 1
                    parent._sync_mutex.release()
                    try:
                        await parent._async_not_full.wait()
                    finally:
                        parent._sync_mutex.acquire()
                        parent._async_not_full_waiting -= 1
                    if parent._is_shutdown:
                        raise AsyncQueueShutDown

                parent._put_internal(item)
                if parent._async_not_empty_waiting:
                    parent._async_not_empty.notify()
                if parent._sync_not_empty_waiting:
                    parent._sync_not_empty.notify()

    def put_nowait(self, item: T) -> None:
        """Put an item into the queue without blocking.

        If no free slot is immediately available, raise QueueFull.
        """
        parent = self._parent
        with parent._sync_mutex:
            if parent._is_shutdown:
                raise AsyncQueueShutDown

            parent._get_loop()
            if 0 < parent._maxsize <= parent._qsize():
                raise AsyncQueueFull

            parent._put_internal(item)
            if parent._async_not_empty_waiting:
                parent._notify_async(parent._async_not_empty.notify)
            if parent._sync_not_empty_waiting:
                parent._sync_not_empty.notify()

    async def register(
        self,
        priority: Any,
        item: T | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
    ) -> PriorityReceipt[T]:
        """Register one prioritized work item from the event-loop side."""
        priority, normalized_item, key = _normalize_priority_registration(
            priority, item, key, identity
        )
        existing = _registration_identity(self._parent, key)
        if existing is not None:
            existing.resubmit(priority)
            return cast(PriorityReceipt[T], existing)
        receipt = PriorityReceipt(
            cast(Any, self._parent), priority, cast(T, normalized_item), key=key
        )
        try:
            await self.put(cast(T, receipt))
        except Exception:
            cast(Any, self._parent)._forget_priority_receipt(receipt)
            raise
        return receipt

    def register_nowait(
        self,
        priority: Any,
        item: T | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
    ) -> PriorityReceipt[T]:
        """Register one prioritized work item without blocking."""
        priority, normalized_item, key = _normalize_priority_registration(
            priority, item, key, identity
        )
        existing = _registration_identity(self._parent, key)
        if existing is not None:
            existing.resubmit(priority)
            return cast(PriorityReceipt[T], existing)
        receipt = PriorityReceipt(
            cast(Any, self._parent), priority, cast(T, normalized_item), key=key
        )
        try:
            self.put_nowait(cast(T, receipt))
        except Exception:
            cast(Any, self._parent)._forget_priority_receipt(receipt)
            raise
        return receipt

    def register_priority(
        self,
        priority: Any,
        item: T | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
    ) -> PriorityReceipt[T]:
        """Alias for :meth:`register_nowait`."""
        return self.register_nowait(priority, item, key=key, identity=identity)

    async def get(self) -> T:
        """Remove and return an item from the queue.

        If queue is empty, wait until an item is available.

        This method is a coroutine.
        """
        parent = self._parent
        async with parent._async_not_empty:
            with parent._sync_mutex:
                if parent._is_shutdown and not parent._qsize():
                    raise AsyncQueueShutDown
                parent._get_loop()  # check the event loop
                while not parent._qsize():
                    parent._async_not_empty_waiting += 1
                    parent._sync_mutex.release()
                    try:
                        await parent._async_not_empty.wait()
                    finally:
                        parent._sync_mutex.acquire()
                        parent._async_not_empty_waiting -= 1
                    if parent._is_shutdown and not parent._qsize():
                        raise AsyncQueueShutDown

                item = parent._get()
                if parent._async_not_full_waiting:
                    parent._async_not_full.notify()
                if parent._sync_not_full_waiting:
                    parent._sync_not_full.notify()
                return item

    def get_nowait(self) -> T:
        """Remove and return an item from the queue.

        Return an item if one is immediately available, else raise QueueEmpty.
        """
        parent = self._parent
        with parent._sync_mutex:
            if parent._is_shutdown and not parent._qsize():
                raise AsyncQueueShutDown
            if not parent._qsize():
                raise AsyncQueueEmpty

            parent._get_loop()
            item = parent._get()
            if parent._async_not_full_waiting:
                parent._notify_async(parent._async_not_full.notify)
            if parent._sync_not_full_waiting:
                parent._sync_not_full.notify()
            return item

    def task_done(self) -> None:
        """Indicate that a formerly enqueued task is complete.

        Used by queue consumers. For each get() used to fetch a task,
        a subsequent call to task_done() tells the queue that the processing
        on the task is complete.

        If a join() is currently blocking, it will resume when all items have
        been processed (meaning that a task_done() call was received for every
        item that had been put() into the queue).

        Raises ValueError if called more times than there were items placed in
        the queue.
        """
        parent = self._parent
        with parent._sync_tasks_done:
            if parent._unfinished_tasks <= 0:
                raise ValueError("task_done() called too many times")
            parent._unfinished_tasks -= 1
            if parent._unfinished_tasks == 0:
                if parent._async_tasks_done_waiting:
                    parent._notify_async(parent._async_tasks_done.notify_all)
                if parent._sync_tasks_done_waiting:
                    parent._sync_tasks_done.notify_all()

    async def join(self) -> None:
        """Block until all items in the queue have been gotten and processed.

        The count of unfinished tasks goes up whenever an item is added to the
        queue. The count goes down whenever a consumer calls task_done() to
        indicate that the item was retrieved and all work on it is complete.
        When the count of unfinished tasks drops to zero, join() unblocks.
        """
        parent = self._parent
        async with parent._async_tasks_done:
            with parent._sync_mutex:
                parent._get_loop()  # check the event loop
                while parent._unfinished_tasks:
                    parent._async_tasks_done_waiting += 1
                    parent._sync_mutex.release()
                    try:
                        await parent._async_tasks_done.wait()
                    finally:
                        parent._sync_mutex.acquire()
                        parent._async_tasks_done_waiting -= 1

    def shutdown(self, immediate: bool = False) -> None:
        """Shut-down the queue, making queue gets and puts raise an exception.

        By default, gets will only raise once the queue is empty. Set
        'immediate' to True to make gets raise immediately instead.

        All blocked callers of put() and get() will be unblocked. If
        'immediate', a task is marked as done for each item remaining in
        the queue, which may unblock callers of join().

        The raise exception is SyncQueueShutDown for sync api and AsyncQueueShutDown
        for async one.
        """
        self._parent.shutdown(immediate)


class PriorityStatus(StrEnum):
    """Lifecycle state of an explicit priority registration."""

    PENDING = "pending"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    DISCARDED = "discarded"
    UNKNOWN = "unknown"


class PriorityChangeKind(StrEnum):
    """Identity-relative kind of a priority ledger event."""

    REGISTERED = "registered"
    MORE_URGENT = "more_urgent"
    BACKWARD = "backward"
    TIE = "tie"
    RESUBMITTED = "resubmitted"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    DISCARDED = "discarded"


@dataclass(frozen=True, slots=True)
class PriorityIdentityEvent:
    """One auditable transition for a stable registration identity."""

    registration_id: int
    operation: str
    revision: int
    previous_priority: Any
    priority: Any
    same_identity: bool = True
    note: str | None = None


@dataclass(frozen=True, slots=True)
class PriorityUpdateResult(Generic[T]):
    """Result of attempting to change one registration's priority."""

    receipt: PriorityReceipt[T]
    status: PriorityStatus
    previous_priority: Any
    priority: Any
    revision: int
    changed: bool
    same_identity: bool = True
    operation: PriorityChangeKind | None = None
    message: str | None = None


class _PriorityHeapNode(Generic[T]):
    """One immutable heap generation for either a legacy item or receipt."""

    __slots__ = (
        "order_key",
        "sequence",
        "revision",
        "payload",
        "registration",
    )

    def __init__(
        self,
        order_key: Any,
        sequence: int,
        revision: int,
        payload: T,
        registration: PriorityReceipt[T] | None = None,
    ) -> None:
        self.order_key = order_key
        self.sequence = sequence
        self.revision = revision
        self.payload = payload
        self.registration = registration

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, _PriorityHeapNode):
            return NotImplemented
        try:
            if self.order_key < other.order_key:
                return True
            if other.order_key < self.order_key:
                return False
        except TypeError:
            return self.sequence < other.sequence
        return self.sequence < other.sequence

    def is_stale(self) -> bool:
        registration = self.registration
        if registration is None:
            return False
        return (
            registration.status is not PriorityStatus.PENDING
            or registration.revision != self.revision
            or registration._current_node is not self
        )


class PriorityReceipt(Generic[T]):
    """Stable credential for one explicitly registered priority item."""

    __slots__ = (
        "_queue",
        "id",
        "sequence",
        "key",
        "item",
        "priority",
        "revision",
        "status",
        "history",
        "_current_node",
    )

    def __init__(
        self,
        queue: PriorityQueue[T],
        priority: Any,
        item: T,
        *,
        key: Any | None = None,
    ) -> None:
        self._queue = queue
        self.id = queue._next_registration_id()
        self.sequence = queue._next_order_sequence()
        self.key = key
        self.item = item
        self.priority = priority
        self.revision = 0
        self.status = PriorityStatus.PENDING
        self.history: list[PriorityIdentityEvent] = []
        self._current_node: _PriorityHeapNode[T] | None = None
        self._append_event_locked(PriorityChangeKind.REGISTERED, None, priority)
        queue._add_receipt(self)

    @property
    def credential_id(self) -> int:
        return self.id

    @property
    def registration_id(self) -> int:
        return self.id

    @property
    def is_pending(self) -> bool:
        return self.status is PriorityStatus.PENDING

    def events(self) -> tuple[PriorityIdentityEvent, ...]:
        with self._queue._sync_mutex:
            return tuple(self.history)

    def update_priority(
        self, priority: Any, *, note: str | None = None
    ) -> PriorityUpdateResult[T]:
        return self._queue._update_priority_receipt(self, priority, note=note)

    def change_priority(
        self, priority: Any, *, note: str | None = None
    ) -> PriorityUpdateResult[T]:
        return self.update_priority(priority, note=note)

    def reprioritize(
        self, priority: Any, *, note: str | None = None
    ) -> PriorityUpdateResult[T]:
        return self.update_priority(priority, note=note)

    def update(
        self, priority: Any, *, note: str | None = None
    ) -> PriorityUpdateResult[T]:
        return self.update_priority(priority, note=note)

    def resubmit(
        self,
        priority: Any | None = None,
        *,
        note: str | None = None,
    ) -> PriorityUpdateResult[T]:
        return self._queue._resubmit_priority_receipt(self, priority, note=note)

    def mark_completed(self, *, note: str | None = None) -> PriorityStatus:
        with self._queue._sync_mutex:
            if self.status in (PriorityStatus.CLAIMED, PriorityStatus.COMPLETED):
                self.status = PriorityStatus.COMPLETED
                self._append_event_locked(
                    PriorityChangeKind.COMPLETED,
                    self.priority,
                    self.priority,
                    note=note,
                )
            return self.status

    def _append_event_locked(
        self,
        operation: PriorityChangeKind,
        previous_priority: Any,
        priority: Any,
        *,
        note: str | None = None,
        same_identity: bool = True,
    ) -> None:
        self.history.append(
            PriorityIdentityEvent(
                registration_id=self.id,
                operation=operation.value,
                revision=self.revision,
                previous_priority=previous_priority,
                priority=priority,
                same_identity=same_identity,
                note=note,
            )
        )

    def _mark_claimed(self) -> None:
        if self.status is PriorityStatus.PENDING:
            self.status = PriorityStatus.CLAIMED
            self._append_event_locked(
                PriorityChangeKind.CLAIMED, self.priority, self.priority
            )

    def _mark_discarded(self) -> None:
        if self.status is PriorityStatus.PENDING:
            self.status = PriorityStatus.DISCARDED
            self._append_event_locked(
                PriorityChangeKind.DISCARDED, self.priority, self.priority
            )


PriorityRegistration = PriorityReceipt
PriorityTicket = PriorityReceipt
PriorityHandle = PriorityReceipt


class PriorityQueue(Queue[RichComparableT]):
    """Variant of Queue that retrieves open entries in priority order
    (lowest first).

    Entries are typically tuples of the form:  (priority number, data).

    """

    def _init(self, maxsize: int) -> None:
        self._heap_queue: list[_PriorityHeapNode[RichComparableT]] = []
        self._priority_receipts: dict[int, PriorityReceipt[Any]] = {}
        self._priority_identity_keys: dict[Any, PriorityReceipt[Any]] = {}
        self._priority_registration_ids = count(1)
        self._priority_order_sequences = count(1)
        self._priority_logical_size = 0
        self._priority_update_count = 0
        self._priority_compactions = 0

    def _next_registration_id(self) -> int:
        return next(self._priority_registration_ids)

    def _next_order_sequence(self) -> int:
        return next(self._priority_order_sequences)

    def _add_receipt(self, receipt: PriorityReceipt[Any]) -> None:
        with self._sync_mutex:
            self._priority_receipts[receipt.id] = receipt
            if receipt.key is not None:
                self._priority_identity_keys[receipt.key] = receipt

    def _get_active_priority_identity(
        self, key: Any
    ) -> PriorityReceipt[Any] | None:
        with self._sync_mutex:
            receipt = self._priority_identity_keys.get(key)
            if receipt is not None and receipt.status is PriorityStatus.PENDING:
                return receipt
            return None

    def _forget_priority_receipt(self, receipt: PriorityReceipt[Any]) -> None:
        with self._sync_mutex:
            if self._priority_receipts.get(receipt.id) is receipt:
                del self._priority_receipts[receipt.id]
            if (
                receipt.key is not None
                and self._priority_identity_keys.get(receipt.key) is receipt
            ):
                del self._priority_identity_keys[receipt.key]

    def _qsize(self) -> int:
        return self._priority_logical_size

    def _put(self, item: RichComparableT) -> None:
        if isinstance(item, PriorityReceipt):
            receipt = item
            node = _PriorityHeapNode(
                order_key=(receipt.priority, receipt.item),
                sequence=receipt.sequence,
                revision=receipt.revision,
                payload=receipt.item,
                registration=receipt,
            )
            receipt._current_node = node
        else:
            node = _PriorityHeapNode(
                order_key=item,
                sequence=self._next_order_sequence(),
                revision=0,
                payload=item,
            )
        heappush(self._heap_queue, node)
        self._priority_logical_size += 1

    def _get(self) -> RichComparableT:
        node = self._pop_live_heap_node()
        self._priority_logical_size -= 1
        registration = node.registration
        if registration is not None:
            registration._mark_claimed()
        self._compact_priority_heap_locked()
        return cast(RichComparableT, node.payload)

    def _discard_item(self) -> RichComparableT:
        node = self._pop_live_heap_node()
        self._priority_logical_size -= 1
        registration = node.registration
        if registration is not None:
            registration._mark_discarded()
        self._compact_priority_heap_locked()
        return cast(RichComparableT, node.payload)

    def _pop_live_heap_node(self) -> _PriorityHeapNode[RichComparableT]:
        while True:
            node = heappop(self._heap_queue)
            if not node.is_stale():
                return node

    def _compact_priority_heap_locked(self, *, force: bool = False) -> int:
        heap = self._heap_queue
        stale_count = sum(node.is_stale() for node in heap)
        if stale_count == 0:
            return 0
        if (
            not force
            and self._priority_logical_size > 0
            and stale_count <= self._priority_logical_size
        ):
            return 0
        live_nodes = [node for node in heap if not node.is_stale()]
        heap.clear()
        heap.extend(live_nodes)
        heapify(heap)
        self._priority_compactions += 1
        return stale_count

    def _update_priority_receipt(
        self,
        receipt: PriorityReceipt[Any],
        priority: Any,
        *,
        note: str | None = None,
    ) -> PriorityUpdateResult[Any]:
        with self._sync_mutex:
            return self._update_priority_locked(receipt, priority, note=note)

    def _update_priority_locked(
        self,
        receipt: PriorityReceipt[Any],
        priority: Any,
        *,
        note: str | None = None,
    ) -> PriorityUpdateResult[Any]:
        known = self._priority_receipts.get(receipt.id) is receipt
        if receipt._queue is not self or not known:
            return PriorityUpdateResult(
                receipt=receipt,
                status=PriorityStatus.UNKNOWN,
                previous_priority=receipt.priority,
                priority=priority,
                revision=receipt.revision,
                changed=False,
                same_identity=False,
                message="Receipt does not belong to this PriorityQueue",
            )

        previous_priority = receipt.priority
        if receipt.status is not PriorityStatus.PENDING:
            return PriorityUpdateResult(
                receipt=receipt,
                status=receipt.status,
                previous_priority=previous_priority,
                priority=priority,
                revision=receipt.revision,
                changed=False,
                same_identity=True,
                message=(
                    f"Registration is {receipt.status.value}; "
                    "its priority cannot be changed while it is not pending"
                ),
            )

        try:
            equal = previous_priority == priority
            is_backward = not equal and previous_priority < priority
        except TypeError:
            raise TypeError("Priority values must support comparison") from None

        if equal:
            operation = PriorityChangeKind.TIE
            changed = False
        elif is_backward:
            operation = PriorityChangeKind.BACKWARD
            changed = True
        else:
            operation = PriorityChangeKind.MORE_URGENT
            changed = True

        if changed:
            receipt.priority = priority
            receipt.revision += 1
            node = _PriorityHeapNode(
                order_key=(priority, receipt.item),
                sequence=receipt.sequence,
                revision=receipt.revision,
                payload=receipt.item,
                registration=receipt,
            )
            receipt._current_node = node
            heappush(self._heap_queue, node)
            self._priority_update_count += 1
            self._compact_priority_heap_locked()

        receipt._append_event_locked(
            operation, previous_priority, priority, note=note
        )
        return PriorityUpdateResult(
            receipt=receipt,
            status=receipt.status,
            previous_priority=previous_priority,
            priority=priority,
            revision=receipt.revision,
            changed=changed,
            same_identity=True,
            operation=operation,
        )

    def _resubmit_priority_receipt(
        self,
        receipt: PriorityReceipt[Any],
        priority: Any | None,
        *,
        note: str | None = None,
    ) -> PriorityUpdateResult[Any]:
        with self._sync_mutex:
            known = self._priority_receipts.get(receipt.id) is receipt
            if receipt._queue is not self or not known:
                return PriorityUpdateResult(
                    receipt=receipt,
                    status=PriorityStatus.UNKNOWN,
                    previous_priority=receipt.priority,
                    priority=(
                        priority if priority is not None else receipt.priority
                    ),
                    revision=receipt.revision,
                    changed=False,
                    same_identity=False,
                    message="Receipt does not belong to this PriorityQueue",
                )
            requested_priority = (
                receipt.priority if priority is None else priority
            )
            receipt._append_event_locked(
                PriorityChangeKind.RESUBMITTED,
                receipt.priority,
                requested_priority,
                note=note,
            )
            if priority is None:
                return PriorityUpdateResult(
                    receipt=receipt,
                    status=receipt.status,
                    previous_priority=receipt.priority,
                    priority=receipt.priority,
                    revision=receipt.revision,
                    changed=False,
                    same_identity=True,
                    operation=PriorityChangeKind.RESUBMITTED,
                )
            return self._update_priority_locked(receipt, priority, note=note)

    def register(
        self,
        priority: Any,
        item: RichComparableT | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
        block: bool = True,
        timeout: OptFloat = None,
    ) -> PriorityReceipt[RichComparableT]:
        return self.sync_q.register(
            priority,
            item,
            key=key,
            identity=identity,
            block=block,
            timeout=timeout,
        )

    def register_nowait(
        self,
        priority: Any,
        item: RichComparableT | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
    ) -> PriorityReceipt[RichComparableT]:
        return self.sync_q.register_nowait(
            priority, item, key=key, identity=identity
        )

    def register_priority(
        self,
        priority: Any,
        item: RichComparableT | None = None,
        *,
        key: Any | None = None,
        identity: Any | None = None,
    ) -> PriorityReceipt[RichComparableT]:
        return self.register_nowait(priority, item, key=key, identity=identity)

    def update_priority(
        self,
        receipt: PriorityReceipt[Any],
        priority: Any,
        *,
        note: str | None = None,
    ) -> PriorityUpdateResult[Any]:
        return self._update_priority_receipt(receipt, priority, note=note)

    def change_priority(
        self,
        receipt: PriorityReceipt[Any],
        priority: Any,
        *,
        note: str | None = None,
    ) -> PriorityUpdateResult[Any]:
        return self.update_priority(receipt, priority, note=note)

    def priority_heap_probe(self) -> dict[str, Any]:
        with self._sync_mutex:
            heap = self._heap_queue
            stale_records = sum(node.is_stale() for node in heap)
            pending_registrations = sum(
                receipt.status is PriorityStatus.PENDING
                for receipt in self._priority_receipts.values()
            )
            return {
                "heap_size": len(heap),
                "live_heap_records": len(heap) - stale_records,
                "stale_heap_records": stale_records,
                "logical_size": self._priority_logical_size,
                "pending_registrations": pending_registrations,
                "registrations": len(self._priority_receipts),
                "priority_updates": self._priority_update_count,
                "compactions": self._priority_compactions,
                "bounded": len(heap)
                <= 2 * max(1, self._priority_logical_size) + 1,
            }

    def heap_probe(self) -> dict[str, Any]:
        return self.priority_heap_probe()



class LifoQueue(Queue[T]):
    """Variant of Queue that retrieves most recently added entries first."""

    def _qsize(self) -> int:
        return len(self._queue)

    def _put(self, item: T) -> None:
        self._queue.append(item)

    def _get(self) -> T:
        return self._queue.pop()
