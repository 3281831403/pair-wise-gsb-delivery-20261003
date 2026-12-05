# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest

import durabletask.internal.helpers as helpers
import durabletask.internal.orchestrator_service_pb2 as pb
from durabletask import task, worker
from durabletask.serialization import JsonDataConverter

TEST_INSTANCE_ID = "event-match-123"
TEST_LOGGER = logging.getLogger("tests")

OLD_PAYLOAD = json.dumps({"version": 1, "value": 1})
NEW_PAYLOAD = json.dumps({"version": 2, "value": 2})


@dataclass
class OldEvent:
    value: int


@dataclass
class NewEvent:
    value: int


@dataclass
class OldShape:
    old_value: int


@dataclass
class NewShape:
    new_value: int


class VersionedEventConverter(JsonDataConverter):
    """Decode the two payload versions only when the waiter asks for that version."""

    def deserialize(self, data: str | None, target_type: type | None = None) -> Any:
        if target_type is OldEvent:
            value = super().deserialize(data)
            if not isinstance(value, dict) or value.get("version") != 1:
                raise TypeError("payload is not an old event")
            return OldEvent(value["value"])
        if target_type is NewEvent:
            value = super().deserialize(data)
            if not isinstance(value, dict) or value.get("version") != 2:
                raise TypeError("payload is not a new event")
            return NewEvent(value["value"])
        return super().deserialize(data, target_type)


def _complete_action(actions: list[pb.OrchestratorAction]) -> pb.CompleteOrchestrationAction:
    assert len(actions) == 1
    assert actions[0].HasField("completeOrchestration")
    return actions[0].completeOrchestration


def test_defer_keeps_mismatched_event_for_later_versioned_reader():
    contexts: list[worker._RuntimeOrchestrationContext] = []
    intermediate_states: list[task.ExternalEventState] = []

    def orchestrator(ctx: task.OrchestrationContext, _):
        contexts.append(ctx)  # pyright: ignore[reportPrivateUsage]
        new_value = yield ctx.wait_for_external_event(
            "Event", data_type=NewEvent,
            mismatch_policy=task.EventMismatchPolicy.DEFER)
        intermediate_states.append(ctx.get_external_event_state("event"))
        old_value = yield ctx.wait_for_external_event(
            "event", data_type=OldEvent,
            mismatch_policy=task.EventMismatchPolicy.DEFER)
        return [new_value.value, old_value.value]

    registry = worker._Registry()
    name = registry.add_orchestrator(orchestrator)
    start_time = datetime(2026, 1, 1)
    events = [
        helpers.new_orchestrator_started_event(start_time),
        helpers.new_execution_started_event(name, TEST_INSTANCE_ID),
        helpers.new_event_raised_event("event", OLD_PAYLOAD),
        helpers.new_event_raised_event("EVENT", NEW_PAYLOAD),
    ]

    executor = worker._OrchestrationExecutor(
        registry, TEST_LOGGER, VersionedEventConverter())
    result = executor.execute(TEST_INSTANCE_ID, [], events)

    completion = _complete_action(result.actions)
    assert completion.orchestrationStatus == pb.ORCHESTRATION_STATUS_COMPLETED
    assert json.loads(completion.result.value) == [2, 1]

    intermediate = intermediate_states[0]
    assert [(entry.sequence, entry.payload) for entry in intermediate.unconsumed_events] == [
        (0, OLD_PAYLOAD),
    ]
    assert "new event" in (intermediate.unconsumed_events[0].reason or "")
    assert [match.sequence for match in intermediate.matches if match.consumed] == [1]

    state = contexts[0].get_external_event_state("event")
    assert state.unconsumed_events == ()
    assert [(match.sequence, match.decision) for match in state.matches] == [
        (0, "deferred"),
        (1, "consumed"),
        (0, "consumed"),
    ]
    assert [match.sequence for match in state.matches if match.consumed] == [1, 0]
    assert state.mismatches[0].sequence == 0
    assert "TypeError" in state.mismatches[0].reason
    assert "new event" in state.mismatches[0].reason


