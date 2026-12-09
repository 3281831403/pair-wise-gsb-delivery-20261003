import pytest

from pygdbmi.stop_evidence.coordinator import StopCoordinator
from pygdbmi.stop_evidence.models import EvidenceStatus, StopState


def stopped(sequence_thread="1", reason="breakpoint-hit", addr="0x1000", func="f"):
    return {
        "type": "notify",
        "message": "stopped",
        "token": None,
        "payload": {
            "reason": reason,
            "thread-id": sequence_thread,
            "frame": {"addr": addr, "func": func, "file": "x.c", "line": "3"},
        },
    }


def running():
    return {
        "type": "notify",
        "message": "running",
        "token": None,
        "payload": {"thread-id": "all"},
    }


def memory_done(token, begin, contents):
    return {
        "type": "result",
        "message": "done",
        "token": token,
        "payload": {
            "memory": [
                {"begin": "0x%x" % begin, "end": "0x%x" % (begin + len(contents) // 2),
                 "contents": contents}
            ]
        },
    }


def error_result(token, msg="Cannot access memory"):
    return {
        "type": "result",
        "message": "error",
        "token": token,
        "payload": {"msg": msg},
    }


def test_reads_are_bound_to_the_stop_where_they_complete():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token_id, _ = coordinator.request_memory_read("sample_id", 0x2000, 4)
    token_sensor, _ = coordinator.request_memory_read("sensor", 0x2008, 4)

    coordinator.on_record(memory_done(token_id, 0x2000, "01000000"))
    coordinator.on_record(memory_done(token_sensor, 0x2008, "88130000"))
    stop = coordinator.finalize_stop()

    assert stop.stop_id == "stop-0001"
    assert stop.fields["sample_id"].status == EvidenceStatus.COMPLETE
    assert stop.fields["sensor"].raw_bytes_hex == "88130000"
    assert all(
        fragment.stop_id == "stop-0001"
        for field_read in stop.fields.values()
        for fragment in field_read.fragments
    )


def test_inflight_read_resuming_before_answer_is_voided_not_reattributed():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("sample_id", 0x2000, 4)

    # The target resumes and stops again at the *same* address/symbol while the
    # first read still has no answer.
    coordinator.on_record(running())
    coordinator.on_record(stopped())
    assert coordinator.active_stop_id == "stop-0002"

    # A late answer for the old token must never populate the new stop.
    coordinator.on_record(memory_done(token, 0x2000, "02000000"))
    first = coordinator.get_stop("stop-0001")
    second = coordinator.get_stop("stop-0002")

    fragment = first.fields["sample_id"].fragments[0]
    assert fragment.status == EvidenceStatus.VOIDED
    assert fragment.raw_bytes_hex == ""
    assert fragment.error is not None
    assert first.state == StopState.UNFINISHED
    assert "sample_id" not in second.fields
    assert coordinator.inflight_count == 0


def test_same_address_and_value_keep_distinct_stop_identities():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped(addr="0x1000", func="measurement_landmark"))
    token_a, _ = coordinator.request_memory_read("sensor", 0x2008, 4)
    coordinator.on_record(memory_done(token_a, 0x2008, "88130000"))
    coordinator.finalize_stop()

    coordinator.on_record(running())
    coordinator.on_record(stopped(addr="0x1000", func="measurement_landmark"))
    token_b, _ = coordinator.request_memory_read("sensor", 0x2008, 4)
    coordinator.on_record(memory_done(token_b, 0x2008, "88130000"))
    stop_b = coordinator.finalize_stop()

    stop_a = coordinator.get_stop("stop-0001")
    assert stop_a.stop_id != stop_b.stop_id
    assert stop_a.frame_addr == stop_b.frame_addr
    assert stop_a.frame_func == stop_b.frame_func
    assert (
        stop_a.fields["sensor"].raw_bytes_hex
        == stop_b.fields["sensor"].raw_bytes_hex
    )
    assert (
        stop_a.fields["sensor"].fragments[0].stop_id
        != stop_b.fields["sensor"].fragments[0].stop_id
    )


def test_different_threads_with_same_address_do_not_corroborate_one_row():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped(sequence_thread="1"))
    token_one, _ = coordinator.request_memory_read("sensor", 0x3000, 4)
    coordinator.on_record(memory_done(token_one, 0x3000, "0a000000"))
    stop_one = coordinator.finalize_stop()

    coordinator.on_record(running())
    coordinator.on_record(stopped(sequence_thread="2"))
    token_two, _ = coordinator.request_memory_read("sensor", 0x3000, 4)
    coordinator.on_record(memory_done(token_two, 0x3000, "0a000000"))
    stop_two = coordinator.finalize_stop()

    assert stop_one.thread_id == "1"
    assert stop_two.thread_id == "2"
    assert stop_one.stop_id != stop_two.stop_id
    assert stop_one.fields["sensor"].fragments[0].thread_id == "1"
    assert stop_two.fields["sensor"].fragments[0].thread_id == "2"


