# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

# pyright: reportPrivateUsage=false

from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import permutations
from typing import Any

import pytest

from durabletask import task
from durabletask.internal import helpers
from durabletask.internal import orchestrator_service_pb2 as pb


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_shared_pending_tasks(order: tuple[int, ...]) -> None:
    children = [task.CompletableTask[str]() for _ in range(3)]
    left = task.when_all([children[0], children[1]])
    right = task.when_all([children[0], children[2]])
    root = task.when_all([left, right])

    for index in order:
        children[index].complete("ABC"[index])

    assert root.is_complete
    assert root.get_result() == [["A", "B"], ["A", "C"]]
    assert left.pending_tasks == right.pending_tasks == 0


@pytest.mark.parametrize("precompleted", [False, True])
def test_duplicate_tasks_preserve_positions(precompleted: bool) -> None:
    first = task.CompletableTask[str]()
    second = task.CompletableTask[str]()
    if precompleted:
        first.complete("A")
    group = task.when_all([first, second, first])
    assert group.pending_tasks == (1 if precompleted else 3)

    second.complete("B")
    if not precompleted:
        first.complete("A")

    assert group.is_complete
    assert group.pending_tasks == 0
    assert group.get_completed_tasks() == 3
    assert group.get_result() == ["A", "B", "A"]


@pytest.mark.parametrize("precompleted", [False, True])
def test_only_duplicate_tasks(precompleted: bool) -> None:
    child = task.CompletableTask[str]()
    if precompleted:
        child.complete("V")
    group = task.when_all([child, child])
    if not precompleted:
        child.complete("V")
    assert group.is_complete
    assert group.get_result() == ["V", "V"]


def test_shared_duplicate_failure_waits_for_all_children() -> None:
    failed = task.CompletableTask[str]()
    later_failure = task.CompletableTask[str]()
    sibling = task.CompletableTask[str]()
    left = task.when_all([failed, later_failure, failed])
    right = task.when_all([failed, sibling])
    root = task.when_all([left, right])

    failed.fail("first failure", ValueError("first failure"))
    assert left.pending_tasks == right.pending_tasks == 1
    assert not left.is_failed
    assert not right.is_failed
    assert not root.is_complete

    later_failure.fail("later failure", ValueError("later failure"))
    assert left.is_failed
    assert not root.is_complete
    sibling.complete("ok")
    assert root.is_complete
    assert root.get_exception() is failed.get_exception()


def test_shared_nested_composite_and_duplicate_notifications() -> None:
    first = task.CompletableTask[str]()
    second = task.CompletableTask[str]()
    shared = task.when_all([first, second])
    left = task.when_all([shared, shared])
    right = task.when_all([shared])
    root = task.when_all([left, right])

    first.complete("A")
    second.complete("B")
    left.on_child_completed(shared)

    assert root.get_result() == [[["A", "B"], ["A", "B"]], [["A", "B"]]]
    assert left.get_completed_tasks() == 2


@pytest.mark.parametrize("race_first", [False, True])
def test_overlapping_all_and_any(race_first: bool) -> None:
    shared = task.CompletableTask[str]()
    sibling = task.CompletableTask[str]()
    loser = task.CompletableTask[str]()
    if race_first:
        race = task.when_any([shared, loser, shared])
        group = task.when_all([shared, sibling])
    else:
        group = task.when_all([shared, sibling])
        race = task.when_any([shared, loser, shared])
    loser_group = task.when_all([loser])
    root_children: list[task.Task[Any]] = [race, group]
    root = task.when_all(root_children)

    shared.complete("A")
    assert race.get_result() is shared
    assert id(race) not in loser._parents
    assert loser._parents[id(loser_group)] is loser_group
    assert not root.is_complete
    sibling.complete("B")
    loser.complete("C")
    assert root.get_result() == [shared, ["A", "B"]]
    assert loser_group.get_result() == ["C"]


@pytest.mark.parametrize("winner_index", [0, 1])
def test_precompleted_race_does_not_subscribe_to_losers(winner_index: int) -> None:
    children = [task.CompletableTask[str]() for _ in range(3)]
    children[winner_index].complete("winner")
    race = task.when_any(children)
    assert race.get_result() is children[winner_index]
    assert all(id(race) not in child._parents for child in children)
    assert not race._pending_children


def test_shared_race_returns_winning_direct_child() -> None:
    timer = task.TimerTask()
    work = task.CompletableTask[str]()
    first_children: list[task.Task[Any]] = [timer, work]
    first_race = task.when_any(first_children)
    second_children: list[task.Task[Any]] = [first_race, timer]
    second_race = task.when_any(second_children)

    timer.complete(None)

    assert first_race.get_result() is timer
    assert second_race.get_result() is first_race
    work.complete("done")
    assert first_race.get_result() is timer


