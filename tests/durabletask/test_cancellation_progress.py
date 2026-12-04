# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Observable cancellation progress for ``CancellableTask``.

The tests arrange the task, its cancel handler and observers in-process to
verify the critical-durable-03 lifecycle:

* the stop intent is registered exactly once and stays readable when the
  synchronous cleanup handler raises;
* the cleanup error is preserved and re-raised unchanged;
* a later worker result settles the task exactly once with a traceable
  destination after a failed cleanup;
* a task whose cancellation has finally decided rejects a late worker
  response instead of producing a second terminal state;
* completing before cancellation takes effect keeps the original success
  result and the existing completed-task cancel rejection contract.
"""

from typing import Any

import pytest

from durabletask import task


class _Stage:
    """Minimal stand-in for the current orchestration stage being stopped."""

    def __init__(self) -> None:
        self.registrations = 0
        self.writes: list[str] = []

    def register_stop_intent(self) -> None:
        self.registrations += 1
        self.writes.append("sent")


class _TransitionRecorder:
    """Progress listener that records transition labels in observation order."""

    def __init__(self) -> None:
        self.labels: list[str] = []
        self.calls = 0
        self._seen_request = False
        self._seen_error = False
        self._seen_terminal = False

    def __call__(self, progress: task.CancellationProgress) -> None:
        self.calls += 1
        if progress.terminal_outcome is not None:
            if not self._seen_terminal:
                self._seen_terminal = True
                self.labels.append(f"terminal:{progress.terminal_outcome}")
        elif progress.cleanup_failed:
            if not self._seen_error:
                self._seen_error = True
                self.labels.append("cleanup_error")
        elif progress.requested:
            if not self._seen_request:
                self._seen_request = True
                self.labels.append("requested")


def test_deciding_case_probe_contract() -> None:
    # Mirrors the durable-03 difficulty probe's run(down) observation.
    def run(down: bool) -> dict[str, Any]:
        cancellable = task.CancellableTask()
        writes: list[str] = []

        def handler() -> None:
            writes.append("sent")
            if down:
                raise IOError("cleanup")

        cancellable.set_cancel_handler(handler)
        message: str | None = None
        try:
            cancellable.cancel()
        except IOError as error:
            message = str(error)
        return {
            "cancelled": cancellable.is_cancelled,
            "writes": writes,
            "error": message,
        }

    assert run(True) == {"cancelled": True, "writes": ["sent"], "error": "cleanup"}
    assert run(False) == {"cancelled": True, "writes": ["sent"], "error": None}


def test_progress_exposes_intent_cleanup_error_and_open_end_separately() -> None:
    stage = _Stage()
    cleanup_error = RuntimeError("cleanup failed")
    cancellable = task.CancellableTask[str]()

    def handler() -> None:
        stage.register_stop_intent()
        raise cleanup_error

    cancellable.set_cancel_handler(handler)
    progress = cancellable.cancellation_progress
    assert cancellable.cancel_progress is progress

    with pytest.raises(RuntimeError) as raised:
        cancellable.cancel()
    assert raised.value is cleanup_error

    assert progress.requested is True
    assert progress.cancel_requested is True
    assert progress.request == task.CancellationRequest(sequence=1)
    assert progress.intent is progress.request
    assert progress.cleanup_started is True
    assert progress.cleanup_succeeded is False
    assert progress.cleanup_failed is True
    assert progress.cleanup_error is cleanup_error
    assert progress.finished is False
    assert progress.is_finished is False
    assert progress.settled is False
    assert progress.terminal_outcome is None
    assert cancellable.is_cancelled is True
    assert cancellable.is_complete is False
    assert stage.registrations == 1
    assert stage.writes == ["sent"]


def test_duplicate_cancel_does_not_reregister_same_intent() -> None:
    stage = _Stage()
    cleanup_error = IOError("cleanup")
    cancellable = task.CancellableTask[str]()
    recorder = _TransitionRecorder()
    cancellable.cancellation_progress.add_listener(recorder)

    def handler() -> None:
        stage.register_stop_intent()
        raise cleanup_error

    cancellable.set_cancel_handler(handler)

    with pytest.raises(IOError) as first:
        cancellable.cancel()
    assert first.value is cleanup_error

    with pytest.raises(IOError) as second:
        cancellable.cancel()
    assert second.value is cleanup_error

    assert stage.registrations == 1
    assert stage.writes == ["sent"]
    request = cancellable.cancellation_progress.request
    assert request is not None
    assert request.sequence == 1
    assert recorder.labels == ["requested", "cleanup_error"]
    assert recorder.calls == 2

    cancellable.cancellation_progress.remove_listener(recorder)
    # Removing an observer that is no longer registered is a no-op.
    cancellable.cancellation_progress.remove_listener(recorder)


def test_late_result_after_failed_cleanup_settles_once_and_is_traceable() -> None:
    stage = _Stage()
    cleanup_error = IOError("cleanup")
    cancellable = task.CancellableTask[str]()
    group = task.when_all([cancellable])
    race = task.when_any([cancellable])
    recorder = _TransitionRecorder()
    cancellable.cancellation_progress.add_listener(recorder)

    def handler() -> None:
        stage.register_stop_intent()
        raise cleanup_error

    cancellable.set_cancel_handler(handler)

    with pytest.raises(IOError) as raised:
        cancellable.cancel()
    assert raised.value is cleanup_error
    assert not cancellable.is_complete
    assert not group.is_complete
    assert not race.is_complete

    # The started activity's worker response arrives after the failed cleanup.
    cancellable.complete("late-result")

    # The original success read path explains the result, and every observer
    # receives exactly one completion notification chain.
    assert cancellable.is_complete is True
    assert cancellable.result == "late-result"
    assert cancellable.get_result() == "late-result"
    assert group.is_complete is True
    assert group.get_result() == ["late-result"]
    assert race.is_complete is True
    assert race.get_result() is cancellable

    progress = cancellable.cancellation_progress
    assert progress.finished is True
    assert progress.terminal_outcome == "completed"
    assert progress.terminal_value == "late-result"
    # The cancellation evidence is preserved even though the late result won.
    assert progress.requested is True
    assert progress.request is not None
    assert progress.request.sequence == 1
    assert progress.cleanup_failed is True
    assert progress.cleanup_error is cleanup_error
    assert stage.registrations == 1
    assert recorder.labels == [
        "requested",
        "cleanup_error",
        "terminal:completed",
    ]

    # Once the late result settled the task, further cancels use the existing
    # completed-task rejection path and do not touch the handler again.
    assert cancellable.cancel() is False
    assert progress.terminal_outcome == "completed"
    assert stage.registrations == 1


def test_late_worker_response_after_final_cancellation_is_not_second_terminal() -> None:
    cancellable = task.CancellableTask[str]()
    progress = cancellable.cancellation_progress

    assert cancellable.cancel() is True
    assert cancellable.is_cancelled is True
    assert progress.finished is True
    assert progress.terminal_outcome == "cancelled"
    with pytest.raises(task.TaskCancelledError):
        cancellable.get_result()

    # A worker response arriving after the final cancellation decision must not
    # settle the same task a second time.
    with pytest.raises(ValueError, match="already completed"):
        cancellable.complete("late")
    with pytest.raises(ValueError, match="already completed"):
        cancellable.fail("late-failure", RuntimeError("late"))

    assert progress.terminal_outcome == "cancelled"
    assert cancellable.cancel() is False
    with pytest.raises(task.TaskCancelledError):
        cancellable.get_result()


def test_completion_before_cancel_keeps_success_and_rejects_cancel() -> None:
    handler_calls: list[str] = []
    cancellable = task.CancellableTask[str]()
    cancellable.set_cancel_handler(lambda: handler_calls.append("handler"))

    cancellable.complete("old-success")

    # The old success return still explains the result.
    assert cancellable.get_result() == "old-success"
    assert cancellable.result == "old-success"
    # The already-completed task rejects cancellation without registering intent
    # or invoking the handler.
    assert cancellable.cancel() is False
    assert handler_calls == []
    assert cancellable.is_cancelled is False

    progress = cancellable.cancellation_progress
    assert progress.requested is False
    assert progress.request is None
    assert progress.finished is True
    assert progress.terminal_outcome == "completed"
    assert progress.terminal_value == "old-success"
    assert cancellable.get_result() == "old-success"


def test_successful_cancel_records_cleanup_and_cancelled_terminal() -> None:
    cancellable = task.CancellableTask[None]()
    recorder = _TransitionRecorder()
    cancellable.cancellation_progress.add_listener(recorder)
    cleanup_ran: list[str] = []

    def handler() -> None:
        cleanup_ran.append("cleanup")

    cancellable.set_cancel_handler(handler)

    assert cancellable.cancel() is True
    assert cleanup_ran == ["cleanup"]

    progress = cancellable.cancellation_progress
    assert progress.requested is True
    assert progress.cleanup_started is True
    assert progress.cleanup_succeeded is True
    assert progress.cleanup_error is None
    assert progress.finished is True
    assert progress.terminal_outcome == "cancelled"
    assert cancellable.is_cancelled is True
    with pytest.raises(task.TaskCancelledError):
        cancellable.get_result()
    assert recorder.labels == ["requested", "terminal:cancelled"]


def test_failed_worker_response_records_failed_terminal_without_intent() -> None:
    cancellable = task.CancellableTask[str]()
    worker_error = ValueError("worker failed")

    cancellable.fail("worker failed", worker_error)

    progress = cancellable.cancellation_progress
    assert progress.requested is False
    assert progress.finished is True
    assert progress.terminal_outcome == "failed"
    assert progress.terminal_error is cancellable.get_exception()
    assert isinstance(cancellable.get_exception(), task.TaskFailedError)


def test_progress_snapshot_reports_independent_facts() -> None:
    cancellable = task.CancellableTask()
    assert cancellable.cancellation_progress.snapshot() == {
        "requested": False,
        "request_sequence": None,
        "cleanup_started": False,
        "cleanup_succeeded": False,
        "cleanup_failed": False,
        "cleanup_error": None,
        "finished": False,
        "terminal_outcome": None,
    }

    stage = _Stage()
    error = RuntimeError("boom")

    def handler() -> None:
        stage.register_stop_intent()
        raise error

    cancellable.set_cancel_handler(handler)
    with pytest.raises(RuntimeError):
        cancellable.cancel()

    snapshot = cancellable.cancellation_progress.snapshot()
    assert snapshot["requested"] is True
    assert snapshot["request_sequence"] == 1
    assert snapshot["cleanup_failed"] is True
    assert "RuntimeError" in snapshot["cleanup_error"]
    assert snapshot["finished"] is False
    assert snapshot["terminal_outcome"] is None
