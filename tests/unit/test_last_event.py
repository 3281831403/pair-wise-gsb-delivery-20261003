"""Tests for segmented last-event confirmation and Lean evidence."""

from __future__ import annotations

import json
import random

import pytest

from last_event import (
    BatchClosedError,
    EventPresence,
    LastEventTracker,
    LastEventService,
    NoConfirmedEventError,
    PayloadTypeError,
    Segment,
    check_formal_module,
    find_lean_executable,
    resolve_main_and_tail,
    resolve_segments,
    verify_replay_claim,
)


LEAN_EXECUTABLE = find_lean_executable()
requires_lean = pytest.mark.skipif(
    LEAN_EXECUTABLE is None,
    reason="Lean 4 executable is not available in this environment",
)


def naive_last(events):
    return events[-1] if events else None


def split_into_segments(events, rng, *, allow_empty=True):
    """Return one deterministic arbitrary segmentation, including empty parts."""
    cuts = sorted(rng.sample(range(1, len(events)), rng.randrange(0, max(1, len(events)))))
    segments = []
    previous = 0
    for cut in cuts:
        segments.append(events[previous:cut])
        previous = cut
    segments.append(events[previous:])
    if allow_empty:
        for _ in range(rng.randrange(0, 5)):
            position = rng.randrange(0, len(segments) + 1)
            segments.insert(position, [])
    return segments


def expected_provenance(segments):
    for segment_index in range(len(segments) - 1, -1, -1):
        segment = segments[segment_index]
        if segment:
            return segment_index, len(segment) - 1, len(segment) - 1 + sum(
                len(item) for item in segments[:segment_index]
            )
    return None, None, None


def test_empty_tail_keeps_main_last_record():
    result = resolve_main_and_tail([1, 2, 3], [])

    assert result.status is EventPresence.PRESENT
    assert result.has_event is True
    assert result.value == 3
    assert result.segment_index == 0
    assert result.segment_id == "main"
    assert result.event_index == 2
    assert result.public_view() == {
        "received": True,
        "last": 3,
        "source_segment": {"index": 0, "segment_id": "main"},
    }


def test_zero_in_tail_is_a_real_last_event():
    result = resolve_main_and_tail([1, 2], [0])

    assert result.has_event
    assert result.value == 0
    assert result.require_value() == 0
    assert result.last == 0
    assert result.source is not None
    assert result.source.index == 1
    assert result.source.segment_id == "tail"
    assert result.segment_index == 1
    assert result.segment_id == "tail"
    assert result.public_view()["received"] is True
    assert result.public_view()["last"] == 0

    encoded = json.dumps(result.public_view())
    assert '"last": 0' in encoded
    assert '"last": null' not in encoded
    assert json.loads(encoded)["last"] == 0


def test_zero_fragment_survives_multiple_empty_segments():
    segments = [[1, 2], [0], [], []]
    result = resolve_segments(segments)

    assert result.value == 0
    assert result.segment_index == 1
    assert result.event_index == 0
    assert result.global_event_index == 2
    assert result.segment_count == 4
    assert result.event_count == 3
    assert result.public_view()["source_segment"] == {
        "index": 1,
        "segment_id": None,
    }


def test_all_empty_round_is_explicitly_empty_even_for_zero_like_values():
    result = resolve_segments([[], [], []])

    assert result.is_empty
    assert result.status is EventPresence.EMPTY
    assert result.value is None
    assert result.segment_index is None
    assert result.public_view() == {
        "received": False,
        "last": None,
        "source_segment": None,
    }
    with pytest.raises(NoConfirmedEventError):
        result.require_value()


def test_main_empty_and_tail_zero_still_reports_zero():
    result = resolve_main_and_tail([], [0])

    assert result.has_event
    assert result.value == 0
    assert result.segment_index == 1
    assert result.segment_id == "tail"


