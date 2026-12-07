"""Tests for live bounded-semaphore capacity changes."""

from __future__ import annotations

import pathlib

import pytest

import portalocker
from portalocker import exceptions, utils


def make_semaphore(
    tmp_path: pathlib.Path,
    maximum: int = 2,
    *,
    name: str = 'resizable',
) -> portalocker.NamedBoundedSemaphore:
    return portalocker.NamedBoundedSemaphore(
        maximum,
        name=name,
        directory=str(tmp_path),
        timeout=0,
        fail_when_locked=False,
    )


def test_shrink_retires_the_removed_slot_until_its_holder_returns(
    tmp_path: pathlib.Path,
) -> None:
    """A shrink creates a new generation while old holders finish."""
    semaphore = make_semaphore(tmp_path)
    first = make_semaphore(tmp_path)
    second = make_semaphore(tmp_path)

    assert first.acquire() is not None
    assert second.acquire() is not None

    change = semaphore.resize(1)
    assert change.generation == 1
    assert change.maximum == 1
    assert change.previous_generation == 0
    assert change.previous_maximum == 2
    assert change.active_slots == (0,)
    assert change.retired_slots == (1,)
    assert change.pending_slots == (1,)
    assert change.applied is True
    assert change.next_generation == 2

    # Every physical instance, including one built before the change,
    # reads the shared active range.
    assert semaphore.maximum == 1
    assert first.maximum == 1
    assert second.maximum == 1
    assert semaphore.get_filenames() == first.get_filenames()

    second.release()
    status = semaphore.status()
    assert status.generation == 1
    assert status.maximum == 1
    assert status.pending_slots == ()

    # Slot 0 is still held by its original owner, so the old #2 slot is
    # neither reused nor replaced by a newly created slot 1.
    assert first.lock is not None
    stale = make_semaphore(tmp_path)
    assert stale.acquire() is None
    assert first.lock is not None
    assert stale.get_filenames() == semaphore.get_filenames()


def test_old_instance_with_stale_filenames_skips_a_retired_slot(
    tmp_path: pathlib.Path,
) -> None:
    """A manually supplied old slot list cannot recreate a retired file."""
    semaphore = make_semaphore(tmp_path)
    first = make_semaphore(tmp_path)
    second = make_semaphore(tmp_path)
    stale = make_semaphore(tmp_path)
    stale_filenames = list(stale.get_filenames())

    assert first.acquire() is not None
    assert second.acquire() is not None
    semaphore.resize(1)
    second.release()

    retired_file = stale.get_filename(1)
    retired_file.unlink()
    assert first.lock is not None
    assert stale.try_lock(stale_filenames) is False
    assert not retired_file.exists(), 'a retired slot was recreated'
    assert first.lock is not None


def test_grow_after_shrink_uses_a_new_verifiable_generation(
    tmp_path: pathlib.Path,
) -> None:
    """Restoring capacity advances the generation used by the next change."""
    semaphore = make_semaphore(tmp_path)
    first = make_semaphore(tmp_path)
    second = make_semaphore(tmp_path)
    assert first.acquire() is not None
    assert second.acquire() is not None

    shrink = semaphore.resize(1)
    second.release()
    grow = semaphore.resize(
        2,
        expected_generation=shrink.generation,
    )

    assert grow.generation == 2
    assert grow.previous_generation == 1
    assert grow.previous_maximum == 1
    assert grow.maximum == 2
    assert grow.next_generation == 3
    assert grow.active_slots == (0, 1)
    assert grow.retired_slots == ()

    # The original slot 0 holder is untouched; the restored slot 1 is
    # available to the old physical instance.
    assert first.lock is not None
    assert semaphore.acquire() is not None
    semaphore.release()
    first.release()


def test_status_survives_a_new_instance_and_reports_pending_slots(
    tmp_path: pathlib.Path,
) -> None:
    """A reopened process sees the same generation, limit and pending slot."""
    semaphore = make_semaphore(tmp_path)
    first = make_semaphore(tmp_path)
    second = make_semaphore(tmp_path)
    assert first.acquire() is not None
    assert second.acquire() is not None

    change = semaphore.resize(1)
    reopened = make_semaphore(tmp_path, maximum=7)
    status = reopened.status()
    assert status.generation == change.generation
    assert status.maximum == 1
    assert status.retired_slots == (1,)
    assert status.pending_slots == (1,)
    assert status.active_slots == (0,)

    second.release()
    after_release = reopened.status()
    assert after_release.generation == change.generation
    assert after_release.maximum == 1
    assert after_release.pending_slots == ()
    first.release()


def test_refused_change_does_not_pollute_active_settings(
    tmp_path: pathlib.Path,
) -> None:
    """A stale expected generation leaves the old generation untouched."""
    semaphore = make_semaphore(tmp_path)
    first = make_semaphore(tmp_path)
    second = make_semaphore(tmp_path)
    assert first.acquire() is not None
    assert second.acquire() is not None
    change = semaphore.resize(1)

    with pytest.raises(
        portalocker.SemaphoreCapacityError,
        match='generation',
    ) as excinfo:
        semaphore.resize(2, expected_generation=change.generation - 1)

    assert excinfo.value.reason == 'generation_mismatch'
    assert excinfo.value.result is not None
    assert excinfo.value.result.generation == 1
    assert semaphore.status().generation == 1
    assert semaphore.status().maximum == 1
    assert first.lock is not None
    assert second.lock is not None

    # The same settings still allow a correctly based transition.
    grown = semaphore.resize(2, expected_generation=change.generation)
    assert grown.generation == 2
    first.release()
    second.release()


