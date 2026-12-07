"""Deterministic acceptance tests for the local handoff/cancel race.

These tests drive the real ``_ExecutorManagerThread.add_call_item_to_queue``
logic with an in-process call queue whose commit point is scriptable. No
real worker processes and no OS pipes are needed: the local queue models the
boundary at which a ``_CallItem`` becomes owned by the executable side, and a
small drainer acts as the worker side by executing the call and handing a
real ``_ResultItem`` back through ``process_result_item``.

The two race injections described in the task are covered:

* the queue reports a failure *before* accepting the call;
* the queue accepts the call and synchronously runs a cancel check at the
  commit point.

The verified invariants are:

* a failed pre-commit handoff leaves no orphan RUNNING ownership state;
* every work id reaches a single terminal state;
* each accepted call is delivered and executed exactly once;
* a handoff failure is reported with a dedicated ``TaskHandoffError`` that
  the outer layer can distinguish from task results and from a broken pool;
* work ids waiting before and after the failure are still processed;
* the caller can re-wait the failed id and then visibly choose to stop or to
  resubmit.
"""

import queue
import struct
import threading
from collections import deque
from pickle import PicklingError

import pytest

import loky
from loky._base import Future
from loky.process_executor import (
    BrokenProcessPool,
    TaskHandoffError,
    _CallItem,
    _ExecutorFlags,
    _ExecutorManagerThread,
    _ResultItem,
    _SafeQueue,
    _WorkItem,
    _settle_handoff_failure,
)


def _identity(value):
    return value


def _raise_value_error():
    raise ValueError("normal task failure")


class RecordingCall:
    """Task callable recording how many times the worker side runs it."""

    def __init__(self, token, result=None, error=None):
        self.token = token
        self.result = self.token if result is None else result
        self.error = error
        self.executions = []
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            self.executions.append(threading.get_ident())
        if self.error is not None:
            raise self.error
        return self.result


class CommitQueueRejected(Exception):
    """Raised by :class:`ScriptedCommitQueue` before it accepts a call."""

    def __init__(self, work_id):
        self.work_id = work_id
        super().__init__(
            f"scripted handoff failure before accept for work {work_id}"
        )


class ScriptedCommitQueue:
    """In-process call queue with a definable, scriptable commit point.

    ``put`` is the commit boundary of the modeled handoff: a call is either
    rejected before the queue stores it (``fail_ids`` / ``fail_once``) or
    accepted into the queue and optionally runs a synchronous ``commit_hook``
    while ``put`` is still on the manager thread.
    """

    def __init__(
        self, *, fail_ids=(), fail_once=False, fail_all=False, commit_hook=None
    ):
        self._items = deque()
        self._condition = threading.Condition(threading.Lock())
        self.fail_ids = set(fail_ids)
        self.fail_once = fail_once
        self.fail_all = fail_all
        self.commit_hook = commit_hook
        self.put_count = 0
        self.accepted_ids = []
        self.rejected_ids = []
        self.put_items = []
        self.closed = False
        self._failed_once = False

    def full(self):
        return False

    def put(self, item, block=True):
        self.put_count += 1
        self.put_items.append(item)

        if item is None:
            # Shutdown sentinel, same contract as the real call queue.
            with self._condition:
                self._items.append(None)
                self._condition.notify_all()
            return

        work_id = item.work_id
        should_fail = work_id in self.fail_ids or (
            self.fail_all
            or (self.fail_once and not self._failed_once)
        )
        if should_fail:
            self._failed_once = True
            self.rejected_ids.append(work_id)
            raise CommitQueueRejected(work_id)

        # ---- commit point: the executable side now owns the call ----
        with self._condition:
            self._items.append(item)
            self.accepted_ids.append(work_id)
            self._condition.notify_all()

        if self.commit_hook is not None:
            # Runs synchronously inside put(), i.e. ordered at the commit
            # boundary and on the manager thread.
            self.commit_hook(item, self)

    def put_nowait(self, item):
        return self.put(item, block=False)

    def get(self, block=True, timeout=None):
        with self._condition:
            if not block:
                try:
                    return self._items.popleft()
                except IndexError:
                    raise queue.Empty
            if timeout is None:
                while not self._items:
                    self._condition.wait()
            elif not self._condition.wait_for(
                lambda: bool(self._items), timeout
            ):
                raise queue.Empty
            return self._items.popleft()

    def get_nowait(self):
        return self.get(block=False)

    def close(self):
        self.closed = True
        with self._condition:
            self._condition.notify_all()

    def join_thread(self):
        # The local queue has no background feeder thread.
        pass


