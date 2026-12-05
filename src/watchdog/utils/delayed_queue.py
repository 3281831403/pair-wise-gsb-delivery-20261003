""":module: watchdog.utils.delayed_queue
:author: thomas.amland@gmail.com (Thomas Amland)
:author: Mickaël Schoentgen <contact@tiger-222.fr>
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Generic, TypeVar

from watchdog.utils import renamed_attribute

if TYPE_CHECKING:
    from collections.abc import Callable

    from watchdog.utils import Seconds

T = TypeVar("T")


class DelayedQueue(Generic[T]):
    def __init__(self, delay: Seconds) -> None:
        self.delay = delay
        self._lock = threading.Lock()
        self._not_empty = threading.Condition(self._lock)
        self._queue: deque[tuple[T, float, bool]] = deque()
        self._closed = False

    delay_sec = renamed_attribute("delay_sec", "delay", removed_in="9.0.0")

    def put(self, element: T, *, delay: bool = False) -> None:
        """Add element to queue."""
        self._lock.acquire()
        self._queue.append((element, time.monotonic() if delay else 0.0, delay))
        self._not_empty.notify()
        self._lock.release()

    def close(self) -> None:
        """Close queue, indicating no more items will be added."""
        self._closed = True
        # Interrupt the blocking _not_empty.wait() call in get
        self._not_empty.acquire()
        self._not_empty.notify()
        self._not_empty.release()

    def clear(self) -> None:
        """Discard all queued elements."""
        with self._lock:
            self._queue.clear()

    def get(self, timeout: float | None = None) -> T | None:
        """Remove and return an element from the queue.

        Blocks until an element is available, the queue is closed, or
        ``timeout`` expires (in which case ``None`` is returned).
        """
        if timeout is None:
            while True:
                # wait for element to be added to queue
                self._not_empty.acquire()
                while len(self._queue) == 0 and not self._closed:
                    self._not_empty.wait()

                if self._closed:
                    self._not_empty.release()
                    return None
                head, insert_time, delay = self._queue[0]
                if not delay:
                    self._queue.popleft()
                    self._not_empty.release()
                    return head
                self._not_empty.release()

                # wait for delay if required
                time_left = insert_time + self.delay - time.monotonic()
                while time_left > 0:
                    time.sleep(time_left)
                    time_left = insert_time + self.delay - time.monotonic()

                # return element if it's still in the queue
                with self._lock:
                    if len(self._queue) > 0 and self._queue[0][0] is head:
                        self._queue.popleft()
                        return head

        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                while len(self._queue) == 0 and not self._closed:
                    time_left = deadline - time.monotonic()
                    if time_left <= 0:
                        return None
                    self._not_empty.wait(timeout=time_left)

                if self._closed:
                    return None

                head, insert_time, delay = self._queue[0]
                if not delay:
                    self._queue.popleft()
                    return head

                ready_at = insert_time + self.delay
                time_left = ready_at - time.monotonic()
                if time_left <= 0:
                    # Only pop if it is still the head; remove() may have run
                    # while this thread was waiting.
                    if self._queue[0][0] is head:
                        self._queue.popleft()
                        return head
                    continue

                time_left = min(time_left, max(deadline - time.monotonic(), 0.0))
                if time_left <= 0:
                    return None
                self._not_empty.wait(timeout=time_left)

    def find(self, predicate: Callable[[T], bool]) -> T | None:
        """return the first item for which predicate is True,
        ignoring delay.
        """
        with self._lock:
            i_item = self._index_and_item(predicate)
            return i_item[1] if i_item is not None else None

    def remove(self, predicate: Callable[[T], bool]) -> T | None:
        """Remove and return the first item for which predicate is True,
        ignoring delay.
        """
        with self._lock:
            i_item = self._index_and_item(predicate)
            if i_item is not None:
                del self._queue[i_item[0]]
                self._not_empty.notify()
                return i_item[1]
        return None

    def _index_and_item(self, predicate: Callable[[T], bool]) -> tuple[int, T] | None:
        """Return the index and value of the first item for which predicate is
        True, ignoring delay. Returns -1 if nothing is found. Requires a lock.
        """
        for i, (elem, *_) in enumerate(self._queue):
            if predicate(elem):
                return i, elem
        return None
