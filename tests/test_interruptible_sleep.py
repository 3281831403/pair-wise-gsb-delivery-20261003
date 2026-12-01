# Copyright 2026 the Tenacity authors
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

"""Tests for the optional interruptible-sleep convention.

A controllable clock and in-memory events keep these tests deterministic: no
real time is ever waited.
"""

import threading
import time

import pytest

import tenacity
from tenacity.nap import SleepOutcome, SleepResult, sleep_interruptible


class FakeClock:
    """Monotonic clock advanced explicitly instead of in real time."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeEvent:
    """Event-like object whose ``wait`` advances a shared fake clock.

    ``fire_at`` schedules the moment (in fake-clock time) at which the event
    becomes set during a wait. A linked stop event is allowed to fire first so
    a single wait can model "stop arriving together with the wake".
    """

    def __init__(
        self,
        clock: FakeClock,
        fire_at: float | None = None,
        stop_event: "FakeEvent | None" = None,
    ) -> None:
        self.clock = clock
        self.fire_at = fire_at
        self.stop_event = stop_event
        self._set = False
        self.waits: list[float] = []

    def set(self) -> None:
        self._set = True

    def clear(self) -> None:
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def wait(self, timeout: float | None) -> bool:
        self.waits.append(0.0 if timeout is None else float(timeout))
        if self._set:
            return True
        deadline = self.clock.now + (0.0 if timeout is None else float(timeout))
        if self.fire_at is not None and self.fire_at <= deadline:
            stop = self.stop_event
            if (
                stop is not None
                and stop.fire_at is not None
                and stop.fire_at <= self.fire_at
            ):
                self.clock.now = stop.fire_at
                stop.set()
                return False
            self.clock.now = self.fire_at
            self.set()
            return True
        self.clock.now = deadline
        return False


def make_events(
    clock: FakeClock,
    wake_at: float | None = None,
    stop_at: float | None = None,
) -> tuple[FakeEvent, FakeEvent, sleep_interruptible]:
    stop_event = FakeEvent(clock, fire_at=stop_at)
    wake_event = FakeEvent(clock, fire_at=wake_at, stop_event=stop_event)
    sleeper = sleep_interruptible(wake_event, stop_event, clock=clock)
    return wake_event, stop_event, sleeper


class CountAttempts:
    """Callable that raises IOError on its first use, then returns."""

    def __init__(self, fail_times: int = 1) -> None:
        self.fail_times = fail_times
        self.attempts: list[int] = []

    def __call__(self) -> str:
        self.attempts.append(len(self.attempts) + 1)
        if len(self.attempts) <= self.fail_times:
            raise IOError("boom")
        return "ok"


class TestSleepInterruptibleNap:
    def test_completed_wait_reports_full_duration(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock)
        result = sleeper(5.0)
        assert isinstance(result, SleepResult)
        assert result.outcome is SleepOutcome.COMPLETED
        assert result.planned == 5.0
        assert result.elapsed == 5.0
        assert result.is_stopped is False
        assert result.was_interrupted is False
        assert clock.now == 5.0

    def test_early_wake_reports_actual_vs_planned(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=2.0)
        result = sleeper(5.0)
        assert result.outcome is SleepOutcome.INTERRUPTED
        assert result.planned == 5.0
        assert result.elapsed == 2.0
        assert result.was_interrupted is True

    def test_stop_takes_precedence_over_wake(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=4.9, stop_at=4.9)
        result = sleeper(5.0)
        assert result.outcome is SleepOutcome.STOPPED
        assert result.is_stopped is True
        assert result.planned == 5.0
        assert result.elapsed == 4.9

    def test_on_begin_runs_once_per_session_with_planned_duration(self) -> None:
        clock = FakeClock()
        begun: list[float] = []
        stop_event = FakeEvent(clock)
        wake_event = FakeEvent(clock, fire_at=2.0, stop_event=stop_event)
        sleeper = sleep_interruptible(
            wake_event, stop_event, on_begin=begun.append, clock=clock
        )
        sleeper(5.0)
        sleeper(7.0)
        assert begun == [5.0, 7.0]

    def test_late_signal_from_old_call_not_reused_by_new_session(self) -> None:
        clock = FakeClock()
        wake_event, stop_event, sleeper = make_events(clock)
        old = sleeper(5.0)
        assert old.outcome is SleepOutcome.COMPLETED
        assert old.elapsed == 5.0

        # A late wake from the already-settled call arrives afterwards.
        wake_event.set()
        fresh = sleeper(3.0)
        assert fresh.outcome is SleepOutcome.COMPLETED
        assert fresh.planned == 3.0
        assert fresh.elapsed == 3.0
        # The new session really scheduled its full wait rather than treating
        # the inherited, already-set event as an instant early wake.
        assert wake_event.waits == [5.0, 3.0]
        assert clock.now == 8.0

    def test_works_with_real_threading_event_interface(self) -> None:
        # Sanity check that the duck-typed calls (wait/is_set/set/clear) match
        # the real threading.Event surface used in production.
        event = threading.Event()
        for method in ("wait", "is_set", "set", "clear"):
            assert callable(getattr(event, method))


class TestRetryingInterruptibleSleep:
    def test_direct_call_early_wake_starts_second_attempt(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=2.0)
        before_sleep_seen: list[int] = []
        target = CountAttempts()
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=sleeper,
            before_sleep=lambda rs: before_sleep_seen.append(rs.attempt_number),
        )

        assert retrying(target) == "ok"
        assert target.attempts == [1, 2]  # second attempt really started
        assert before_sleep_seen == [1]  # before_sleep ran exactly once
        stats = retrying.statistics
        assert stats["idle_for"] == 2.0  # actually waited
        assert stats["sleep_planned"] == 5.0  # originally planned
        assert stats["sleep_elapsed"] == 2.0
        assert stats["sleep_outcome"] == SleepOutcome.INTERRUPTED.value
        assert stats["sleep_stopped"] is False

    def test_manual_iteration_matches_direct_call(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=2.0)
        before_sleep_seen: list[int] = []
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=sleeper,
            before_sleep=lambda rs: before_sleep_seen.append(rs.attempt_number),
        )
        seen_attempts: list[int] = []
        for attempt in retrying:
            with attempt:
                seen_attempts.append(attempt.retry_state.attempt_number)
                if len(seen_attempts) == 1:
                    raise IOError("boom")

        assert seen_attempts == [1, 2]
        assert before_sleep_seen == [1]
        stats = retrying.statistics
        assert stats["idle_for"] == 2.0
        assert stats["sleep_planned"] == 5.0
        assert stats["sleep_elapsed"] == 2.0
        assert stats["sleep_outcome"] == SleepOutcome.INTERRUPTED.value

    def test_near_end_stop_does_not_start_next_attempt(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=4.9, stop_at=4.9)
        target = CountAttempts()
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=sleeper,
        )

        with pytest.raises(tenacity.RetryError) as exc_info:
            retrying(target)

        # The settled attempt is the first one; its failure stays visible.
        assert target.attempts == [1]
        last = exc_info.value.last_attempt
        assert last.attempt_number == 1
        assert isinstance(last.exception(), IOError)
        stats = retrying.statistics
        assert stats["idle_for"] == 4.9
        assert stats["sleep_planned"] == 5.0
        assert stats["sleep_elapsed"] == 4.9
        assert stats["sleep_outcome"] == SleepOutcome.STOPPED.value
        assert stats["sleep_stopped"] is True

    def test_manual_iteration_stop_keeps_last_failure(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=4.9, stop_at=4.9)
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=sleeper,
        )
        seen_attempts: list[int] = []
        with pytest.raises(tenacity.RetryError) as exc_info:
            for attempt in retrying:
                with attempt:
                    seen_attempts.append(attempt.retry_state.attempt_number)
                    raise IOError("boom")

        assert seen_attempts == [1]
        assert isinstance(exc_info.value.last_attempt.exception(), IOError)
        assert retrying.statistics["sleep_stopped"] is True

    def test_retry_error_callback_used_when_stopped(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=4.9, stop_at=4.9)
        target = CountAttempts()
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=sleeper,
            retry_error_callback=lambda rs: "stopped-result",
        )
        assert retrying(target) == "stopped-result"
        assert target.attempts == [1]
        assert retrying.statistics["sleep_stopped"] is True

    def test_reraise_surfaces_original_failure_when_stopped(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=4.9, stop_at=4.9)
        target = CountAttempts()
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=sleeper,
            reraise=True,
        )
        with pytest.raises(IOError, match="boom"):
            retrying(target)
        assert target.attempts == [1]
        assert retrying.statistics["sleep_stopped"] is True

    def test_stale_signal_not_attributed_to_new_call(self) -> None:
        clock = FakeClock()
        wake_event, stop_event, sleeper = make_events(clock)

        # Old call: a full sleep that completes, followed by a late wake.
        old = sleeper(5.0)
        assert old.outcome is SleepOutcome.COMPLETED
        wake_event.set()

        # New call using the same interrupt source, failing once then
        # succeeding; it must sleep in full, not inherit the late signal.
        target = CountAttempts()
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(3),
            sleep=sleeper,
        )
        assert retrying(target) == "ok"
        assert target.attempts == [1, 2]
        stats = retrying.statistics
        assert stats["idle_for"] == 3.0
        assert stats["sleep_elapsed"] == 3.0
        assert stats["sleep_planned"] == 3.0
        assert stats["sleep_outcome"] == SleepOutcome.COMPLETED.value
        assert stats["sleep_stopped"] is False

    def test_early_wake_then_completion_accumulates_real_idle_time(self) -> None:
        clock = FakeClock()
        # First sleep is woken at 2s of 5s; the second sleep runs its full 5s.
        wake_event = FakeEvent(clock, fire_at=2.0)
        stop_event = FakeEvent(clock)

        class Sleeper:
            def __init__(self) -> None:
                self.calls = 0

            def __call__(self, timeout: float) -> SleepResult:
                self.calls += 1
                if self.calls == 1:
                    return sleep_interruptible(wake_event, stop_event, clock=clock)(
                        timeout
                    )
                wake_event.fire_at = None
                return sleep_interruptible(wake_event, stop_event, clock=clock)(
                    timeout
                )

        target = CountAttempts(fail_times=2)
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=Sleeper(),
        )
        assert retrying(target) == "ok"
        assert target.attempts == [1, 2, 3]
        # 2s actually slept before the re-evaluation, then a full 5s wait.
        assert retrying.statistics["idle_for"] == 7.0
        assert retrying.statistics["sleep_outcome"] == SleepOutcome.COMPLETED.value

    def test_decorator_path_records_interruptible_sleep(self) -> None:
        clock = FakeClock()
        _, _, sleeper = make_events(clock, wake_at=2.0)
        attempts: list[int] = []

        @tenacity.retry(wait=tenacity.wait_fixed(5), sleep=sleeper)
        def flaky() -> str:
            attempts.append(len(attempts) + 1)
            if len(attempts) == 1:
                raise IOError("boom")
            return "ok"

        assert flaky() == "ok"
        assert attempts == [1, 2]
        assert flaky.statistics["sleep_elapsed"] == 2.0
        assert flaky.statistics["sleep_planned"] == 5.0


class TestLegacySleepConvention:
    def test_single_argument_sleep_returning_none_still_works(self) -> None:
        calls: list[float] = []

        def legacy_sleep(seconds: float) -> None:
            calls.append(seconds)

        target = CountAttempts()
        retrying = tenacity.Retrying(
            wait=tenacity.wait_fixed(5),
            sleep=legacy_sleep,
        )
        assert retrying(target) == "ok"
        assert target.attempts == [1, 2]
        assert calls == [5.0]
        # No interruptible keys are written for a legacy sleep.
        assert "sleep_outcome" not in retrying.statistics
        assert "sleep_elapsed" not in retrying.statistics
        assert retrying.statistics["idle_for"] == 5.0

    def test_legacy_statistics_keys_remain_available(self) -> None:
        target = CountAttempts()
        retrying = tenacity.Retrying(
            wait=tenacity.wait_none(),
            sleep=lambda seconds: None,
        )
        retrying(target)
        stats = retrying.statistics
        for key in (
            "start_time",
            "attempt_number",
            "idle_for",
            "delay_since_first_attempt",
        ):
            assert key in stats


class TestRealThreadingEvent:
    def test_background_thread_wakes_backoff_early(self) -> None:
        wake_event = threading.Event()
        stop_event = threading.Event()
        sleeper = sleep_interruptible(wake_event, stop_event)

        def wake_soon() -> None:
            time.sleep(0.05)
            wake_event.set()

        thread = threading.Thread(target=wake_soon)
        thread.start()
        try:
            result = sleeper(5.0)
        finally:
            thread.join()

        assert result.outcome is SleepOutcome.INTERRUPTED
        assert result.planned == 5.0
        assert result.elapsed < 1.0
