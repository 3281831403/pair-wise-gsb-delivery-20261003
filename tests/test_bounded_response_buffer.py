#!/usr/bin/env python3
"""
Tests for the bounded response collection mode
(GdbController/IoManager max_response_buffer_size).

Run from top level directory: pytest tests/test_bounded_response_buffer.py
"""

import os
import re
import shutil
import subprocess
import threading
import time
import tracemalloc

import pytest

from pygdbmi.constants import USING_WINDOWS
from pygdbmi.gdbcontroller import GdbController
from pygdbmi.IoManager import BoundedResponseBuffer


if USING_WINDOWS:
    MAKE_CMD = "mingw32-make.exe"
else:
    MAKE_CMD = "make"

PROGRESS_LINES = 5000
PROGRESS_RESULT = PROGRESS_LINES * (PROGRESS_LINES - 1) // 2
BUFFER_CAPACITY = 100


def _output(payload, stream="stdout"):
    return {"type": "output", "message": None, "payload": payload, "stream": stream}


def _notify(message="stopped"):
    return {
        "type": "notify",
        "message": message,
        "payload": {},
        "token": None,
        "stream": "stdout",
    }


def test_buffer_requires_positive_capacity() -> None:
    with pytest.raises(ValueError):
        BoundedResponseBuffer(0)


def test_buffer_drops_oldest_target_output_and_marks_the_gap() -> None:
    buf = BoundedResponseBuffer(3)
    for i in range(10):
        buf.append(_output("progress %d" % i))

    records = buf.pop_all()
    # 3 retained output records plus a single marker where records were dropped
    assert len(records) == 4
    marker = records[0]
    assert marker["type"] == "dropped"
    assert marker["payload"]["dropped"] == 7
    assert marker["payload"]["types"] == ["output"]
    # the observable range of what was dropped
    assert marker["payload"]["first"] == "progress 0"
    assert marker["payload"]["last"] == "progress 6"
    # retained records keep their original order
    assert [r["payload"] for r in records[1:]] == [
        "progress 7",
        "progress 8",
        "progress 9",
    ]
    assert buf.total_dropped == 7
    assert buf.pop_all() == []


def test_buffer_never_drops_debugger_events_even_if_identical() -> None:
    buf = BoundedResponseBuffer(2)
    buf.append(_output("before"))
    # identical debugger events must not be collapsed into one
    for _ in range(10):
        buf.append(_notify())
    for i in range(50):
        buf.append(_output("progress %d" % i))
    buf.append(_notify("exited"))

    records = buf.pop_all()
    notifies = [r for r in records if r["type"] == "notify"]
    assert len(notifies) == 11
    assert notifies[-1]["message"] == "exited"
    # 51 droppable records ("before" + 50 progress) were appended; capacity
    # is 2, so 49 were dropped and their markers sit where the drops happened
    markers = [r for r in records if r["type"] == "dropped"]
    assert sum(m["payload"]["dropped"] for m in markers) == 49
    assert records[0]["type"] == "dropped"
    assert records[0]["payload"]["first"] == "before"
    # the identical notifies were neither collapsed nor reordered
    assert [r["type"] for r in records[1:11]] == ["notify"] * 10
    # the newest target output is retained, in order, ahead of the exit event
    assert records[-3]["payload"] == "progress 48"
    assert records[-2]["payload"] == "progress 49"
    assert records[-1]["message"] == "exited"


def test_buffer_merges_consecutive_drops_into_one_marker() -> None:
    buf = BoundedResponseBuffer(1)
    for i in range(5):
        buf.append(_output("progress %d" % i))
    records = buf.pop_all()
    assert len(records) == 2
    assert records[0]["type"] == "dropped"
    assert records[0]["payload"]["dropped"] == 4
    assert records[0]["payload"]["first"] == "progress 0"
    assert records[0]["payload"]["last"] == "progress 3"
    assert records[1]["payload"] == "progress 4"


def test_buffer_marks_each_gap_separately() -> None:
    buf = BoundedResponseBuffer(1)
    buf.append(_output("progress 0"))
    buf.append(_output("progress 1"))  # drops progress 0
    buf.append(_notify("stopped"))
    buf.append(_output("progress 2"))  # drops progress 1, which also arrived
    # before the notify, so it merges into the same marker
    records = buf.pop_all()
    assert [r["type"] for r in records] == ["dropped", "notify", "output"]
    assert records[0]["payload"]["dropped"] == 2
    assert records[0]["payload"]["first"] == "progress 0"
    assert records[0]["payload"]["last"] == "progress 1"
    assert records[2]["payload"] == "progress 2"