def test_dry_run_describes_but_does_not_apply_a_change(
    tmp_path: pathlib.Path,
) -> None:
    """A plan leaves the shared state at its previous generation."""
    semaphore = make_semaphore(tmp_path)
    assert semaphore.generation == 0
    first = make_semaphore(tmp_path)
    assert first.acquire() is not None

    plan = semaphore.plan_resize(1)
    assert plan.allowed is True
    assert plan.changed is True
    assert plan.applied is False
    assert plan.generation == 1
    assert semaphore.generation == 0
    assert semaphore.maximum == 2
    assert first.lock is not None

    applied = semaphore.resize(1)
    assert applied.applied is True
    assert applied.generation == plan.generation
    first.release()


def test_write_failure_leaves_the_old_state_in_place(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An atomic publish failure cannot consume a generation."""
    semaphore = make_semaphore(tmp_path)
    first = make_semaphore(tmp_path)
    second = make_semaphore(tmp_path)
    assert first.acquire() is not None
    assert second.acquire() is not None
    shrink = semaphore.resize(1)

    def fail(
        state: dict[str, object],
    ) -> None:
        raise portalocker.SemaphoreCapacityError(
            'scripted write failure',
            reason='state_write_failed',
        )

    monkeypatch.setattr(semaphore, '_write_state_unlocked', fail)
    with pytest.raises(
        portalocker.SemaphoreCapacityError,
        match='scripted write failure',
    ):
        semaphore.resize(2, expected_generation=shrink.generation)

    monkeypatch.undo()
    status = semaphore.status()
    assert status.generation == shrink.generation
    assert status.maximum == 1
    assert set(status.retired_slots) == {1}
    assert first.lock is not None
    assert second.lock is not None
    first.release()
    second.release()


def test_invalid_state_is_reported_instead_of_recreating_slots(
    tmp_path: pathlib.Path,
) -> None:
    """Unreadable shared state is never guessed around."""
    semaphore = make_semaphore(tmp_path, maximum=1)
    semaphore.get_state_filename().write_text('{not json', encoding='utf-8')

    with pytest.raises(portalocker.SemaphoreStateError):
        semaphore.acquire()


def test_fixed_capacity_usage_still_works_without_a_resize(
    tmp_path: pathlib.Path,
) -> None:
    """The original constructor still provides exactly ``maximum`` slots."""
    semaphore = make_semaphore(tmp_path, maximum=2)
    first = make_semaphore(tmp_path, maximum=2)
    second = make_semaphore(tmp_path, maximum=2)
    third = make_semaphore(tmp_path, maximum=2)

    assert len(semaphore.get_filenames()) == 2
    assert semaphore.maximum == 2
    assert semaphore.generation == 0
    assert first.acquire() is not None
    assert second.acquire() is not None
    assert third.acquire() is None
    first.release()
    second.release()


def test_resize_rejects_invalid_limits_without_touching_state(
    tmp_path: pathlib.Path,
) -> None:
    """Invalid limits are refused before the state guard is taken."""
    semaphore = make_semaphore(tmp_path)
    with pytest.raises(
        portalocker.SemaphoreCapacityError,
        match='negative',
    ) as error:
        semaphore.resize(-1)
    assert error.value.reason == 'invalid_maximum'
    assert semaphore.generation == 0

    with pytest.raises(
        portalocker.SemaphoreCapacityError,
        match='integer',
    ) as error:
        semaphore.resize(True)  # type: ignore[arg-type]
    assert error.value.reason == 'invalid_maximum'
    assert semaphore.generation == 0


def test_capacity_aliases_and_guard_helpers(
    tmp_path: pathlib.Path,
) -> None:
    """Aliases point at the same implementation and expose the same state."""
    semaphore = make_semaphore(tmp_path)
    assert utils.SemaphoreStatus is utils.SemaphoreCapacity
    assert semaphore.capacity == semaphore.effective_maximum == 2
    assert semaphore.status().limit == 2
    assert semaphore.inspect().generation == 0
    assert semaphore.snapshot().generation == 0
    assert semaphore.capacity_state().generation == 0
    change = semaphore.set_maximum(1)
    assert change.maximum == 1
    assert semaphore.configured_maximum == 1
    assert semaphore.can_resize(2) is True
    assert semaphore.resize_plan(3).generation == 2
    assert semaphore.status().maximum == 1
    assert semaphore.set_capacity(2).generation == 2
    assert semaphore.change_capacity(1).generation == 3
    assert semaphore.reconfigure(2).generation == 4
    assert semaphore.get_state_filename().exists()
    assert semaphore.get_guard_filename().exists()
    assert exceptions.SemaphoreCapacityError is (
        portalocker.SemaphoreCapacityError
    )