class _FakeWakeup:
    def __init__(self):
        self.wake_count = 0
        self.closed = False

    def wakeup(self):
        self.wake_count += 1

    def clear(self):
        pass

    def close(self):
        self.closed = True


class _FakeResultQueue:
    def close(self):
        pass


class LocalHarness:
    """Minimal executor stand-in hosting the real manager thread logic.

    Only the attributes accessed by ``_ExecutorManagerThread`` and the
    handoff/result methods are provided; no ``multiprocessing`` pipes or
    worker processes are created.
    """

    def __init__(self, call_queue=None):
        self._shutdown_lock = threading.Lock()
        self._flags = _ExecutorFlags(self._shutdown_lock)
        self._processes = {}
        self._call_queue = call_queue or ScriptedCommitQueue()
        self._result_queue = _FakeResultQueue()
        self._work_ids = queue.Queue()
        self._pending_work_items = {}
        self._running_work_items = []
        self._processes_management_lock = threading.Lock()
        self._executor_manager_thread_wakeup = _FakeWakeup()

        self.manager = _ExecutorManagerThread(self)

        self._next_id = 0
        self._drainer_stop = threading.Event()
        self._loop_stop = threading.Event()
        self._drainer = threading.Thread(
            target=self._drain_loop,
            name="local-worker-side",
            daemon=True,
        )
        self._drainer_started = False
        self._manager_started = False

    def submit(self, fn, *args, **kwargs):
        # Mirrors ProcessPoolExecutor.submit registration, minus the
        # process/manager startup which is irrelevant to the handoff.
        with self._flags.shutdown_lock:
            future = Future()
            work_item = _WorkItem(future, fn, args, kwargs)
            work_id = self._next_id
            self._next_id += 1
            self._pending_work_items[work_id] = work_item
            self._work_ids.put(work_id)
            self._executor_manager_thread_wakeup.wakeup()
            return future, work_id

    def process_call_item(self, call_item):
        # The local worker side executes the call and reports the result
        # through the same manager entry point used by real result items.
        try:
            result = call_item()
            result_item = _ResultItem(call_item.work_id, result=result)
        except Exception as exc:
            result_item = _ResultItem(call_item.work_id, exception=exc)
        self.manager.process_result_item(result_item)

    def drain_committed(self):
        """Execute every call currently committed to the local queue."""
        while True:
            try:
                item = self._call_queue.get_nowait()
            except queue.Empty:
                return
            if item is None:
                return
            self.process_call_item(item)

    def _drain_loop(self):
        while not self._drainer_stop.is_set():
            try:
                item = self._call_queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is None:
                return
            self.process_call_item(item)

    def start_background(self, run_manager_loop=False):
        self._drainer.start()
        self._drainer_started = True
        if run_manager_loop:
            # The local worker delivers results out-of-band via
            # process_result_item, so the loop only needs to re-run the
            # handoff pump at a short cadence.
            def wait_for_handoff_step():
                self._loop_stop.wait(0.01)
                return None, False, None

            self.manager.wait_result_broken_or_wakeup = wait_for_handoff_step
            self.manager.start()
            self._manager_started = True
        return self

    def shutdown(self):
        self._flags.flag_as_shutting_down()
        self._loop_stop.set()
        self._drainer_stop.set()
        try:
            self._call_queue.put_nowait(None)
        except Exception:
            pass
        if self._manager_started:
            self.manager.join(10)
        if self._drainer_started:
            self._drainer.join(10)
        self._call_queue.close()
        manager_stopped = not (
            self._manager_started and self.manager.is_alive()
        )
        drainer_stopped = not (
            self._drainer_started and self._drainer.is_alive()
        )
        return manager_stopped, drainer_stopped

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.shutdown()
        return False