def test_buffer_separates_gaps_around_retained_records() -> None:
    buf = BoundedResponseBuffer(1)
    buf.append(_notify("started"))
    buf.append(_output("progress 0"))
    buf.append(_output("progress 1"))  # drops progress 0
    buf.append(_notify("stopped"))
    buf.append(_output("progress 2"))  # drops progress 1, which arrived before
    # the notify, so it merges into the first marker
    buf.append(_output("progress 3"))  # drops progress 2, a new gap
    records = buf.pop_all()
    assert [r["type"] for r in records] == [
        "notify",
        "dropped",
        "notify",
        "dropped",
        "output",
    ]
    assert records[1]["payload"]["dropped"] == 2
    assert records[1]["payload"]["first"] == "progress 0"
    assert records[1]["payload"]["last"] == "progress 1"
    assert records[3]["payload"]["dropped"] == 1
    assert records[3]["payload"]["first"] == "progress 2"
    assert records[3]["payload"]["last"] == "progress 2"
    assert records[4]["payload"] == "progress 3"


def test_buffer_is_shared_by_all_readers() -> None:
    """Multiple readers drain the same buffer; records are not duplicated
    into per-reader backlogs."""
    buf = BoundedResponseBuffer(4)
    for i in range(4):
        buf.append(_output("progress %d" % i))
    reader_results = []

    def reader():
        reader_results.append(buf.pop_all())

    threads = [threading.Thread(target=reader) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    total = [record for result in reader_results for record in result]
    assert len(total) == 4
    # every record was handed to exactly one reader
    assert sorted(r["payload"] for r in total) == [
        "progress %d" % i for i in range(4)
    ]


def _build_progress_program() -> str:
    if not shutil.which(MAKE_CMD):
        pytest.skip('Could not find executable "%s"' % MAKE_CMD)
    if not shutil.which("gdb"):
        pytest.skip('Could not find executable "gdb"')
    sample_c_code_dir = os.path.join(
        os.path.dirname(os.path.realpath(__file__)), "sample_c_app"
    )
    binary_path = os.path.join(sample_c_code_dir, "pygdbmiprogress.a")
    subprocess.check_output(
        [MAKE_CMD, "progress", "-C", sample_c_code_dir, "--quiet"]
    )
    if USING_WINDOWS:
        binary_path = binary_path.replace("\\", "/")
    return binary_path


def _collect_until(gdbmi, predicate, timeout_sec=30):
    """Collect responses until predicate(responses) is true or time runs out."""
    responses = []
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        responses += gdbmi.get_gdb_response(
            timeout_sec=1, raise_error_on_timeout=False
        )
        if predicate(responses):
            return responses
    raise AssertionError(
        "timed out waiting for expected gdb output; got %d responses" % len(responses)
    )


def _is_stopped(responses):
    # gdb's async records can get interleaved with inferior output mid-line
    # when they share a pipe, so also look at raw payloads
    return any("stopped" == str(r["message"]) for r in responses) or any(
        "breakpoint-hit" in str(r["payload"]) for r in responses
    )


def _is_exited(responses):
    for r in responses:
        if r["type"] == "notify" and r["message"] == "thread-group-exited":
            return True
        if r["message"] == "stopped" and "exited" in str(r["payload"]):
            return True
    return any("thread-group-exited" in str(r["payload"]) for r in responses)


def test_bounded_mode_with_slow_reader() -> None:
    """A program prints two orders of magnitude more progress lines than the
    buffer holds, stops once in the middle, then exits after printing a real
    result. A reader that is paused for seconds must still observe every
    command receipt, the stop, and the exit, plus observable markers where
    ordinary progress was dropped."""
    binary_path = _build_progress_program()
    gdbmi = GdbController(max_response_buffer_size=BUFFER_CAPACITY)
    try:
        responses = gdbmi.write("-file-exec-and-symbols %s" % binary_path)
        assert any(r["type"] == "result" and r["message"] == "done" for r in responses)

        responses = gdbmi.write("-break-insert halfway")
        assert any(r["type"] == "result" and r["message"] == "done" for r in responses)

        # run without reading, then pause the reader for a few seconds while
        # the program floods the buffer with progress lines
        gdbmi.write("-exec-run", read_response=False)
        time.sleep(3)
        responses = _collect_until(gdbmi, _is_stopped)

        # the stop in the middle of the run is intact
        stopped = [r for r in responses if r["message"] == "stopped"]
        if stopped:
            assert any(
                "breakpoint" in str(r["payload"].get("reason", "")) for r in stopped
            )
        else:
            # the stop record was glued to inferior output on the shared pipe
            assert "breakpoint-hit" in "\n".join(str(r) for r in responses)

        # continue to the end, again with a paused reader
        gdbmi.write("-exec-continue", read_response=False)
        time.sleep(3)
        responses += _collect_until(gdbmi, _is_exited)

        # command receipts are complete
        receipts = [r for r in responses if r["type"] == "result"]
        assert any(r["message"] == "running" for r in receipts)

        # the real result printed before exiting survived
        printed = "\n".join(str(r["payload"]) for r in responses)
        assert "result %d" % PROGRESS_RESULT in printed

        # dropped ordinary progress is observable in place, with a count
        markers = [r for r in responses if r["type"] == "dropped"]
        assert markers
        dropped = sum(m["payload"]["dropped"] for m in markers)
        assert dropped == gdbmi.io_manager.dropped_response_count
        # the vast majority of the progress did not fit in the buffer and
        # was dropped rather than buffered without bound
        assert dropped > PROGRESS_LINES * 0.9

        # retained progress lines are readable in their original order.
        # (lines that gdb's own async records got glued into on the shared
        # pipe are excluded; they are debugger-event-shaped, not progress)
        retained = []
        for r in responses:
            if r["type"] not in ("output", "target"):
                continue
            match = re.fullmatch(r"progress (\d+)", str(r["payload"]).strip())
            if match:
                retained.append(int(match.group(1)))
        assert retained == sorted(retained)
        assert len(retained) < PROGRESS_LINES // 2
    finally:
        gdbmi.exit()
    assert gdbmi.gdb_process is None


def test_bounded_mode_single_query_has_no_added_fixed_wait() -> None:
    """A single query in bounded mode must not gain a large fixed wait."""
    gdbmi = GdbController(max_response_buffer_size=BUFFER_CAPACITY)
    try:
        start = time.time()
        responses = gdbmi.write("-gdb-show mi-async", timeout_sec=5)
        elapsed = time.time() - start
        assert any(r["type"] == "result" for r in responses)
        assert elapsed < 2
    finally:
        gdbmi.exit()


def _measure_peak_memory(max_response_buffer_size, binary_path, keep_all):
    """Run the progress program and return the peak python memory (bytes)
    used while its output is being consumed."""
    kwargs = {}
    if max_response_buffer_size is not None:
        kwargs["max_response_buffer_size"] = max_response_buffer_size
    gdbmi = GdbController(**kwargs)
    try:
        gdbmi.write("-file-exec-and-symbols %s" % binary_path, timeout_sec=3)
        gdbmi.write("-exec-run", read_response=False)
        tracemalloc.start()
        try:
            exited = False
            deadline = time.time() + 30
            if keep_all:
                # everything is handed to the reader, so memory grows with
                # the target's output
                collected = []
                while time.time() < deadline and not exited:
                    collected += gdbmi.get_gdb_response(
                        timeout_sec=1, raise_error_on_timeout=False
                    )
                    if any(r["message"] == "thread-group-exited" for r in collected):
                        exited = True
            else:
                # a slow reader consumes and discards in small batches
                while time.time() < deadline and not exited:
                    responses = gdbmi.get_gdb_response(
                        timeout_sec=1, raise_error_on_timeout=False
                    )
                    if any(r["message"] == "thread-group-exited" for r in responses):
                        exited = True
                    del responses
                assert exited
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    finally:
        gdbmi.exit()
    return peak


def test_bounded_mode_memory_is_controlled_by_capacity() -> None:
    """For the same run, bounded mode's python peak memory is controlled by
    the explicit capacity rather than by the volume of target output."""
    binary_path = _build_progress_program()
    unbounded_peak = _measure_peak_memory(None, binary_path, keep_all=True)
    bounded_peak = _measure_peak_memory(
        BUFFER_CAPACITY, binary_path, keep_all=False
    )
    assert bounded_peak < unbounded_peak / 2, (
        "bounded peak %.2f MB was not less than half of unbounded peak %.2f MB"
        % (bounded_peak / 1e6, unbounded_peak / 1e6)
    )


def test_default_mode_is_unchanged() -> None:
    """The default batch-wise reading mode does not use a background buffer."""
    gdbmi = GdbController()
    try:
        assert gdbmi.io_manager.max_response_buffer_size is None
        assert gdbmi.io_manager.dropped_response_count == 0
        responses = gdbmi.write("-gdb-show mi-async", timeout_sec=5)
        assert any(r["type"] == "result" for r in responses)
    finally:
        gdbmi.exit()
