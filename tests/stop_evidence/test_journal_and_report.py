import json
from pygdbmi.stop_evidence.journal import HistoryJournal, field_value
from pygdbmi.stop_evidence.models import EvidenceStatus, StopState
from pygdbmi.stop_evidence.report import build_report, render_text_report

from tests.stop_evidence.conftest import writable_file_path
from tests.stop_evidence.test_coordinator import (
    error_result,
    memory_done,
    running,
    stopped,
)
from pygdbmi.stop_evidence.coordinator import StopCoordinator


def _two_stop_history():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("sample_id", 0x2000, 4)
    coordinator.on_record(memory_done(token, 0x2000, "01000000"))
    first = coordinator.finalize_stop()

    coordinator.on_record(running())
    coordinator.on_record(stopped())
    late_token, _ = coordinator.request_memory_read("sensor", 0x2008, 4)
    coordinator.on_record(running())
    coordinator.on_record(stopped())
    coordinator.on_record(memory_done(late_token, 0x2008, "88130000"))
    second = coordinator.get_stop("stop-0002")
    third = coordinator.finalize_stop("stop-0003")
    return first, second, third


def test_journal_reopens_with_terminal_states():
    journal_path = writable_file_path()
    journal = HistoryJournal(str(journal_path))
    first, second, third = _two_stop_history()
    for stop in (first, second, third):
        journal.append_stop(stop)

    reopened = HistoryJournal(str(journal_path)).load()
    states = {stop.stop_id: stop.state for stop in reopened}
    assert states["stop-0001"] == StopState.COMPLETE
    assert states["stop-0002"] == StopState.UNFINISHED
    assert states["stop-0003"] == StopState.UNFINISHED

    voided = reopened[1].fields["sensor"].fragments[0]
    assert voided.status == EvidenceStatus.VOIDED


def test_journal_revision_keeps_latest_stop_state():
    journal_path = writable_file_path()
    journal = HistoryJournal(str(journal_path))
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("sample_id", 0x2000, 4)
    stop = coordinator.active_stop()
    journal.append_stop(stop)

    coordinator.on_record(memory_done(token, 0x2000, "05000000"))
    finalized = coordinator.finalize_stop()
    journal.append_stop(finalized)

    reopened = journal.load()
    assert len(reopened) == 1
    assert reopened[0].state == StopState.COMPLETE


def test_each_line_is_valid_json_with_digest():
    journal_path = writable_file_path()
    journal = HistoryJournal(str(journal_path))
    first, _, _ = _two_stop_history()
    journal.append_stop(first)
    with open(journal_path, encoding="utf-8") as handle:
        document = json.loads(handle.readline())
    assert document["schema_version"] == 1
    assert len(document["digest_sha256"]) == 64
    assert document["digest_sha256"] == HistoryJournal.digest(first)


def test_report_attributes_every_field_to_its_own_stop():
    first, second, _ = _two_stop_history()
    report = build_report([first, second])
    assert report["stop_count"] == 2
    row_one, row_two = report["rows"]
    assert row_one["fields"]["sample_id"]["co_stop"] == "stop-0001"
    assert row_one["fields"]["sample_id"]["value_int"] == 1
    assert row_two["state"] == "unfinished"
    assert row_two["voided_fragments"][0]["token"] is not None


def test_partial_field_exposes_missing_intervals():
    coordinator = StopCoordinator()
    coordinator.on_record(stopped())
    token, _ = coordinator.request_memory_read("clock", 0x4000, 8)
    coordinator.on_record(memory_done(token, 0x4000, "ef03"))
    stop = coordinator.finalize_stop()
    row = build_report([stop])["rows"][0]
    assert row["fields"]["clock"]["status"] == "partial"
    assert row["fields"]["clock"]["covered"] == ["0x4000-0x4002"]
    assert row["fields"]["clock"]["missing"] == ["0x4002-0x4008"]
    assert field_value(stop.fields["clock"]) is None


def test_text_report_renders_stop_and_field_status():
    first, _, _ = _two_stop_history()
    text = render_text_report([first])
    assert "stop-0001" in text
    assert "sample_id" in text
    assert "complete" in text