@pytest.mark.parametrize(
    "segments",
    [
        [[0]],
        [[], [0]],
        [[0], []],
        [[0], [0]],
        [[0], [], [0], []],
        [[False], []],
        [[], [False], []],
        [[""], []],
        [[None], []],
    ],
)
def test_falsy_and_zero_payloads_are_preserved(segments):
    result = resolve_segments(segments)
    flat = [event for segment in segments for event in segment]

    assert result.has_event
    assert result.value == naive_last(flat)
    assert result.value is not None or flat[-1] is None


def test_arbitrary_segmentation_matches_flattened_batch():
    rng = random.Random(13020261210)
    payloads = [0, 1, 2, 7, -3, "alpha", "beta", True, False]

    for case_number in range(300):
        event_count = rng.randrange(0, 25)
        events = [rng.choice(payloads) for _ in range(event_count)]
        segments = split_into_segments(events, rng)
        segmented = resolve_segments(segments)
        flattened = resolve_segments([events])
        expected_value = naive_last(events)

        assert segmented.status == flattened.status
        assert segmented.has_event == bool(events)
        assert segmented.value == expected_value
        if events:
            expected_segment, expected_local, expected_global = expected_provenance(
                segments
            )
            assert segmented.segment_index == expected_segment
            assert segmented.event_index == expected_local
            assert segmented.global_event_index == expected_global
        else:
            assert segmented.segment_index is None


def test_segment_objects_and_iterables_share_semantics():
    via_objects = resolve_segments(
        [Segment([1], segment_id="first"), Segment([0], segment_id="second"), Segment([])]
    )
    via_iterables = resolve_segments([[1], [0], []])

    assert via_objects.value == via_iterables.value == 0
    assert via_objects.segment_index == 1
    assert via_objects.segment_id == "second"
    assert via_iterables.segment_id is None


def test_tracker_incremental_empty_tail_does_not_erase_zero():
    tracker = LastEventTracker(payload_type=int, batch_id="round-1")

    assert tracker.snapshot().is_empty
    tracker.add_main([1, 2])
    assert tracker.snapshot().value == 2

    tracker.add_tail([])
    assert tracker.snapshot().value == 2
    assert tracker.snapshot().segment_index == 0

    tracker.add_tail([0])
    assert tracker.snapshot().value == 0
    assert tracker.snapshot().segment_index == 2

    tracker.add_segment([], segment_id="padding-1")
    tracker.add_segment([], segment_id="padding-2")
    assert tracker.snapshot().value == 0
    assert tracker.snapshot().segment_index == 2


def test_confirmation_is_immutable_and_repeated_read_returns_same_evidence():
    tracker = LastEventTracker(payload_type=int)
    tracker.add_segments([[1], [0], [], []])

    first = tracker.confirm()
    second = tracker.confirm()
    read = tracker.read_confirmed()

    assert first is second is read
    assert first.confirmation_id == second.confirmation_id
    assert len(first.digest) == 64
    assert first.result.value == 0
    assert first.result.segment_index == 1

    tracker.add_segment([4])
    assert tracker.confirm().confirmation_id != first.confirmation_id
    assert first.result.value == 0


def test_finish_seals_round_and_reset_reuses_type():
    tracker = LastEventTracker(payload_type=int)
    tracker.add_segment([0])
    confirmation = tracker.finish()

    assert confirmation.has_event
    assert tracker.sealed is True
    with pytest.raises(BatchClosedError):
        tracker.add_segment([1])

    tracker.reset()
    assert tracker.sealed is False
    assert tracker.snapshot().is_empty
    tracker.add_segment([3])
    assert tracker.snapshot().value == 3