def test_handoff_error_is_public_and_distinct_from_pool_errors():
    assert loky.TaskHandoffError is TaskHandoffError
    assert issubclass(TaskHandoffError, RuntimeError)
    assert not issubclass(TaskHandoffError, BrokenProcessPool)


def test_failure_before_accept_leaves_no_running_state_and_keeps_others():
    # One id (1) is rejected before the queue accepts it; ids 0 and 2 are
    # already waiting on either side of the failure.
    queue = ScriptedCommitQueue(fail_ids={1})
    with LocalHarness(queue) as harness:
        task_before = RecordingCall("before", result="zero")
        task_bad = RecordingCall("bad")
        task_after = RecordingCall("after", result="two")

        future_before, id_before = harness.submit(task_before)
        future_bad, id_bad = harness.submit(task_bad)
        future_after, id_after = harness.submit(task_after)
        assert (id_before, id_bad, id_after) == (0, 1, 2)

        harness.manager.add_call_item_to_queue()

        # The pre-commit failure is reported as a dedicated, causal error.
        with pytest.raises(TaskHandoffError) as exc_info:
            future_bad.result(timeout=5)
        handoff_error = exc_info.value
        assert isinstance(handoff_error.__cause__, CommitQueueRejected)
        assert handoff_error.__cause__.work_id == id_bad
        assert future_bad.exception(timeout=5) is handoff_error
        # Re-waiting the same failed id reports the same terminal report.
        with pytest.raises(TaskHandoffError):
            future_bad.result(timeout=5)

        # No unowned RUNNING marker or pending record survives the failure.
        assert queue.rejected_ids == [id_bad]
        assert queue.accepted_ids == [id_before, id_after]
        assert id_bad not in harness._running_work_items
        assert id_bad not in harness._pending_work_items
        assert harness._running_work_items == [id_before, id_after]
        assert not future_bad.cancelled()
        assert harness._executor_manager_thread_wakeup.wake_count >= 1
        assert task_bad.executions == []

        # The neighbouring committed calls are still processed.
        harness.drain_committed()

        assert future_before.result(timeout=5) == "zero"
        assert future_after.result(timeout=5) == "two"
        assert len(task_before.executions) == 1
        assert len(task_after.executions) == 1
        assert harness._running_work_items == []
        assert harness._pending_work_items == {}


def test_handoff_failure_is_distinguishable_from_normal_task_failure():
    queue = ScriptedCommitQueue(fail_all=True)
    with LocalHarness(queue) as harness:
        future_handoff, _ = harness.submit(_identity)
        harness.manager.add_call_item_to_queue()
        handoff_exc = future_handoff.exception(timeout=5)
        assert isinstance(handoff_exc, TaskHandoffError)
        assert not isinstance(handoff_exc, BrokenProcessPool)

    with LocalHarness() as harness:
        future_task, _ = harness.submit(_raise_value_error)
        harness.manager.add_call_item_to_queue()
        harness.drain_committed()
        with pytest.raises(ValueError, match="normal task failure"):
            future_task.result(timeout=5)
        assert not isinstance(future_task.exception(timeout=5),
                              TaskHandoffError)


def test_accept_then_synchronous_cancel_check_makes_cancel_ineffective():
    cancel_checks = []

    def commit_hook(call_item, queue):
        # Synchronous cancel check at the queue commit point, mirroring the
        # race where the queue accepts the call and immediately probes cancel.
        future = harness._pending_work_items[call_item.work_id].future
        cancel_succeeded = future.cancel()
        cancel_checks.append(
            (call_item.work_id, cancel_succeeded, future.cancelled())
        )

    queue = ScriptedCommitQueue(commit_hook=commit_hook)
    with LocalHarness(queue) as harness:
        task = RecordingCall("committed", result="done")
        future, work_id = harness.submit(task)

        harness.manager.add_call_item_to_queue()

        # The claim moved the future to RUNNING before the commit hook, so the
        # cancel check cannot succeed even though it runs after acceptance.
        assert cancel_checks == [(work_id, False, False)]
        assert queue.accepted_ids == [work_id]
        assert future.running()
        delivered_call_items = [
            item for item in queue.put_items if isinstance(item, _CallItem)
        ]
        assert len(delivered_call_items) == 1
        assert delivered_call_items[0].work_id == work_id

        # The accepted call is executed normally, exactly once.
        harness.drain_committed()
        assert future.result(timeout=5) == "done"
        assert not future.cancelled()
        assert len(task.executions) == 1
        assert harness._running_work_items == []
        assert harness._pending_work_items == {}


