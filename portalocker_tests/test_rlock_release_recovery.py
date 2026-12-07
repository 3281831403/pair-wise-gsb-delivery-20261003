from __future__ import annotations

import pathlib
import threading
import time
import typing

import pytest

import portalocker.portalocker as portalocker_module
from portalocker import utils


class RecordingHandle:
    """Minimal file handle that records exit calls and scripted failures."""

    def __init__(
        self,
        events: list[str],
        *,
        close_error: Exception | None = None,
        fail_every_close: bool = False,
    ) -> None:
        self.events = events
        self.close_error = close_error
        self.fail_every_close = fail_every_close
        self.close_calls = 0

    def close(self) -> None:
        self.events.append('close')
        self.close_calls += 1
        if self.close_error is not None and (
            self.fail_every_close or self.close_calls == 1
        ):
            raise self.close_error


class GatedCloseHandle(RecordingHandle):
    """Close handle whose first close fails after the gate is released."""

    def __init__(self, events: list[str]) -> None:
        super().__init__(events)
        self.entered = threading.Event()
        self.resume = threading.Event()

    def close(self) -> None:
        self.events.append('close')
        self.close_calls += 1
        if self.close_calls == 1:
            self.entered.set()
            assert self.resume.wait(timeout=5), 'close gate was not resumed'
            raise OSError('gated close failed')


def make_rlock(handle: RecordingHandle, count: int = 1) -> utils.RLock:
    lock = utils.RLock('unused-rlock-recovery.lock')
    lock._acquire_count = count
    lock.fh = typing.cast('typing.IO[str]', handle)
    return lock


