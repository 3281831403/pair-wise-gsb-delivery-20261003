"""Tests for explicit all-or-nothing multi-slot semaphore requests."""

from __future__ import annotations

import pathlib
import pickle
import threading
import time
import typing

import pytest

import portalocker
from portalocker import utils


def make_semaphore(
    directory: pathlib.Path,
    name: str,
    *,
    timeout: float = 0,
    check_interval: float = 0.01,
    fail_when_locked: bool = False,
) -> portalocker.NamedBoundedSemaphore:
    return portalocker.NamedBoundedSemaphore(
        2,
        name=name,
        directory=str(directory),
        timeout=timeout,
        check_interval=check_interval,
        fail_when_locked=fail_when_locked,
    )


def test_multi_slot_partial_sweep_returns_what_it_locked(
    tmp_path: pathlib.Path,
) -> None:
    holder = make_semaphore(tmp_path, 'partial-rollback')
    waiter = make_semaphore(tmp_path, 'partial-rollback')
    normal = make_semaphore(tmp_path, 'partial-rollback')

    assert holder.acquire() is not None
    result = waiter.try_lock_many(2, request_id='maintenance')

    assert result.status == 'unavailable'
    assert result.success is False
    assert result.acquired_slots == ()
    assert result.attempted_slots == (1,)
    assert result.released_slots == (1,)
    assert result.has_evidence is False

    queried = waiter.request_status('maintenance')
    assert queried is not None
    assert queried.status == 'unavailable'
    assert queried.released_slots == (1,)

    # The slot locked during the failed sweep is already usable again.
    assert normal.acquire() is not None
    normal.release()
    holder.release()


def test_multi_slot_success_publishes_two_distinct_physical_slots(
    tmp_path: pathlib.Path,
) -> None:
    semaphore = make_semaphore(tmp_path, 'multi-success')
    competitor = make_semaphore(tmp_path, 'multi-success')

    result = semaphore.acquire_many(2, request_id='two-slots')

    assert result.success is True
    assert result.acquired_slots == (0, 1)
    assert len({lock.filename for lock in result.locks}) == 2
    assert competitor.try_lock(competitor.get_filenames()) is False

    semaphore.release()
    queried = semaphore.request_status('two-slots')
    assert queried is not None
    assert queried.status == 'released'
    assert queried.released_slots == (0, 1)
    assert queried.has_evidence is False


def test_multi_slot_timeout_attaches_released_evidence(
    tmp_path: pathlib.Path,
) -> None:
    holder = make_semaphore(tmp_path, 'multi-timeout')
    waiter = make_semaphore(tmp_path, 'multi-timeout')
    normal = make_semaphore(tmp_path, 'multi-timeout')
    assert holder.acquire() is not None

    with pytest.raises(portalocker.AlreadyLocked) as excinfo:
        waiter.acquire_many(
            2,
            timeout=0,
            fail_when_locked=True,
            request_id='timed-request',
        )

    error = excinfo.value
    assert error.request_id == 'timed-request'
    assert error.result is not None
    assert error.result.status == 'timed_out'
    assert error.result.attempted_slots == (1,)
    assert error.result.released_slots == (1,)
    assert error.has_evidence is False

    queried = waiter.request_status('timed-request')
    assert queried is not None
    assert queried.released_slots == (1,)
    assert normal.acquire() is not None
    normal.release()
    holder.release()