def test_partial_read_records_covered_and_missing_ranges():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("clock", 0x4000, 8)
    # GDB only returns the first two of eight requested bytes.
    coordinator.on_record(memory_done(token, 0x4000, "ef03"))
    stop = coordinator.finalize_stop()

    field_read = stop.fields["clock"]
    assert field_read.status == EvidenceStatus.PARTIAL
    assert field_read.covered == [[0x4000, 0x4002]]
    assert field_read.missing == [[0x4002, 0x4008]]
    assert field_read.raw_bytes_hex == "ef03"
    assert stop.state == StopState.UNFINISHED


def test_later_stop_cannot_fill_the_missing_range():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    first_token, _ = coordinator.request_memory_read("clock", 0x4000, 8)
    coordinator.on_record(memory_done(first_token, 0x4000, "ef03"))
    coordinator.finalize_stop()

    coordinator.on_record(running())
    coordinator.on_record(stopped())
    second_token, _ = coordinator.request_memory_read("clock", 0x4000, 8)
    coordinator.on_record(memory_done(second_token, 0x4000, "ef03ab0700000000"))
    coordinator.finalize_stop()

    first = coordinator.get_stop("stop-0001")
    assert first.fields["clock"].missing == [[0x4002, 0x4008]]
    assert first.fields["clock"].raw_bytes_hex == "ef03"


def test_failed_read_is_kept_with_error_and_does_not_invent_bytes():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("sensor", 0x5000, 4)
    coordinator.on_record(error_result(token))
    stop = coordinator.finalize_stop()

    field_read = stop.fields["sensor"]
    assert field_read.status == EvidenceStatus.FAILED
    assert field_read.covered == []
    assert field_read.missing == [[0x5000, 0x5004]]
    assert field_read.fragments[0].error == "Cannot access memory"


def test_restarting_a_batch_cancels_only_its_pending_reads():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    batch_token, _ = coordinator.request_memory_read(
        "sensor", 0x6000, 4, batch_id="batch-a"
    )
    other_token, _ = coordinator.request_memory_read("clock", 0x6008, 4)

    voided = coordinator.restart_batch("batch-a")
    assert voided == [batch_token]
    assert coordinator.inflight_count == 1

    coordinator.on_record(memory_done(other_token, 0x6008, "11000000"))
    stop = coordinator.active_stop()
    assert stop.fields["sensor"].fragments[0].status == EvidenceStatus.VOIDED
    assert stop.fields["clock"].status == EvidenceStatus.COMPLETE

    # A late result for the cancelled token is simply ignored.
    coordinator.on_record(memory_done(batch_token, 0x6000, "22000000"))
    assert stop.fields["sensor"].raw_bytes_hex == ""


def test_inflight_storage_is_bounded_by_outstanding_reads():
    coordinator = StopCoordinator(max_inflight=2)
    coordinator.on_record(stopped())
    coordinator.request_memory_read("a", 0x100, 1)
    coordinator.request_memory_read("b", 0x101, 1)
    with pytest.raises(OverflowError):
        coordinator.request_memory_read("c", 0x102, 1)

    first = coordinator.stops()[0].fields["a"].fragments[0].token
    coordinator.on_record(memory_done(first, 0x100, "aa"))
    assert coordinator.inflight_count == 1
    coordinator.request_memory_read("c", 0x102, 1)
    assert coordinator.inflight_count == 2


def test_request_without_an_active_stop_is_rejected():
    coordinator = StopCoordinator()
    with pytest.raises(RuntimeError):
        coordinator.request_memory_read("a", 0x100, 1)


def test_complete_stop_requires_every_field_complete():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("a", 0x100, 4)
    coordinator.on_record(memory_done(token, 0x100, "01020304"))
    missing_token, _ = coordinator.request_memory_read("b", 0x110, 4)
    coordinator.on_record(error_result(missing_token))
    stop = coordinator.finalize_stop()
    assert stop.state == StopState.UNFINISHED


def test_buffered_result_ahead_of_running_notification_is_still_voided():
    # GDB can flush a queued read result before the *running notification that
    # invalidates it, even though the target already left the stop.  Processing
    # the pump batch must honour the lifecycle transition, not the flush order.
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("sensor", 0x2008, 4)

    coordinator.on_records(
        [
            memory_done(token, 0x2008, "88130000"),
            running(),
            stopped(addr="0x1000", func="measurement_landmark"),
        ]
    )

    first = coordinator.get_stop("stop-0001")
    second = coordinator.get_stop("stop-0002")
    fragment = first.fields["sensor"].fragments[0]
    assert fragment.status == EvidenceStatus.VOIDED
    assert fragment.raw_bytes_hex == ""
    assert "sensor" not in second.fields
    assert coordinator.inflight_count == 0


def test_unknown_token_result_is_kept_as_orphan_not_silently_dropped():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    coordinator.on_record(memory_done(999, 0x7000, "ab000000"))

    orphans = coordinator.orphans()
    assert len(orphans) == 1
    orphan = orphans[0]
    assert orphan.token == 999
    assert orphan.status == EvidenceStatus.VOIDED
    assert orphan.raw_bytes_hex == "ab000000"
    assert orphan.stop_id is None
    # The active stop must not absorb bytes it never requested.
    assert coordinator.active_stop().fields == {}