@pytest.mark.parametrize("failed", [False, True])
def test_shared_retryable_terminal_completion(failed: bool) -> None:
    policy = task.RetryPolicy(
        first_retry_interval=timedelta(seconds=1), max_number_of_attempts=2)
    child = task.RetryableTask[str](
        policy, pb.OrchestratorAction(), datetime.now(), is_sub_orch=False)
    left = task.when_all([child, child])
    right = task.when_all([child])
    root = task.when_all([left, right])

    child.increment_attempt_count()
    assert child.compute_next_delay() is None
    assert not root.is_complete
    if failed:
        child.fail("exhausted", ValueError("exhausted"))
        assert root.is_complete
        assert root.get_exception() is child.get_exception()
    else:
        child.complete("retried")
        assert root.get_result() == [["retried", "retried"], ["retried"]]


@pytest.mark.parametrize("group_count", [1, 2, 20])
def test_cancel_completes_all_observers(group_count: int) -> None:
    child = task.CancellableTask[str]()
    groups = [task.when_all([child, child]) for _ in range(group_count)]
    parents = [task.when_any([group]) for group in groups]
    race = task.when_any([child])
    healthy = task.when_all([race])

    child.cancel()

    assert child.is_cancelled
    assert not child.cancel()
    assert race.get_result() is child
    assert healthy.get_result() == [child]
    assert all(group.is_complete and group.is_cancelled and not group.is_failed
               for group in groups)
    assert all(parent.is_complete and parent.get_result() is group
               for group, parent in zip(groups, parents))
    assert all(
        [settlement.status for settlement in group.get_settlements()] == [
            task.TaskStatus.CANCELLED, task.TaskStatus.CANCELLED]
        and all(settlement.task is child for settlement in group.get_settlements())
        for group in groups
    )
    assert not child._parents


def test_cancelled_and_successful_children_settle_in_input_order() -> None:
    cancelled = task.CancellableTask[str]()
    success = task.CompletableTask[str]()
    group = task.when_all([cancelled, success])
    race = task.when_any([group])

    cancelled.cancel()
    assert not group.is_complete
    assert not race.is_complete

    success.complete("good")

    assert group.is_complete
    assert group.is_cancelled
    assert not group.is_failed
    assert race.is_complete
    assert race.get_result() is group
    settlements = group.get_settlements()
    assert [settlement.status for settlement in settlements] == [
        task.TaskStatus.CANCELLED, task.TaskStatus.SUCCEEDED]
    assert settlements[0].task is cancelled
    assert isinstance(settlements[0].exception, task.TaskCancelledError)
    assert settlements[1].task is success
    assert settlements[1].result == "good"
    with pytest.raises(task.TaskCancelledError):
        group.get_result()
    with pytest.raises(ValueError, match="has not failed"):
        group.get_exception()


def test_duplicate_cancelled_position_settles_once_per_underlying_task() -> None:
    cancelled = task.CancellableTask[str]()
    success = task.CompletableTask[str]()
    group = task.when_all([cancelled, success, cancelled])
    race = task.when_any([group])

    assert id(group) in cancelled._parents
    cancelled.cancel()
    assert group.pending_tasks == 1
    assert not group.is_complete

    success.complete("good")

    assert group.is_complete
    assert group.is_cancelled
    assert group.pending_tasks == 0
    assert group.get_completed_tasks() == 3
    assert race.is_complete
    assert race.get_result() is group
    assert group.get_tasks() == [cancelled, success, cancelled]
    settlements = group.get_settlements()
    assert [settlement.status for settlement in settlements] == [
        task.TaskStatus.CANCELLED,
        task.TaskStatus.SUCCEEDED,
        task.TaskStatus.CANCELLED,
    ]
    assert settlements[0].task is settlements[2].task is cancelled
    assert settlements[1].result == "good"
    assert not cancelled._parents


def test_shared_cancelled_child_notifies_each_group_and_parent() -> None:
    cancelled = task.CancellableTask[str]()
    left_child = task.CompletableTask[str]()
    right_child = task.CompletableTask[str]()
    left = task.when_all([cancelled, left_child])
    right = task.when_all([cancelled, right_child])
    left_parent = task.when_any([left])
    right_parent = task.when_any([right])

    cancelled.cancel()
    assert not left.is_complete
    assert not right.is_complete
    assert not left_parent.is_complete
    assert not right_parent.is_complete

    left_child.complete("left")
    assert left.is_complete and left.is_cancelled
    assert left_parent.is_complete
    assert left_parent.get_result() is left
    assert not right.is_complete

    right_child.complete("right")
    assert right.is_complete and right.is_cancelled
    assert right_parent.is_complete
    assert right_parent.get_result() is right
    assert not cancelled._parents


