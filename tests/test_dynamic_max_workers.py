"""Tests for the dynamic (non-blocking) resize of ProcessPoolExecutor.

The resize is observed with controlled worker states (multiprocessing
events) and a bounded number of manager-loop iterations, instead of relying
on fixed sleeps. The checks cover the following guarantees:

* changing the target is immediately observable and never waits for the
  already running (possibly very long) tasks;
* futures submitted before the resize remain valid and keep their result;
* after a shrink, queued items do not start until the number of running
  items fits the new target;
* growing the pool withdraws shutdown requests that have not been sent yet,
  while sentinels already delivered to a process cannot be withdrawn;
* the target and the number of workers that effectively retired stay
  queryable across repeated adjustments.
"""

import time

import pytest

from loky import process_executor
from loky.backend import get_context


CONTEXTS = [get_context("loky"), get_context("spawn")]
STEP_TIMEOUT = 20


def block_until(event, value):
    """Worker that stays busy until ``event`` is set and returns ``value``."""
    event.wait()
    return value


def echo(value):
    return value


def wait_for_state(predicate, timeout=STEP_TIMEOUT):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached before timeout")


@pytest.fixture(params=CONTEXTS, ids=lambda ctx: ctx.get_start_method())
def context(request):
    return request.param


def make_executor(context, max_workers):
    return process_executor.ProcessPoolExecutor(
        max_workers=max_workers, context=context
    )


def test_shrink_is_immediate_and_keeps_running_futures(context):
    # Two in-flight tasks, one of which will not finish during the test.
    block_event = context.Event()
    executor = make_executor(context, max_workers=2)
    try:
        first = executor.submit(echo, 1)
        blocked = executor.submit(block_until, block_event, 2)
        wait_for_state(lambda: first.done())
        wait_for_state(
            lambda: len(
                executor._executor_manager_thread.running_work_items
            )
            == 1
        )

        # The change is observable right away, without the long task ending.
        executor.max_workers = 1
        assert executor.max_workers == 1
        manager = executor._executor_manager_thread
        assert manager.n_pending_shutdown == 1

        # Keep registering short tasks while the pool is shrunk.
        shorts = [executor.submit(echo, idx) for idx in range(3, 6)]

        # No queued item starts as long as the long task still occupies the
        # only allowed slot: both original futures are preserved.
        assert not blocked.done()
        assert all(not f.done() for f in shorts)
        assert len(manager.running_work_items) == 1

        # Releasing the long task lets the queued items run, in submission
        # order, on the single surviving worker.
        block_event.set()
        assert blocked.result(STEP_TIMEOUT) == 2
        assert [f.result(STEP_TIMEOUT) for f in shorts] == [3, 4, 5]
        assert first.result(STEP_TIMEOUT) == 1

        # Exactly one worker retired to honor the shrink request.
        wait_for_state(lambda: executor.n_retired_workers == 1)
        assert executor.n_pending_worker_retirements == 0
        wait_for_state(lambda: len(executor._processes) == 1)
    finally:
        block_event.set()
        executor.shutdown(wait=True)


def test_grow_withdraws_unsent_shutdown_requests(context):
    block_event = context.Event()
    executor = make_executor(context, max_workers=2)
    try:
        blocked = executor.submit(block_until, block_event, 1)
        wait_for_state(
            lambda: len(
                executor._executor_manager_thread.running_work_items
            )
            == 1
        )

        executor.max_workers = 1
        manager = executor._executor_manager_thread
        wait_for_state(lambda: manager.n_pending_shutdown == 1)

        # The idle worker receives the sentinel before the target grows back.
        wait_for_state(lambda: manager.n_sentinels_sent == 1)
        wait_for_state(lambda: executor.n_retired_workers == 1)
        wait_for_state(lambda: len(executor._processes) == 1)

        # Growing back must not resurrect the exited worker as a "canceled"
        # retirement: it is only replenished as a brand new worker.
        executor.max_workers = 2
        assert executor.max_workers == 2
        assert executor.n_retired_workers == 1
        assert executor.n_pending_worker_retirements == 0
        wait_for_state(lambda: len(executor._processes) == 2)

        block_event.set()
        assert blocked.result(STEP_TIMEOUT) == 1
        assert executor.submit(echo, 7).result(STEP_TIMEOUT) == 7
    finally:
        block_event.set()
        executor.shutdown(wait=True)


def test_grow_cancels_request_not_yet_sent_to_a_process(context):
    block_a = context.Event()
    block_b = context.Event()
    executor = make_executor(context, max_workers=2)
    try:
        busy_a = executor.submit(block_until, block_a, "a")
        busy_b = executor.submit(block_until, block_b, "b")
        wait_for_state(
            lambda: len(
                executor._executor_manager_thread.running_work_items
            )
            == 2
        )

        # Both workers are busy: the shrink request cannot be turned into a
        # sentinel yet, so growing back must fully withdraw it.
        executor.max_workers = 1
        manager = executor._executor_manager_thread
        wait_for_state(lambda: manager.n_pending_shutdown == 1)
        assert manager.n_sentinels_sent == 0

        executor.max_workers = 2
        assert executor.max_workers == 2
        assert executor.n_pending_worker_retirements == 0
        assert executor.n_retired_workers == 0
        wait_for_state(lambda: len(executor._processes) == 2)

        block_a.set()
        block_b.set()
        assert busy_a.result(STEP_TIMEOUT) == "a"
        assert busy_b.result(STEP_TIMEOUT) == "b"
    finally:
        block_a.set()
        block_b.set()
        executor.shutdown(wait=True)


def test_repeated_adjustments_keep_target_and_retirement_queryable(context):
    block_event = context.Event()
    executor = make_executor(context, max_workers=3)
    try:
        blocked = executor.submit(block_until, block_event, 1)
        wait_for_state(
            lambda: len(
                executor._executor_manager_thread.running_work_items
            )
            == 1
        )

        manager = executor._executor_manager_thread

        # Repeatedly setting the same target is idempotent.
        executor.set_max_workers(1)
        executor.set_max_workers(1)
        assert executor.max_workers == 1
        wait_for_state(lambda: manager.n_pending_shutdown == 2)
        wait_for_state(lambda: executor.n_retired_workers == 2)
        assert len(executor._processes) == 1

        # Re-growing repeatedly never leaves a stale retirement behind.
        executor.max_workers = 3
        executor.max_workers = 3
        assert executor.max_workers == 3
        assert executor.n_pending_worker_retirements == 0
        wait_for_state(lambda: len(executor._processes) == 3)
        assert executor.n_retired_workers == 2

        block_event.set()
        assert blocked.result(STEP_TIMEOUT) == 1
    finally:
        block_event.set()
        executor.shutdown(wait=True)


def test_invalid_max_workers_rejected(context):
    executor = make_executor(context, max_workers=2)
    try:
        for bad in (0, -1):
            with pytest.raises(ValueError):
                executor.max_workers = bad
        for bad in (1.5, "2", True):
            with pytest.raises(TypeError):
                executor.max_workers = bad
        assert executor.max_workers == 2
    finally:
        executor.shutdown(wait=True)


def test_resize_before_first_submit_does_not_start_processes(context):
    executor = make_executor(context, max_workers=4)
    try:
        executor.max_workers = 2
        assert executor.max_workers == 2
        assert executor._executor_manager_thread is None
        assert executor.n_pending_worker_retirements == 0
        assert executor.n_retired_workers == 0
        assert executor.submit(echo, 9).result(STEP_TIMEOUT) == 9
        wait_for_state(lambda: len(executor._processes) == 2)
    finally:
        executor.shutdown(wait=True)
