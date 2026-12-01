# Copyright 2016 Étienne Bersac
# Copyright 2016 Julien Danjou
# Copyright 2016 Joshua Harlow
# Copyright 2013-2014 Ray Holder
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import dataclasses
import enum
import time
import typing

if typing.TYPE_CHECKING:
    import threading


def sleep(seconds: float) -> None:
    """
    Sleep strategy that delays execution for a given number of seconds.

    This is the default strategy, and may be mocked out for unit testing.
    """
    time.sleep(seconds)


class sleep_using_event:
    """Sleep strategy that waits on an event to be set."""

    def __init__(self, event: "threading.Event") -> None:
        self.event = event

    def __call__(self, timeout: float | None) -> None:
        # NOTE(harlowja): this may *not* actually wait for timeout
        # seconds if the event is set (ie this may eject out early).
        self.event.wait(timeout=timeout)


class SleepOutcome(enum.Enum):
    """Why an interruptible sleep returned.

    - ``COMPLETED``: the full planned duration elapsed with no signal.
    - ``INTERRUPTED``: the wake signal arrived before the timeout, so the
      caller may re-evaluate whether retrying should continue.
    - ``STOPPED``: the stop signal arrived; the pending business attempt must
      not start.
    """

    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    STOPPED = "stopped"


@dataclasses.dataclass(frozen=True, slots=True)
class SleepResult:
    """Result of an interruptible sleep.

    Unlike a plain sleep callable, which only says "the wait returned", this
    object distinguishes a wait that ran to completion from one that was woken
    early to re-evaluate, and one that was asked to stop.

    :param outcome: why the sleep returned.
    :param planned: the duration originally requested, in seconds.
    :param elapsed: the time actually spent sleeping, in seconds.
    """

    outcome: SleepOutcome
    planned: float
    elapsed: float

    @property
    def is_stopped(self) -> bool:
        """Whether the sleep returned because of a stop signal."""
        return self.outcome is SleepOutcome.STOPPED

    @property
    def was_interrupted(self) -> bool:
        """Whether the sleep returned early so the caller may re-evaluate."""
        return self.outcome is SleepOutcome.INTERRUPTED


class sleep_interruptible:
    """Interruptible sleep strategy driven by two events.

    This implements the optional interruptible sleep convention: ``__call__``
    returns a :class:`SleepResult` describing *why* it returned rather than
    merely saying that the wait ended.

    :param wake_event: set to wake the sleep early for a re-evaluation.
    :param stop_event: set to request that retrying stop without starting the
        next business attempt.
    :param on_begin: optional callback invoked once, with the planned
        duration, immediately before each wait begins. It marks the start of
        a sleep session so signals arriving afterwards cannot be mistaken for
        signals of a previous, already settled call.
    :param clock: zero-argument callable returning a monotonic timestamp,
        defaulting to :func:`time.monotonic`. Injecting a controllable clock
        makes the reported elapsed time deterministic in tests.

    The stop event takes precedence: if both events are set while waiting
    (or were already set), the result is :attr:`SleepOutcome.STOPPED`.
    """

    def __init__(
        self,
        wake_event: "threading.Event",
        stop_event: "threading.Event",
        on_begin: typing.Callable[[float], None] | None = None,
        clock: typing.Callable[[], float] = time.monotonic,
    ) -> None:
        self.wake_event = wake_event
        self.stop_event = stop_event
        self.on_begin = on_begin
        self.clock = clock

    def __call__(self, timeout: float) -> SleepResult:
        planned = float(timeout)
        # Each sleep starts a fresh session: discard signals belonging to a
        # previous, already settled call so a late wake cannot be recorded as
        # an early wake (or stop) of this one.
        self.wake_event.clear()
        self.stop_event.clear()
        if self.on_begin is not None:
            self.on_begin(planned)

        start = self.clock()
        # A single wait is enough: either event being set ends it, and the
        # stop event is checked first to decide the outcome afterwards.
        self.wake_event.wait(timeout=planned)
        elapsed = self.clock() - start

        if self.stop_event.is_set():
            outcome = SleepOutcome.STOPPED
        elif self.wake_event.is_set() and elapsed < planned:
            outcome = SleepOutcome.INTERRUPTED
        else:
            outcome = SleepOutcome.COMPLETED
        return SleepResult(outcome=outcome, planned=planned, elapsed=elapsed)
