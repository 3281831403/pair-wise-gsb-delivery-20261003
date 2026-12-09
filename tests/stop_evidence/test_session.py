import pytest

from pygdbmi.stop_evidence.journal import HistoryJournal
from pygdbmi.stop_evidence.models import ReadOnlyViolation, StopState
from tests.stop_evidence.conftest import writable_file_path
from pygdbmi.stop_evidence.session import ReadOnlyGdbSession


class FakeGdb:
    def __init__(self, scripted):
        self._scripted = list(scripted)
        self.sent = []
        self.exited = False

    def write(self, command, read_response=True, **kwargs):
        self.sent.append(command)
        return []

    def get_gdb_response(self, timeout_sec, raise_error_on_timeout):
        if not self._scripted:
            return []
        return self._scripted.pop(0)

    def exit(self):
        self.exited = True


def stopped(thread_id="1", addr="0x1000", func="measurement_landmark"):
    return {
        "type": "notify",
        "message": "stopped",
        "token": None,
        "payload": {
            "reason": "breakpoint-hit",
            "thread-id": thread_id,
            "frame": {"addr": addr, "func": func},
        },
    }


def running():
    return {"type": "notify", "message": "running", "token": None, "payload": {}}


def memory_done(token, begin, contents):
    return {
        "type": "result",
        "message": "done",
        "token": token,
        "payload": {
            "memory": [
                {
                    "begin": "0x%x" % begin,
                    "end": "0x%x" % (begin + len(contents) // 2),
                    "contents": contents,
                }
            ]
        },
    }


def test_read_only_guard_blocks_writes_and_non_allowlisted_commands():
    session = ReadOnlyGdbSession(gdb=FakeGdb([]))
    for bad in (
        "-data-write-memory-bytes 0x1000 ab",
        "-environment-cd /tmp",
        "-break-insert main",
        "set var x=1",
        "-gdb-set pagination off",
    ):
        with pytest.raises(ReadOnlyViolation):
            session._send_read_command(bad)
    assert session.gdb.sent == []


def test_allowed_memory_read_is_sent_with_coordinator_token():
    session = ReadOnlyGdbSession(gdb=FakeGdb([]))
    session.coordinator.on_record(stopped())
    token = session.read_field("sensor", 0x2008, 4)
    assert session.gdb.sent == ["1-data-read-memory-bytes 0x2008 4"]
    assert token == 1


def test_pump_persists_finalized_stop_and_bounds_inflight():
    records = [[stopped()]]
    journal = HistoryJournal(writable_file_path())
    session = ReadOnlyGdbSession(gdb=FakeGdb(records), journal=journal)
    session.pump()
    token = session.read_field("sensor", 0x2008, 4)
    session.gdb._scripted.append([memory_done(token, 0x2008, "88130000")])
    session.pump()
    stop = session.finish_active_stop()
    assert stop.state == StopState.COMPLETE

    reloaded = journal.load()
    assert len(reloaded) == 1
    assert reloaded[0].fields["sensor"].raw_bytes_hex == "88130000"


def test_cross_stop_inflight_answer_is_voided_in_persisted_history():
    session = ReadOnlyGdbSession(
        gdb=FakeGdb([]),
        journal=HistoryJournal(writable_file_path()),
    )
    session.coordinator.on_record(stopped())
    token = session.read_field("sensor", 0x2008, 4)
    session.coordinator.on_record(running())
    session.coordinator.on_record(stopped(addr="0x1000", func="measurement_landmark"))
    session.gdb._scripted.append([memory_done(token, 0x2008, "88130000")])
    session.pump()
    session.finish_active_stop()

    history = session.history()
    first = history[0]
    assert first.fields["sensor"].fragments[0].status.value == "voided"
    assert history[1].fields == {}


def test_restart_batch_does_not_block_independent_reader():
    session = ReadOnlyGdbSession(gdb=FakeGdb([]))
    session.coordinator.on_record(stopped())
    slow = session.read_field("slow", 0x1000, 64, batch_id="slow-batch")
    quick = session.read_field("quick", 0x2000, 4)

    session.restart_batch("slow-batch")
    assert session.coordinator.inflight_count == 1
    session.gdb._scripted.append([memory_done(quick, 0x2000, "01000000")])
    session.pump()

    stop = session.coordinator.active_stop()
    assert stop.fields["quick"].raw_bytes_hex == "01000000"
    assert stop.fields["slow"].fragments[0].status.value == "voided"


def test_close_finalizes_open_stops_and_exits_gdb():
    session = ReadOnlyGdbSession(
        gdb=FakeGdb([]),
        journal=HistoryJournal(writable_file_path()),
    )
    session.coordinator.on_record(stopped())
    session.close()
    assert session.gdb.exited
    assert session.history()[0].state == StopState.UNFINISHED