def test_cancel_before_claim_confirms_the_call_was_never_delivered():
    queue = ScriptedCommitQueue()
    with LocalHarness(queue) as harness:
        task_ok = RecordingCall("ok", result="ok")
        future_ok, id_ok = harness.submit(task_ok)
        future_cancelled, id_cancelled = harness.submit(
            RecordingCall("never-delivered")
        )

        # Cancel lands while the id is still waiting in the work-id queue,
        # before the manager claims it.
        assert future_cancelled.cancel() is True

        harness.manager.add_call_item_to_queue()

        assert future_cancelled.cancelled()
        assert queue.accepted_ids == [id_ok]
        assert id_cancelled not in queue.accepted_ids
        assert id_cancelled not in harness._pending_work_items
        assert id_cancelled not in harness._running_work_items

        harness.drain_committed()
        assert future_ok.result(timeout=5) == "ok"
        assert len(task_ok.executions) == 1


def test_manager_loop_survives_handoff_failure_and_processes_neighbours():
    queue = ScriptedCommitQueue(fail_ids={1})
    harness = LocalHarness(queue).start_background(run_manager_loop=True)
    try:
        task_before = RecordingCall("before", result="zero")
        task_after = RecordingCall("after", result="two")
        future_before, id_before = harness.submit(task_before)
        future_bad, id_bad = harness.submit(RecordingCall("bad"))
        future_after, id_after = harness.submit(task_after)

        # The failure is reported on the bad id while the manager thread stays
        # alive and the executor is not flagged broken.
        with pytest.raises(TaskHandoffError):
            future_bad.result(timeout=15)
        assert harness._flags.broken is None
        assert harness.manager.is_alive()
        assert queue.rejected_ids == [id_bad]
        assert queue.accepted_ids == [id_before, id_after]

        assert future_before.result(timeout=15) == "zero"
        assert future_after.result(timeout=15) == "two"
        assert len(task_before.executions) == 1
        assert len(task_after.executions) == 1
        assert harness._running_work_items == []
        assert harness._pending_work_items == {}

        manager_stopped, drainer_stopped = harness.shutdown()
        assert manager_stopped and drainer_stopped
        assert not harness.manager.is_alive()
        assert harness._call_queue.closed
    finally:
        harness.shutdown()


def test_outer_rewait_failed_id_then_resubmit_is_visible():
    # The single first handoff fails; every later call (including the
    # caller's resubmission) is accepted and executed.
    queue = ScriptedCommitQueue(fail_once=True)
    harness = LocalHarness(queue).start_background(run_manager_loop=True)
    try:
        future_bad, id_bad = harness.submit(RecordingCall("bad"))

        def outer_wait(future):
            # Outer layer decision point: distinguish the handoff report
            # from a normal result so it can choose stop vs resubmit.
            try:
                return "result", future.result(timeout=15)
            except TaskHandoffError as exc:
                return "handoff_failed", exc

        decision, report = outer_wait(future_bad)
        assert decision == "handoff_failed"
        assert isinstance(report, TaskHandoffError)
        assert isinstance(report.__cause__, CommitQueueRejected)

        # The outer layer re-waits the same number after the failure and gets
        # the same distinguishable report instead of hanging.
        with pytest.raises(TaskHandoffError):
            future_bad.result(timeout=5)
        assert isinstance(future_bad.exception(timeout=5), TaskHandoffError)

        # Caller-visible recovery decision: resubmit a fresh call.
        replacement = RecordingCall("resubmitted", result="recovered")
        future_new, id_new = harness.submit(replacement)
        assert id_new == id_bad + 1
        assert future_new.result(timeout=15) == "recovered"
        assert future_new.exception(timeout=5) is None
        assert len(replacement.executions) == 1

        # The old failure remains a handoff failure and is not confused with
        # the successful replacement result.
        assert isinstance(future_bad.exception(timeout=5), TaskHandoffError)
        assert harness._flags.broken is None

        assert harness.shutdown()[0]
    finally:
        harness.shutdown()