def test_strict_policy_stops_at_mismatched_head_and_reports_it():
    ctx = worker._RuntimeOrchestrationContext(
        TEST_INSTANCE_ID, worker._Registry(), VersionedEventConverter())
    ctx._received_events["event"] = [(0, OLD_PAYLOAD), (1, NEW_PAYLOAD)]

    with pytest.raises(TypeError, match="new event"):
        ctx.wait_for_external_event(
            "event", data_type=NewEvent,
            mismatch_policy=task.EventMismatchPolicy.STRICT)

    state = ctx.get_external_event_state("event")
    assert [(entry.sequence, entry.payload) for entry in state.unconsumed_events] == [
        (0, OLD_PAYLOAD),
        (1, NEW_PAYLOAD),
    ]
    assert state.matches[-1].sequence == 0
    assert state.matches[-1].decision == "stopped"
    assert "new event" in (state.matches[-1].reason or "")
    assert state.mismatches[-1].reason == state.matches[-1].reason


def test_replay_repeats_deferred_and_consumed_event_decisions():
    state_snapshots: list[task.ExternalEventState] = []

    def orchestrator(ctx: task.OrchestrationContext, _):
        new_value = yield ctx.wait_for_external_event(
            "event", data_type=NewEvent,
            mismatch_policy=task.EventMismatchPolicy.DEFER)
        old_value = yield ctx.wait_for_external_event(
            "event", data_type=OldEvent,
            mismatch_policy=task.EventMismatchPolicy.DEFER)
        state_snapshots.append(ctx.get_external_event_state("event"))
        return [new_value.value, old_value.value]

    registry = worker._Registry()
    name = registry.add_orchestrator(orchestrator)
    start_time = datetime(2026, 1, 1)
    started = helpers.new_orchestrator_started_event(start_time)
    execution_started = helpers.new_execution_started_event(name, TEST_INSTANCE_ID)
    old_event = helpers.new_event_raised_event("event", OLD_PAYLOAD)
    new_event = helpers.new_event_raised_event("event", NEW_PAYLOAD)

    executor = worker._OrchestrationExecutor(
        registry, TEST_LOGGER, VersionedEventConverter())

    waiting = executor.execute(
        TEST_INSTANCE_ID, [], [started, execution_started, old_event])
    assert waiting.actions == []

    replayed = executor.execute(
        TEST_INSTANCE_ID,
        [started, execution_started, old_event],
        [new_event],
    )
    completion = _complete_action(replayed.actions)
    assert completion.orchestrationStatus == pb.ORCHESTRATION_STATUS_COMPLETED
    assert json.loads(completion.result.value) == [2, 1]
    assert [(match.sequence, match.decision) for match in state_snapshots[-1].matches] == [
        (0, "deferred"),
        (1, "consumed"),
        (0, "consumed"),
    ]


def test_continue_as_new_carries_skipped_payload_unchanged():
    original_state: list[task.ExternalEventState] = []

    def orchestrator(ctx: task.OrchestrationContext, input_: str | None):
        if input_ == "second":
            old_value = yield ctx.wait_for_external_event(
                "event", data_type=OldEvent,
                mismatch_policy=task.EventMismatchPolicy.DEFER)
            original_state.append(ctx.get_external_event_state("event"))
            return old_value.value

        new_value = yield ctx.wait_for_external_event(
            "event", data_type=NewEvent,
            mismatch_policy=task.EventMismatchPolicy.DEFER)
        assert new_value.value == 2
        original_state.append(ctx.get_external_event_state("event"))
        ctx.continue_as_new("second", save_events=True)

    registry = worker._Registry()
    name = registry.add_orchestrator(orchestrator)
    start_time = datetime(2026, 1, 1)
    execution_started = helpers.new_execution_started_event(name, TEST_INSTANCE_ID)
    events = [
        helpers.new_orchestrator_started_event(start_time),
        execution_started,
        helpers.new_event_raised_event("event", OLD_PAYLOAD),
        helpers.new_event_raised_event("event", NEW_PAYLOAD),
    ]

    executor = worker._OrchestrationExecutor(
        registry, TEST_LOGGER, VersionedEventConverter())
    result = executor.execute(TEST_INSTANCE_ID, [], events)
    completion = _complete_action(result.actions)
    assert completion.orchestrationStatus == pb.ORCHESTRATION_STATUS_CONTINUED_AS_NEW
    assert [
        (event.eventRaised.name, event.eventRaised.input.value)
        for event in completion.carryoverEvents
    ] == [("event", OLD_PAYLOAD)]

    first_state = original_state[0]
    assert [(entry.sequence, entry.payload) for entry in first_state.unconsumed_events] == [
        (0, OLD_PAYLOAD),
    ]
    assert [match.sequence for match in first_state.matches if match.consumed] == [1]

    next_execution = [
        helpers.new_orchestrator_started_event(start_time),
        helpers.new_execution_started_event(
            name, TEST_INSTANCE_ID, encoded_input=completion.result.value),
        *completion.carryoverEvents,
    ]
    next_result = executor.execute(TEST_INSTANCE_ID, [], next_execution)
    next_completion = _complete_action(next_result.actions)
    assert next_completion.orchestrationStatus == pb.ORCHESTRATION_STATUS_COMPLETED
    assert json.loads(next_completion.result.value) == 1
    assert original_state[-1].unconsumed_events == ()