def test_true_failure_preserves_first_error_and_notifies_parent() -> None:
    cancelled = task.CancellableTask[str]()
    failed = task.CompletableTask[str]()
    success = task.CompletableTask[str]()
    failure = ValueError("real failure")
    group = task.when_all([cancelled, failed, success])
    race = task.when_any([group])

    cancelled.cancel()
    failed.fail("real failure", failure)
    assert not group.is_complete

    success.complete("good")

    assert group.is_complete
    assert group.is_failed
    assert race.is_complete
    assert race.get_result() is group
    assert group.get_exception() is failed.get_exception()
    settlements = group.get_settlements()
    assert settlements[0].status is task.TaskStatus.CANCELLED
    assert settlements[1].status is task.TaskStatus.FAILED
    assert settlements[1].exception is failed.get_exception()
    assert settlements[1].exception is not None
    assert "real failure" in str(settlements[1].exception)
    assert settlements[2].status is task.TaskStatus.SUCCEEDED
    assert settlements[2].result == "good"
    with pytest.raises(task.TaskFailedError) as raised:
        group.get_result()
    assert raised.value is group.get_exception()


def test_callback_exception_group_preserves_errors_and_tracebacks() -> None:
    class ThrowingGroup(task.WhenAllTask[str]):
        def __init__(self, child: task.Task[str], error: Exception) -> None:
            self.error = error
            super().__init__([child])

        def on_child_completed(self, child: task.Task[Any]) -> None:
            super().on_child_completed(child)
            raise self.error

    child = task.CompletableTask[str]()
    first_error = ValueError("first callback")
    second_error = RuntimeError("second callback")
    first = ThrowingGroup(child, first_error)
    second = ThrowingGroup(child, second_error)
    healthy = task.when_all([child])

    with pytest.raises(ExceptionGroup) as raised:
        child.complete("ok")

    assert raised.value.exceptions == (first_error, second_error)
    assert raised.value.__cause__ is first_error
    assert all(error.__traceback__ is not None for error in raised.value.exceptions)
    value_errors, other_errors = raised.value.split(ValueError)
    assert value_errors is not None
    assert value_errors.exceptions == (first_error,)
    assert other_errors is not None
    assert other_errors.exceptions == (second_error,)
    details = helpers.new_failure_details(raised.value)
    assert "ValueError: first callback" in details.stackTrace.value
    assert "RuntimeError: second callback" in details.stackTrace.value
    assert details.HasField("innerFailure")
    assert details.innerFailure.errorType == "builtins.ValueError"
    assert details.innerFailure.errorMessage == "first callback"
    assert details.innerFailure.stackTrace.value == helpers.new_failure_details(first_error).stackTrace.value
    assert first.get_result() == second.get_result() == healthy.get_result() == ["ok"]
    assert not child._parents


def test_throwing_cancel_handler_leaves_task_pending() -> None:
    child = task.CancellableTask[str]()
    left = task.when_all([child])
    right = task.when_any([child])
    error = RuntimeError("cancel handler failed")

    def cancel_handler() -> None:
        raise error

    child.set_cancel_handler(cancel_handler)
    with pytest.raises(RuntimeError) as raised:
        child.cancel()
    assert raised.value is error
    assert not child.is_complete
    assert not left.is_complete
    assert not right.is_complete
    child.complete("ok")
    assert left.get_result() == ["ok"]
    assert right.get_result() is child


def test_duplicate_callback_is_ignored_while_pending() -> None:
    first = task.CompletableTask[str]()
    second = task.CompletableTask[str]()
    group = task.when_all([first, second, first])
    first.complete("A")
    group.on_child_completed(first)
    assert group.pending_tasks == 1
    second.complete("B")
    assert group.get_result() == ["A", "B", "A"]


def test_empty_composite_behavior_is_unchanged() -> None:
    groups: list[task.CompositeTask[Any]] = [task.when_all([]), task.when_any([])]
    assert all(not group.is_complete for group in groups)


def test_distinct_equal_unhashable_tasks_and_parents() -> None:
    @dataclass(init=False)
    class EqualTask(task.CompletableTask[str]):
        pass

    @dataclass(init=False)
    class EqualGroup(task.WhenAllTask[str]):
        pass

    first = EqualTask()
    second = EqualTask()
    assert first == second
    left = EqualGroup([first, second, first])
    right = EqualGroup([first])
    assert left == right
    root = task.when_all([left, right])

    first.complete("A")
    assert left.pending_tasks == 1
    assert not root.is_complete
    second.complete("B")
    assert root.get_result() == [["A", "B", "A"], ["A"]]