def test_outer_stop_decision_after_failure_shuts_down_cleanly():
    queue = ScriptedCommitQueue(fail_once=True)
    harness = LocalHarness(queue).start_background(run_manager_loop=True)
    try:
        # The failing id is submitted first so the scripted once-failure
        # targets it; the neighbouring good id is already waiting too.
        future_bad, _ = harness.submit(RecordingCall("bad"))
        good_task = RecordingCall("good", result="alive")
        future_good, _ = harness.submit(good_task)

        with pytest.raises(TaskHandoffError):
            future_bad.result(timeout=15)
        assert future_good.result(timeout=15) == "alive"
        assert len(good_task.executions) == 1

        manager_was_alive = harness.manager.is_alive()
        # The outer layer chooses to stop rather than resubmit.
        manager_stopped, drainer_stopped = harness.shutdown()

        assert manager_was_alive
        assert manager_stopped and drainer_stopped
        assert not harness.manager.is_alive()
        assert harness._call_queue.closed
        assert harness._flags.broken is None
        assert harness._pending_work_items == {}
        assert harness._running_work_items == []
    finally:
        harness.shutdown()


def test_settle_handoff_failure_reconciles_once_and_is_idempotent():
    future = Future()
    work_item = _WorkItem(future, _identity, (), {})
    pending = {7: work_item}
    running = [7]
    first_error = TaskHandoffError("first report")

    removed = _settle_handoff_failure(pending, running, 7, first_error)
    assert removed is work_item
    assert pending == {}
    assert running == []
    assert future.exception(timeout=5) is first_error

    # A repeated reconciliation for the same number is a no-op and must not
    # overwrite the single terminal report.
    assert (
        _settle_handoff_failure(
            pending, running, 7, RuntimeError("second report")
        )
        is None
    )
    assert future.exception(timeout=5) is first_error

    # A concurrently cancelled future must not make reconciliation raise.
    cancelled_future = Future()
    assert cancelled_future.cancel() is True
    cancelled_item = _WorkItem(cancelled_future, _identity, (), {})
    cancelled_pending = {8: cancelled_item}
    _settle_handoff_failure(
        cancelled_pending, [8], 8, TaskHandoffError("late report")
    )
    assert cancelled_pending == {}
    assert cancelled_future.cancelled()


def test_safe_queue_feeder_error_uses_shared_reconciliation():
    # Exercise the refactored feeder error hook without constructing a real
    # multiprocessing queue (which needs OS pipes in restricted environments).
    queue = object.__new__(_SafeQueue)
    queue.shutdown_lock = threading.Lock()
    queue.thread_wakeup = _FakeWakeup()
    queue.executor_flags = _ExecutorFlags(queue.shutdown_lock)

    future = Future()
    work_item = _WorkItem(future, _identity, (), {})
    queue.pending_work_items = {3: work_item}
    queue.running_work_items = [3]
    call_item = _CallItem(3, _identity, (), {})

    queue._on_queue_feeder_error(RuntimeError("pickle boom"), call_item)

    feeder_error = future.exception(timeout=5)
    assert isinstance(feeder_error, PicklingError)
    assert queue.pending_work_items == {}
    assert queue.running_work_items == []
    assert queue.thread_wakeup.wake_count == 1

    # A struct.error (oversized call) keeps its dedicated report type.
    future_large = Future()
    large_item = _WorkItem(future_large, _identity, (), {})
    queue.pending_work_items = {4: large_item}
    queue.running_work_items = [4]
    large_call = _CallItem(4, _identity, (), {})
    queue._on_queue_feeder_error(struct.error("too large"), large_call)
    assert isinstance(future_large.exception(timeout=5), RuntimeError)
    assert "too large" in str(future_large.exception(timeout=5))
    assert queue.pending_work_items == {}
    assert queue.running_work_items == []