@pytest.mark.parametrize('interrupt', [KeyboardInterrupt, SystemExit])
def test_multi_slot_cancellation_rolls_back_and_attaches_result(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupt: type[BaseException],
) -> None:
    semaphore = make_semaphore(tmp_path, 'multi-cancel')
    normal = make_semaphore(tmp_path, 'multi-cancel')
    real_acquire = utils.Lock.acquire
    calls: list[int] = []

    def interrupting_acquire(
        self: utils.Lock,
        *args: typing.Any,
        **kwargs: typing.Any,
    ) -> typing.Any:
        calls.append(1)
        if len(calls) == 2:
            raise interrupt('cancel the multi-slot sweep')
        return real_acquire(self, *args, **kwargs)

    monkeypatch.setattr(utils.Lock, 'acquire', interrupting_acquire)
    with pytest.raises(interrupt) as excinfo:
        semaphore.acquire_many(2, timeout=0, request_id='cancelled-request')
    monkeypatch.undo()

    error = excinfo.value
    assert error.request_id == 'cancelled-request'
    assert error.result is not None
    assert error.result.status == 'cancelled'
    assert error.result.attempted_slots == (0,)
    assert error.result.released_slots == (0,)
    assert error.has_evidence is False

    queried = semaphore.request_status('cancelled-request')
    assert queried is not None
    assert queried.released_slots == (0,)
    assert normal.acquire() is not None
    normal.release()


def test_repeated_request_keeps_position_and_remaining_budget(
    tmp_path: pathlib.Path,
) -> None:
    holder = make_semaphore(tmp_path, 'repeat-request')
    waiter = make_semaphore(
        tmp_path,
        'repeat-request',
        timeout=0.5,
        check_interval=0.01,
    )
    assert holder.acquire() is not None

    outcomes: dict[str, portalocker.MultiSlotAcquisition] = {}
    started = time.perf_counter()

    def first_submission() -> None:
        outcomes['first'] = waiter.acquire_many(
            2,
            request_id='shared-request',
        )

    first = threading.Thread(target=first_submission)
    first.start()
    deadline = time.perf_counter() + 0.2
    while time.perf_counter() < deadline:
        status = waiter.request_status('shared-request')
        if status is not None and status.waiting:
            break
        time.sleep(0.005)
    else:
        raise AssertionError('the first submission never started waiting')

    def repeated_submission() -> None:
        outcomes['repeated'] = waiter.acquire_many(
            2,
            timeout=0.01,
            request_id='shared-request',
        )

    repeated = threading.Thread(target=repeated_submission)
    repeated.start()
    time.sleep(0.05)
    holder.release()
    first.join(1)
    repeated.join(1)

    assert not first.is_alive()
    assert not repeated.is_alive()
    assert time.perf_counter() - started < 0.5
    first_result = outcomes['first']
    repeated_result = outcomes['repeated']
    assert first_result.success is True
    assert repeated_result.success is True
    assert first_result.wait_position == repeated_result.wait_position
    assert first_result.acquired_slots == (0, 1)
    assert repeated_result.acquired_slots == (0, 1)
    waiter.release()


def test_multi_slot_rejects_more_than_maximum(
    tmp_path: pathlib.Path,
) -> None:
    semaphore = make_semaphore(tmp_path, 'multi-invalid')
    with pytest.raises(ValueError, match='maximum'):
        semaphore.acquire_many(3)


def test_single_slot_acquire_can_record_a_detailed_request(
    tmp_path: pathlib.Path,
) -> None:
    semaphore = make_semaphore(tmp_path, 'single-request')

    lock = semaphore.acquire(request_id='ordinary-request')

    assert lock is not None
    queried = semaphore.request_status('ordinary-request')
    assert queried is not None
    assert queried.requested == 1
    assert queried.acquired_slots == (0,)
    semaphore.release()


def test_multi_slot_timeout_error_pickles_with_its_report(
    tmp_path: pathlib.Path,
) -> None:
    holder = make_semaphore(tmp_path, 'pickled-report')
    waiter = make_semaphore(
        tmp_path,
        'pickled-report',
        fail_when_locked=True,
    )
    assert holder.acquire() is not None

    with pytest.raises(portalocker.AlreadyLocked) as excinfo:
        waiter.acquire_many(
            2,
            timeout=0,
            request_id='pickled-request',
        )

    restored = pickle.loads(pickle.dumps(excinfo.value))
    assert restored.request_id == 'pickled-request'
    assert restored.result is not None
    assert restored.result.status == 'timed_out'
    assert restored.result.released_slots == (1,)
    assert restored.has_evidence is False
    holder.release()
