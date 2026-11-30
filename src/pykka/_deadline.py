from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeAlias

__all__ = ["Clock", "Deadline"]


Clock: TypeAlias = Callable[[], float]
"""A zero-argument callable returning the current time in seconds.

Defaults to [`time.monotonic()`][time.monotonic], but can be replaced by a
controllable clock, e.g. when testing code that waits on futures.
"""


class Deadline:
    """An absolute point in time at which a budget for waiting is exhausted.

    A deadline is created either from a relative timeout with
    [`Deadline.after()`][pykka.Deadline.after], or from an absolute point in
    time with [`Deadline.at()`][pykka.Deadline.at]. The same deadline can be
    passed to several nested collection calls; each call observes the
    [`remaining()`][pykka.Deadline.remaining] budget left by the calls before
    it instead of starting a fresh per-call timeout.

    The deadline reads time from a `clock` callable, which defaults to
    [`time.monotonic()`][time.monotonic]. Passing a controllable clock makes
    deadlines deterministic in tests without any real waiting.

    Example:
        ```pycon
        >>> import pykka
        >>> deadline = pykka.Deadline.after(5)
        >>> deadline.is_expired
        False
        >>> 0 < deadline.remaining <= 5
        True
        ```

    /// note | Version added: Pykka 4.6
    ///

    """

    __slots__ = ("_clock", "_when")

    def __init__(
        self,
        when: float,
        *,
        clock: Clock = time.monotonic,
    ) -> None:
        self._when = when
        self._clock = clock

    @classmethod
    def after(
        cls,
        timeout: float,
        *,
        clock: Clock = time.monotonic,
    ) -> Deadline:
        """Create a deadline `timeout` seconds from the clock's current time.

        Args:
            timeout: seconds of waiting budget the deadline should cover
            clock: callable returning the current time in seconds

        Returns:
            a deadline expiring at `clock() + timeout`

        """
        return cls(clock() + timeout, clock=clock)

    @classmethod
    def at(
        cls,
        when: float,
        *,
        clock: Clock = time.monotonic,
    ) -> Deadline:
        """Create a deadline expiring at the absolute time `when`.

        Args:
            when: the clock reading at which the deadline is exhausted
            clock: callable returning the current time in seconds

        Returns:
            a deadline expiring at `when`

        """
        return cls(when, clock=clock)

    @property
    def when(self) -> float:
        """The absolute clock reading at which the deadline is exhausted."""
        return self._when

    @property
    def clock(self) -> Clock:
        """The callable the deadline reads time from."""
        return self._clock

    @property
    def remaining(self) -> float:
        """Seconds left on the clock before the deadline.

        Returns `0.0` once the deadline has been reached, never a negative
        number, so the value can be passed straight on as a wait timeout.
        """
        remaining = self._when - self._clock()
        return max(0.0, remaining)

    @property
    def is_expired(self) -> bool:
        """Whether the clock has reached the deadline."""
        return self._clock() >= self._when

    def __repr__(self) -> str:
        return f"<pykka.Deadline: when={self._when}>"
