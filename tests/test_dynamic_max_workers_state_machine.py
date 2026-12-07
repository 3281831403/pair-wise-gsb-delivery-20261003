"""In-process tests for the dynamic resize state machine.

Spawning real worker processes is not possible in every environment, so the
executor manager thread is driven manually with fake processes and queues.
The fakes reproduce the worker handshake (call items are consumed as soon as
they are dispatched and a clean exit sends the worker PID back). Every
scenario uses a bounded number of manager-loop iterations, which makes the
shrink/grow guarantees deterministic and fast.
"""

import queue

import pytest

from loky.process_executor import _ExecutorManagerThread, _ResultItem


def echo(value):
    return value


class FakeQueue:
    def __init__(self, max_size=100):
        self._maxsize = max_size
        self._items = []

    def full(self):
        return len(self._items) >= self._maxsize

    def put(self, item, block=True):
        self._items.append(item)

    def put_nowait(self, item):
        if self.full():
            raise queue.Full
        self._items.append(item)

    def get(self, block=False):
        if not self._items:
            raise queue.Empty
        return self._items.pop(0)


class FakeLock:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def acquire(self, *args, **kwargs):
        return True

    def release(self):
        return None


class FakeProcess:
    def __init__(self, pid):
        self.pid = pid
        self.name = f"FakeProcess-{pid}"
        self.sentinel = pid
        self.exitcode = None
        self.alive = True
        self._worker_exit_lock = FakeLock()
        self._worker_exit_lock.acquire()

    def is_alive(self):
        return self.alive

    def join(self):
        self.alive = False


class FakeFlags:
    def __init__(self):
        self.shutdown = False
        self.broken = None
        self.kill_workers = False


class FakeFuture:
    def __init__(self):
        self.cancelled = False
        self.done = False
        self.result = None

    def set_running_or_notify_cancel(self):
        return not self.cancelled

    def set_result(self, result):
        self.result = result
        self.done = True


class FakeWorkItem:
    def __init__(self, work_id):
        self.work_id = work_id
        self.future = FakeFuture()
        self.fn = echo
        self.args = (work_id,)
        self.kwargs = {}


class FakeExecutor:
    def __init__(self, max_workers):
        self._max_workers = max_workers
        self._processes = {}
        self._running_work_items = []
        self._pending_work_items = {}
        self._work_ids = queue.Queue()
        self._processes_management_lock = FakeLock()
        self._flags = FakeFlags()
        self._next_pid = 100

    def _adjust_process_count(self):
        while len(self._processes) < self._max_workers:
            pid = self._next_pid
            self._next_pid += 1
            self._processes[pid] = FakeProcess(pid)


class ResizeHarness:
    def __init__(self, max_workers):
        self.executor = FakeExecutor(max_workers)
        manager = _ExecutorManagerThread.__new__(_ExecutorManagerThread)
        manager.executor_reference = lambda: self.executor
        manager.processes = self.executor._processes
        manager.call_queue = FakeQueue()
        manager.work_ids_queue = self.executor._work_ids
        manager.pending_work_items = self.executor._pending_work_items
        manager.running_work_items = self.executor._running_work_items
        manager.processes_management_lock = (
            self.executor._processes_management_lock
        )
        manager.executor_flags = self.executor._flags
        manager.n_pending_shutdown = 0
        manager.n_sentinels_sent = 0
        manager.n_resized_workers = 0
        manager.recycling_warned = False
        self.manager = manager
        self._next_work_id = 0

    def set_target(self, target):
        self.executor._max_workers = target

    def step(self):
        # One manager-loop iteration without the blocking wait.
        self.manager.adjust_process_count()
        self.manager.add_call_item_to_queue()
        # Real workers dequeue dispatched call items immediately; only the
        # resize sentinels stay visible in the fake queue.
        self.manager.call_queue._items = [
            item for item in self.manager.call_queue._items if item is None
        ]

    def submit(self, count):
        for _ in range(count):
            work_id = self._next_work_id
            self._next_work_id += 1
            self.executor._pending_work_items[work_id] = FakeWorkItem(
                work_id
            )
            self.executor._work_ids.put(work_id)

    def finish(self, work_id):
        # The worker returns its result through the result queue.
        self.manager.process_result_item(_ResultItem(work_id, result=work_id))

    def acknowledge_sentinel(self):
        assert self.manager.call_queue._items[0] is None
        self.manager.call_queue.get()
        pid = next(iter(self.executor._processes))
        self.manager.process_result_item(pid)

    @property
    def running(self):
        return len(self.executor._running_work_items)

    @property
    def processes(self):
        return len(self.executor._processes)

    @property
    def pending(self):
        return self.manager.n_pending_shutdown

    @property
    def sentinels(self):
        return self.manager.n_sentinels_sent

    @property
    def retired(self):
        return self.manager.n_resized_workers