def wait_for_condition_waiter(lock: utils.RLock) -> None:
    """Wait until the retry thread is parked in the record condition."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not lock._release_condition._waiters:
        time.sleep(0.005)
    assert lock._release_condition._waiters, 'retry waiter never parked'


def patch_unlock(
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    *,
    fail_first: bool = False,
    gate: dict[str, threading.Event] | None = None,
) -> list[object]:
    calls: list[object] = []

    def unlock(fh: object) -> None:
        calls.append(fh)
        if gate is not None and len(calls) == 1:
            gate['entered'].set()
            assert gate['resume'].wait(timeout=5), (
                'unlock gate was not resumed'
            )
        if fail_first and len(calls) == 1:
            raise OSError('unlock failed before checkpoint settled')
        events.append('unlock')

    monkeypatch.setattr(portalocker_module, 'unlock', unlock)
    return calls


def test_nested_release_only_decrements_count_and_keeps_handle() -> None:
    events: list[str] = []
    handle = RecordingHandle(events)
    lock = make_rlock(handle, count=2)

    lock.release()

    assert lock._acquire_count == 1
    assert lock.fh is handle
    assert handle.close_calls == 0
    assert events == []
    assert lock.diagnose_release() is None
    assert lock.release_record is None


def test_unlock_failure_is_diagnosable_and_resumed_on_same_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    old_handle = RecordingHandle(events)
    lock = make_rlock(old_handle)
    unlock_calls = patch_unlock(monkeypatch, events, fail_first=True)

    lock.release()

    record = lock.release_record
    assert record is not None
    failed_id = record.release_id
    first = lock.diagnose_release()
    second = lock.diagnose_release()
    assert first is not None and second is not None
    assert first.release_id == failed_id == second.release_id
    assert first.phase is utils.ReleasePhase.UNLOCK_FAILED
    assert first.recoverable and first.takeover_required
    assert first.unlock_attempted and not first.unlock_succeeded
    assert not first.close_attempted
    assert len(unlock_calls) == 1
    assert old_handle.close_calls == 0
    assert lock._acquire_count == 0
    assert lock.fh is None

    # A later acquisition publishes a different handle. Diagnostic reads
    # must stay bound to the failed release and must not clean the new one.
    new_handle = RecordingHandle(events)
    lock.fh = typing.cast('typing.IO[str]', new_handle)
    lock._acquire_count = 1
    diagnosis = lock.diagnose_release()
    assert diagnosis is not None
    assert diagnosis.handle_id == id(old_handle)
    assert diagnosis.current_handle_id == id(new_handle)
    assert not diagnosis.current_handle_matches_record
    assert len(unlock_calls) == 1
    assert new_handle.close_calls == 0

    result = lock.retry_release()
    assert result.outcome is utils.ReleaseRecoveryOutcome.COMPLETED
    assert result.completed
    assert result.record.release_id == failed_id
    assert result.diagnosis.completed
    assert result.record is record
    assert len(unlock_calls) == 2
    assert old_handle.close_calls == 1
    assert events == ['unlock', 'close']
    assert lock.fh is new_handle

    # Releasing the later acquisition creates a separate record; the old
    # result's identity remains the one failed release.
    lock.release()
    assert lock.release_record is not None
    assert lock.release_record.release_id == failed_id + 1
    assert events == ['unlock', 'close', 'unlock', 'close']
    assert new_handle.close_calls == 1


def test_close_failure_after_unlock_resumes_close_without_unlock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    handle = RecordingHandle(events, close_error=OSError('close failed'))
    lock = make_rlock(handle)
    unlock_calls = patch_unlock(monkeypatch, events)

    lock.release()

    diagnosis = lock.diagnose_release()
    assert diagnosis is not None
    assert diagnosis.phase is utils.ReleasePhase.CLOSE_FAILED
    assert diagnosis.unlock_succeeded
    assert diagnosis.close_attempted
    assert not diagnosis.close_succeeded
    assert diagnosis.takeover_required
    assert events == ['unlock', 'close']
    assert len(unlock_calls) == 1

    result = lock.retry_release()

    assert result.outcome is utils.ReleaseRecoveryOutcome.COMPLETED
    assert result.record.release_id == diagnosis.release_id
    assert result.diagnosis.phase is utils.ReleasePhase.COMPLETED
    assert events == ['unlock', 'close', 'close']
    assert len(unlock_calls) == 1
    assert handle.close_calls == 2

    repeated = lock.retry_release()
    assert repeated.completed
    assert repeated.record.release_id == diagnosis.release_id
    assert events == ['unlock', 'close', 'close']
    assert handle.close_calls == 2


def test_completed_record_retry_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    handle = RecordingHandle(events)
    lock = make_rlock(handle)
    unlock_calls = patch_unlock(monkeypatch, events)

    lock.release()
    record = lock.release_record
    assert record is not None
    record_id = record.release_id
    result = lock.retry_release()

    assert result.completed
    assert result.record.release_id == record_id
    assert events == ['unlock', 'close']
    assert len(unlock_calls) == 1
    assert handle.close_calls == 1


def test_persistent_cleanup_failure_returns_takeover_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    handle = RecordingHandle(
        events,
        close_error=OSError('close still failing'),
        fail_every_close=True,
    )
    lock = make_rlock(handle)
    patch_unlock(monkeypatch, events)

    lock.release()
    result = lock.retry_release()

    assert result.outcome is utils.ReleaseRecoveryOutcome.TAKEOVER_REQUIRED
    assert result.takeover_required
    assert result.diagnosis.phase is utils.ReleasePhase.CLOSE_FAILED
    diagnosis = lock.diagnose_release()
    assert diagnosis is not None
    assert result.record.release_id == diagnosis.release_id
    assert events == ['unlock', 'close', 'close']


def test_strict_rlock_release_raises_but_record_remains_recoverable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    handle = RecordingHandle(events)
    lock = utils.RLock(
        'unused-strict-rlock.lock',
        raise_on_release_error=True,
    )
    lock._acquire_count = 1
    lock.fh = typing.cast('typing.IO[str]', handle)
    patch_unlock(monkeypatch, events, fail_first=True)

    with pytest.raises(OSError, match='unlock failed'):
        lock.release()

    diagnosis = lock.diagnose_release()
    assert diagnosis is not None
    assert diagnosis.phase is utils.ReleasePhase.UNLOCK_FAILED
    result = lock.retry_release()
    assert result.completed
    assert events == ['unlock', 'close']


def test_waiting_retry_observes_completed_inflight_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    handle = RecordingHandle(events)
    lock = make_rlock(handle)
    gate = {'entered': threading.Event(), 'resume': threading.Event()}
    patch_unlock(monkeypatch, events, gate=gate)

    releaser = threading.Thread(target=lock.release, name='rlock-releaser')
    releaser.start()
    assert gate['entered'].wait(timeout=5)

    outcome: dict[str, utils.ReleaseRetryResult] = {}
    waiter = threading.Thread(
        target=lambda: outcome.setdefault(
            'result',
            lock.retry_release(timeout=5),
        ),
        name='rlock-waiter',
    )
    waiter.start()
    wait_for_condition_waiter(lock)

    gate['resume'].set()
    releaser.join(timeout=5)
    waiter.join(timeout=5)
    assert not releaser.is_alive()
    assert not waiter.is_alive()

    result = outcome['result']
    assert result.completed
    assert lock.release_record is not None
    assert result.record.release_id == lock.release_record.release_id
    assert events == ['unlock', 'close']
    assert handle.close_calls == 1


def test_waiting_retry_takes_over_failed_inflight_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    handle = GatedCloseHandle(events)
    lock = make_rlock(handle)
    patch_unlock(monkeypatch, events)

    releaser = threading.Thread(target=lock.release, name='close-releaser')
    releaser.start()
    assert handle.entered.wait(timeout=5)

    outcome: dict[str, utils.ReleaseRetryResult] = {}
    waiter = threading.Thread(
        target=lambda: outcome.setdefault(
            'result',
            lock.retry_release(timeout=5),
        ),
        name='rlock-close-waiter',
    )
    waiter.start()
    wait_for_condition_waiter(lock)

    handle.resume.set()
    releaser.join(timeout=5)
    waiter.join(timeout=5)
    assert not releaser.is_alive()
    assert not waiter.is_alive()

    result = outcome['result']
    assert result.completed
    assert result.outcome is utils.ReleaseRecoveryOutcome.COMPLETED
    assert lock.release_record is not None
    assert result.record.release_id == lock.release_record.release_id
    assert events == ['unlock', 'close', 'close']
    assert handle.close_calls == 2


def test_real_file_lock_recovers_after_simulated_unlock_failure(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock_path = tmp_path / 'real-rlock-recovery.lock'
    real_unlock = portalocker_module.unlock
    calls = 0

    def flaky_unlock(fh: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError('simulated failure before confirmed unlock')
        real_unlock(fh)

    monkeypatch.setattr(portalocker_module, 'unlock', flaky_unlock)
    lock = utils.RLock(str(lock_path), timeout=0.1)
    fh = lock.acquire()
    try:
        lock.release()
        diagnosis = lock.diagnose_release()
        assert diagnosis is not None
        assert diagnosis.phase is utils.ReleasePhase.UNLOCK_FAILED
        assert diagnosis.handle_alive is True

        result = lock.retry_release()
        assert result.completed
        assert result.diagnosis.phase is utils.ReleasePhase.COMPLETED
        assert result.diagnosis.handle_alive is False
        assert fh.closed
    finally:
        if (
            lock.release_record is not None
            and not lock.release_record.is_complete()
        ):
            lock.retry_release()

    successor = utils.RLock(
        str(lock_path),
        timeout=0,
        fail_when_locked=True,
    )
    successor.acquire()
    successor.release()
