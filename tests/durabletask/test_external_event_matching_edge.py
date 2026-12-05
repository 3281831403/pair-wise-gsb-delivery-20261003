# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

import durabletask.internal.helpers as helpers
import durabletask.internal.orchestrator_service_pb2 as pb
from durabletask import task, worker
from durabletask.serialization import JsonDataConverter

TEST_INSTANCE_ID = "event-match-edge-123"
TEST_LOGGER = logging.getLogger("tests")

OLD_PAYLOAD = json.dumps({"version": 1, "value": 1})
NEW_PAYLOAD = json.dumps({"version": 2, "value": 2})


@dataclass
class OldEvent:
    value: int


@dataclass
class NewEvent:
    value: int


class VersionedEventConverter(JsonDataConverter):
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


def test_probe_style_mock_converter_skips_bad_head_and_preserves_it():
    def decode(data: Any, kind: type | None) -> Any:
        if data == 1 and kind is str:
            raise TypeError("old format")
        return data

    ctx = worker._RuntimeOrchestrationContext(
        TEST_INSTANCE_ID, None, SimpleNamespace(deserialize=decode))
    ctx._received_events["event"] = [(0, 1), (1, 2)]

    first = ctx.wait_for_external_event("event", data_type=str)
    assert first.get_result() == 2
    assert list(ctx._received_events.get("event", [])) == [(0, 1)]

    state = ctx.get_external_event_state("event")
    assert [(entry.sequence, entry.payload) for entry in state.unconsumed_events] == [(0, 1)]
    assert "old format" in (state.unconsumed_events[0].reason or "")
    assert [(match.sequence, match.decision) for match in state.matches] == [
        (0, "deferred"),
        (1, "consumed"),
    ]

    with pytest.raises(TypeError, match="old format"):
        ctx.wait_for_external_event("event", data_type=str)
    assert list(ctx._received_events.get("event", [])) == [(0, 1)]


def test_strict_live_mismatch_fails_waiter_and_orchestrator_can_recover():
    decisions: list[task.ExternalEventState] = []

    def orchestrator(ctx: task.OrchestrationContext, _):
        try:
            yield ctx.wait_for_external_event(
                "event", data_type=NewEvent,
                mismatch_policy=task.EventMismatchPolicy.STRICT)
        except task.TaskFailedError:
            state_after_stop = ctx.get_external_event_state("event")
            decisions.append(state_after_stop)
            old_value = yield ctx.wait_for_external_event(
                "event", data_type=OldEvent,
                mismatch_policy=task.EventMismatchPolicy.DEFER)
            return old_value.value
        raise AssertionError("strict mismatch should have failed the wait")

    registry = worker._Registry()
    name = registry.add_orchestrator(orchestrator)
    start_time = datetime(2026, 1, 1)
    events = [
        helpers.new_orchestrator_started_event(start_time),
        helpers.new_execution_started_event(name, TEST_INSTANCE_ID),
        helpers.new_event_raised_event("event", OLD_PAYLOAD),
    ]
    executor = worker._OrchestrationExecutor(
        registry, TEST_LOGGER, VersionedEventConverter())
    result = executor.execute(TEST_INSTANCE_ID, [], events)

    completion = _complete_action(result.actions)
    assert completion.orchestrationStatus == pb.ORCHESTRATION_STATUS_COMPLETED
    assert json.loads(completion.result.value) == 1

    stopped_state = decisions[0]
    assert stopped_state.matches[-1].sequence == 0
    assert stopped_state.matches[-1].decision == "stopped"
    assert "new event" in (stopped_state.matches[-1].reason or "")
    assert [(entry.sequence, entry.payload) for entry in stopped_state.unconsumed_events] == [
        (0, OLD_PAYLOAD),
    ]


def test_policy_accepts_string_aliases_and_rejects_unknown():
    ctx = worker._RuntimeOrchestrationContext(
        TEST_INSTANCE_ID, worker._Registry(), JsonDataConverter())
    deferred = ctx.wait_for_external_event(
        "a", mismatch_policy="skip_unmatched")
    assert deferred.mismatch_policy is task.EventMismatchPolicy.DEFER
    deferred.cancel()

    strict = ctx.wait_for_external_event("b", mismatch_policy="stop_on_mismatch")
    assert strict.mismatch_policy is task.EventMismatchPolicy.STRICT
    strict.cancel()

    with pytest.raises(ValueError, match="Unknown external event mismatch policy"):
        ctx.wait_for_external_event("c", mismatch_policy="whatever")


def test_state_lookup_is_case_insensitive_and_can_cover_all_names():
    ctx = worker._RuntimeOrchestrationContext(
        TEST_INSTANCE_ID, worker._Registry(), JsonDataConverter())
    ctx._received_events["event"] = [(0, OLD_PAYLOAD)]
    ctx._received_events["other"] = [(1, NEW_PAYLOAD)]
    ctx._event_match_log.append(  # type: ignore[attr-defined]
        task.ExternalEventMatch(
            event_name="event", sequence=0, expected_type=None,
            decision="deferred", match_order=0, reason="boom"))

    by_lower = ctx.get_external_event_state("EVENT")
    assert [entry.sequence for entry in by_lower.unconsumed_events] == [0]
    assert [match.event_name for match in by_lower.matches] == ["event"]

    all_state = ctx.get_external_event_state()
    assert sorted(entry.event_name for entry in all_state.unconsumed_events) == [
        "event", "other"]


def test_untyped_wait_keeps_raw_json_fifo_order():
    ctx = worker._RuntimeOrchestrationContext(
        TEST_INSTANCE_ID, worker._Registry(), JsonDataConverter())
    ctx._received_events["event"] = [
        (0, json.dumps({"n": 1})),
        (1, json.dumps({"n": 2})),
    ]
    first = ctx.wait_for_external_event("event")
    second = ctx.wait_for_external_event("event")
    assert first.get_result() == {"n": 1}
    assert second.get_result() == {"n": 2}
    assert ctx.get_external_event_state("event").unconsumed_events == ()


def test_cancelling_pending_wait_removes_it_from_registry():
    ctx = worker._RuntimeOrchestrationContext(
        TEST_INSTANCE_ID, worker._Registry(), JsonDataConverter())
    wait = ctx.wait_for_external_event("event", data_type=NewEvent,
                                       mismatch_policy=task.EventMismatchPolicy.DEFER)
    assert "event" in ctx._pending_events
    assert wait.cancel() is True
    assert "event" not in ctx._pending_events
    assert wait.is_cancelled is True
