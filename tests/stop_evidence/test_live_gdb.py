"""End-to-end evidence collection against a real GDB subprocess.

Skipped automatically when the native toolchain is unavailable, so the pure
state-machine tests remain runnable on any host.
"""

import os
import shutil
import subprocess

import pytest

from pygdbmi.gdbcontroller import GdbController
from pygdbmi.stop_evidence.journal import HistoryJournal
from pygdbmi.stop_evidence.models import EvidenceStatus, StopState
from pygdbmi.stop_evidence.report import build_report
from pygdbmi.stop_evidence.session import ReadOnlyGdbSession, ReadOnlyViolation

from tests.stop_evidence.conftest import writable_file_path


APP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "measurement_app")
BINARY = os.path.join(APP_DIR, "measurement.elf")
GDB = shutil.which("gdb")
GCC = shutil.which("gcc")


def _build_binary():
    if GDB is None or GCC is None:
        pytest.skip("native gdb/gcc toolchain not available")
    if not os.path.exists(BINARY):
        subprocess.check_call(
            [GCC, "-g", "-O0", "-gdwarf-4", "-o", BINARY,
             os.path.join(APP_DIR, "measure.c")]
        )


def _symbol_address(gdb, symbol):
    records = gdb.write("-data-evaluate-expression &%s" % symbol)
    for record in records:
        if record.get("message") == "done":
            value = record["payload"]["value"]
            return int(value.split()[0], 16)
    raise RuntimeError("could not resolve symbol %s" % symbol)


def _wait_for_stopped(session, timeout_sec=5.0):
    import time

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        session.pump(timeout_sec=0.2)
        if session.coordinator.active_stop_id is not None:
            return session.coordinator.active_stop()
    raise TimeoutError("target never stopped")


def test_live_three_fields_are_attributed_to_distinct_real_stops():
    _build_binary()
    gdb = GdbController()
    session = ReadOnlyGdbSession(
        gdb=gdb, journal=HistoryJournal(writable_file_path("live"))
    )
    try:
        binary = BINARY.replace("\\", "/")
        gdb.write("-file-exec-and-symbols %s" % binary)
        gdb.write("-break-insert measurement_landmark")
        gdb.write("-exec-run", read_response=False)

        first = _wait_for_stopped(session)
        sample_addr = _symbol_address(gdb, "g_sample_id")
        clock_addr = _symbol_address(gdb, "g_clock_ticks")
        sensor_addr = _symbol_address(gdb, "g_sensor_value")

        token_sample = session.read_field("sample_id", sample_addr, 4)
        token_clock = session.read_field("clock", clock_addr, 4)
        token_sensor = session.read_field("sensor", sensor_addr, 4)
        for token in (token_sample, token_clock, token_sensor):
            session.wait_for_token(token, timeout_sec=5.0)

        first = session.coordinator.active_stop()
        assert first.fields["sample_id"].raw_bytes_hex == "01000000"
        assert first.fields["clock"].raw_bytes_hex == "e8030000"
        assert first.fields["sensor"].raw_bytes_hex == "88130000"
        assert all(
            fragment.stop_id == first.stop_id
            for field_read in first.fields.values()
            for fragment in field_read.fragments
        )
        completed_first = session.finish_active_stop()
        assert completed_first.state == StopState.COMPLETE

        gdb.write("-exec-continue", read_response=False)
        second = _wait_for_stopped(session)
        assert second.stop_id != first.stop_id
        assert second.frame_addr == first.frame_addr
        assert second.frame_func == first.frame_func
        token = session.read_field("sample_id", sample_addr, 4)
        session.wait_for_token(token, timeout_sec=5.0)
        second = session.coordinator.active_stop()
        assert second.fields["sample_id"].raw_bytes_hex == "02000000"
        session.finish_active_stop()

        history = session.history()
        report = build_report(history)
        assert report["stop_count"] >= 2
        assert report["rows"][0]["fields"]["sample_id"]["co_stop"] == first.stop_id
        assert report["rows"][1]["fields"]["sample_id"]["co_stop"] == second.stop_id
        for row in report["rows"]:
            assert len(row["digest_sha256"]) == 64
    finally:
        session.close()


def test_live_inflight_read_across_a_new_stop_is_voided():
    _build_binary()
    gdb = GdbController()
    session = ReadOnlyGdbSession(
        gdb=gdb, journal=HistoryJournal(writable_file_path("live-void"))
    )
    try:
        binary = BINARY.replace("\\", "/")
        gdb.write("-file-exec-and-symbols %s" % binary)
        gdb.write("-break-insert measurement_landmark")
        gdb.write("-exec-run", read_response=False)
        first = _wait_for_stopped(session)
        sensor_addr = _symbol_address(gdb, "g_sensor_value")

        # Schedule the read but do not pump.  Then resume and reach the next
        # identical stop; GDB only emits the read result after the new stop,
        # reproducing "a read still outstanding when the target auto-stops".
        token = session.read_field("sensor", sensor_addr, 4, batch_id="at-risk")
        gdb.write("-exec-continue", read_response=False)
        import time

        deadline = time.monotonic() + 5.0
        second = None
        while time.monotonic() < deadline:
            session.pump(timeout_sec=0.2)
            if (
                session.coordinator.active_stop_id is not None
                and session.coordinator.active_stop_id != first.stop_id
            ):
                second = session.coordinator.active_stop()
                break
        assert second is not None
        # Drain the late read result now that a newer stop is active.
        session.pump(timeout_sec=0.5)

        first_stop = session.coordinator.get_stop(first.stop_id)
        fragment = first_stop.fields["sensor"].fragments[0]
        assert fragment.token == token
        assert fragment.status == EvidenceStatus.VOIDED
        assert "sensor" not in second.fields
        assert session.coordinator.inflight_count == 0
        session.finish_active_stop()
    finally:
        session.close()


def test_live_read_only_guard_refuses_target_mutation():
    _build_binary()
    gdb = GdbController()
    session = ReadOnlyGdbSession(gdb=gdb)
    try:
        with pytest.raises(ReadOnlyViolation):
            session._send_read_command("-data-write-memory-bytes 0x1000 ab")
        with pytest.raises(ReadOnlyViolation):
            session._send_read_command("-break-insert main")
    finally:
        gdb.exit()