def test_default_typed_waits_remain_fifo():
    received: list[int] = []

    def orchestrator(ctx: task.OrchestrationContext, _):
        received.append((yield ctx.wait_for_external_event(
            "event", data_type=NewEvent)).value)
        received.append((yield ctx.wait_for_external_event(
            "event", data_type=NewEvent)).value)
        return received

    registry = worker._Registry()
    name = registry.add_orchestrator(orchestrator)
    start_time = datetime(2026, 1, 1)
    first_payload = json.dumps({"version": 2, "value": 3})
    second_payload = json.dumps({"version": 2, "value": 4})
    events = [
        helpers.new_orchestrator_started_event(start_time),
        helpers.new_execution_started_event(name, TEST_INSTANCE_ID),
        helpers.new_event_raised_event("event", first_payload),
        helpers.new_event_raised_event("event", second_payload),
    ]

    executor = worker._OrchestrationExecutor(
        registry, TEST_LOGGER, VersionedEventConverter())
    result = executor.execute(TEST_INSTANCE_ID, [], events)

    completion = _complete_action(result.actions)
    assert completion.orchestrationStatus == pb.ORCHESTRATION_STATUS_COMPLETED
    assert json.loads(completion.result.value) == [3, 4]
    assert received == [3, 4]


def test_default_converter_defers_when_typed_reconstruction_falls_back():
    contexts: list[Any] = []
    old_payload = json.dumps({"old_value": 7})
    new_payload = json.dumps({"new_value": 8})

    def orchestrator(ctx: task.OrchestrationContext, _):
        contexts.append(ctx)
        new_value = yield ctx.wait_for_external_event(
            "event", data_type=NewShape)
        old_value = yield ctx.wait_for_external_event(
            "event", data_type=OldShape)
        return [new_value.new_value, old_value.old_value]

    registry = worker._Registry()
    name = registry.add_orchestrator(orchestrator)
    start_time = datetime(2026, 1, 1)
    events = [
        helpers.new_orchestrator_started_event(start_time),
        helpers.new_execution_started_event(name, TEST_INSTANCE_ID),
        helpers.new_event_raised_event("event", old_payload),
        helpers.new_event_raised_event("event", new_payload),
    ]

    executor = worker._OrchestrationExecutor(
        registry, TEST_LOGGER, JsonDataConverter())
    result = executor.execute(TEST_INSTANCE_ID, [], events)

    completion = _complete_action(result.actions)
    assert completion.orchestrationStatus == pb.ORCHESTRATION_STATUS_COMPLETED
    assert json.loads(completion.result.value) == [8, 7]
    state = contexts[0].get_external_event_state("event")
    assert state.unconsumed_events == ()
    assert [(match.sequence, match.decision) for match in state.matches] == [
        (0, "deferred"),
        (1, "consumed"),
        (0, "consumed"),
    ]
    assert "not <class" in state.mismatches[0].reason