def test_payload_type_is_fixed_for_one_round_but_not_across_calls():
    integer_round = LastEventTracker(payload_type=int)
    integer_round.add_segment([1, 2])
    integer_round.add_segment([0])
    assert integer_round.result.value == 0

    with pytest.raises(PayloadTypeError):
        integer_round.add_segment(["not-an-int"])
    assert integer_round.result.value == 0

    string_round = LastEventTracker(payload_type=str)
    string_round.add_segment(["zero"])
    assert string_round.result.value == "zero"

    assert resolve_segments([[1], [0]], payload_type=int).value == 0
    with pytest.raises(PayloadTypeError):
        resolve_segments([["1"], [0]], payload_type=int)


def test_service_sessions_and_batch_replays_have_separate_state():
    service = LastEventService()
    session_a = service.open_session("session-a")
    session_b = service.open_session("session-b")

    session_a.record_main("shared-batch", [1, 2])
    session_a.record_tail("shared-batch", [0])

    session_b.begin_batch("shared-batch", payload_type=str)
    session_b.record_main("shared-batch", ["a"])
    session_b.record_tail("shared-batch", [])

    replay_a = session_a.run_replay([[9], [], []], replay_id="replay-a")
    session_a.run_replay([[], [7]], replay_id="replay-a")
    replay_b = session_b.run_replay([["x"], []], replay_id="replay-b")

    assert session_a.read_batch("shared-batch").value == 0
    assert session_a.read_batch("shared-batch").segment_id == "tail"
    assert session_b.read_batch("shared-batch").value == "a"
    assert session_b.read_batch("shared-batch").payload_type_name == "str"

    assert session_a.read_replay("replay-a").value == 7
    assert session_a.read_replay("replay-a").segment_index == 4
    assert replay_a.result is session_a.read_replay("replay-a")
    assert session_b.read_replay("replay-b").value == "x"

    confirmed_a = session_a.read_confirmed_batch("shared-batch")
    assert session_a.read_confirmed_batch("shared-batch") is confirmed_a

    session_a.record_main("still-processing-batch", [10])
    assert session_a.read_batch("still-processing-batch").value == 10
    assert session_a.read_confirmed_batch("shared-batch").value == 0

    assert set(service.session_ids) == {"session-a", "session-b"}
    assert set(session_a.ledger.batch_ids) == {"shared-batch", "still-processing-batch"}
    assert set(session_a.ledger.replay_ids) == {"replay-a"}
    assert set(session_b.ledger.replay_ids) == {"replay-b"}


def test_evidence_contains_only_confirmed_result_not_event_payload_list():
    tracker = LastEventTracker(payload_type=int, batch_id="large")
    for event_number in range(20_000):
        tracker.add_segment([event_number])
    tracker.add_segment([0], segment_id="final-zero")
    confirmation = tracker.confirm()
    serialized = json.dumps(confirmation.to_dict())

    assert confirmation.result.value == 0
    assert confirmation.result.event_count == 20_001
    assert "events" not in serialized
    assert confirmation.digest == confirmation.digest
    assert len(confirmation.digest) == 64


def test_leanclient_namespace_reexports_core_api():
    import leanclient.last_event as leanclient_last_event

    assert leanclient_last_event.resolve_segments is resolve_segments
    assert leanclient_last_event.LastEventService is LastEventService


@requires_lean
def test_formal_lean_module_checks():
    result = check_formal_module(lean_executable=LEAN_EXECUTABLE)
    assert result.ok, result.stderr or result.stdout


@requires_lean
def test_concrete_zero_claim_is_checked_by_lean():
    segments = [[1, 2], [0], [], []]
    result = resolve_segments(segments)
    check = verify_replay_claim(
        segments,
        result,
        lean_executable=LEAN_EXECUTABLE,
        build_formal_module=False,
    )
    assert check.ok, check.stderr or check.stdout
    assert "python_confirmed" in check.declaration


@requires_lean
def test_concrete_empty_claim_is_checked_by_lean():
    segments = [[], []]
    result = resolve_segments(segments)
    check = verify_replay_claim(
        segments,
        result,
        lean_executable=LEAN_EXECUTABLE,
        build_formal_module=False,
    )
    assert check.ok, check.stderr or check.stdout