def test_shrink_blocks_dispatch_until_target_is_reached_then_grows_back():
    harness = ResizeHarness(max_workers=2)
    harness.step()
    assert harness.processes == 2

    # Two in-flight tasks; the first one completes, the other stays running.
    harness.submit(2)
    harness.step()
    assert harness.running == 2
    harness.finish(0)
    harness.step()
    assert harness.running == 1

    # Shrink to one: the new target applies at once and a sentinel is queued
    # for the idle worker while the long task keeps running.
    harness.set_target(1)
    harness.step()
    assert harness.pending == 1
    assert harness.sentinels == 1

    # Short tasks registered during the shrink must not start: the single
    # allowed slot is still occupied by the long task.
    harness.submit(3)
    harness.step()
    assert harness.running == 1
    assert all(
        work_id in harness.executor._pending_work_items
        for work_id in (1, 2, 3, 4)
    )

    # The idle worker honors the sentinel and exits.
    harness.acknowledge_sentinel()
    assert harness.processes == 1
    assert harness.retired == 1
    assert harness.pending == 0

    # Once the long task ends, queued items run one at a time, in order.
    harness.finish(1)
    harness.step()
    assert harness.executor._running_work_items == [2]
    for work_id in (2, 3, 4):
        harness.finish(work_id)
        harness.step()
    assert all(
        work_id not in harness.executor._pending_work_items
        for work_id in (2, 3, 4)
    )

    # Growing back replenishes with a brand new worker and keeps history.
    harness.set_target(2)
    harness.step()
    assert harness.processes == 2
    assert harness.pending == 0
    assert harness.retired == 1


def test_grow_withdraws_request_not_sent_to_a_process():
    harness = ResizeHarness(max_workers=2)
    harness.step()
    harness.submit(2)
    harness.step()
    assert harness.running == 2

    # Both workers are busy: no sentinel can be sent before the target grows.
    harness.set_target(1)
    harness.step()
    assert harness.pending == 1
    assert harness.sentinels == 0

    harness.set_target(2)
    harness.step()
    assert harness.pending == 0
    assert harness.retired == 0
    assert harness.processes == 2


def test_sentinel_already_sent_cannot_be_withdrawn():
    harness = ResizeHarness(max_workers=2)
    harness.step()
    harness.submit(1)
    harness.step()
    harness.finish(0)
    harness.step()

    harness.set_target(1)
    harness.step()
    assert harness.sentinels == 1

    # Growing back before the worker reads the sentinel does not cancel it:
    # the request stays pending until the exit is acknowledged, and no extra
    # process is spawned beyond the target meanwhile.
    harness.set_target(2)
    harness.step()
    assert harness.pending == 1
    assert harness.processes == 2

    harness.acknowledge_sentinel()
    assert harness.retired == 1
    harness.step()
    assert harness.processes == 2


def test_partial_grow_keeps_sentinel_backed_requests():
    harness = ResizeHarness(max_workers=4)
    harness.step()
    # Three long tasks keep three workers busy, only one worker is idle.
    harness.submit(3)
    harness.step()
    assert harness.running == 3

    harness.set_target(1)
    harness.step()
    assert harness.pending == 3
    assert harness.sentinels == 1

    # Growing to two still requires two exits (4 -> 2). The sentinel is
    # unavoidable; the remaining unsent request is partially withdrawn.
    harness.set_target(2)
    harness.step()
    assert harness.pending == 2
    assert harness.sentinels == 2

    harness.acknowledge_sentinel()
    harness.acknowledge_sentinel()
    assert harness.retired == 2
    # The three busy workers already cover the target of two: the retired
    # workers are not replenished until busy slots are released.
    assert harness.processes == 2
    for work_id in range(3):
        harness.finish(work_id)
        harness.step()
    assert harness.processes == 2


def test_repeated_adjustment_of_same_target_is_idempotent():
    harness = ResizeHarness(max_workers=3)
    harness.step()
    harness.submit(1)
    harness.step()
    harness.finish(0)
    harness.step()

    harness.set_target(1)
    harness.step()
    harness.set_target(1)
    harness.step()
    assert harness.pending == 2
    harness.acknowledge_sentinel()
    harness.acknowledge_sentinel()
    assert harness.processes == 1
    assert harness.retired == 2

    harness.set_target(3)
    harness.step()
    harness.set_target(3)
    harness.step()
    assert harness.processes == 3
    assert harness.pending == 0
    assert harness.retired == 2


def test_setter_validation_and_pre_submit_resize():
    from loky.process_executor import ProcessPoolExecutor

    # Validation logic without constructing real queues/processes.
    executor = ProcessPoolExecutor.__new__(ProcessPoolExecutor)
    executor._max_workers = 2
    executor._executor_manager_thread = None
    executor._executor_manager_thread_wakeup = None
    executor._shutdown_lock = FakeLock()

    for bad in (0, -3):
        with pytest.raises(ValueError):
            executor.max_workers = bad
    for bad in (1.5, "2", True):
        with pytest.raises(TypeError):
            executor.max_workers = bad
    assert executor.max_workers == 2

    # A resize before the first submit only updates the target: no manager
    # thread exists yet and no retirement is recorded.
    executor.max_workers = 1
    assert executor.max_workers == 1
    assert executor._executor_manager_thread is None
    assert executor.n_pending_worker_retirements == 0
    assert executor.n_retired_workers == 0
