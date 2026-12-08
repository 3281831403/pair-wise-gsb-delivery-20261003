#!/usr/bin/env python3
"""Integration tests for pygdbmi.varsampler.

Two worker threads walk the same recursive function (see
tests/sample_c_app/twothreads.c). These tests drive real gdb sessions
through stop/continue cycles and verify that the sampler distinguishes
new/changed/unchanged/out-of-scope/no-value objects, attributes every
sample to the actual stop, keeps read-only snapshots of vanished objects,
isolates parallel frame views, and keeps bounded state.

Run from top level directory: python -m pytest tests/test_varsampler.py
"""

import gc
import os
import shutil
import subprocess
import tracemalloc

import pytest

from pygdbmi.constants import USING_WINDOWS
from pygdbmi.gdbcontroller import GdbController
from pygdbmi.varsampler import VarSampler, VarSamplerError, VarStatus


if USING_WINDOWS:
    MAKE_CMD = "mingw32-make.exe"
else:
    MAKE_CMD = "make"

RECURSE_ENTRY_LINE = 15  # if (depth > 0) {  -- hit on every recursion level
LOOP_LINE = 30  # sink = round; /* bp_loop */ -- hit after recurse() returned
BINARY_NAME = "pygdbmiapp_twothreads.exe"


def _get_c_program(makefile_target_name: str, binary_name: str) -> str:
    """build c program and return path to binary"""
    if not shutil.which(MAKE_CMD):
        raise AssertionError(
            'Could not find executable "%s". Ensure it is installed and on your $PATH.'
            % MAKE_CMD
        )

    sample_c_code_dir = os.path.join(
        os.path.dirname(os.path.realpath(__file__)), "sample_c_app"
    )
    binary_path = os.path.join(sample_c_code_dir, binary_name)
    subprocess.check_output(
        [MAKE_CMD, makefile_target_name, "-C", sample_c_code_dir, "--quiet"]
    )
    return binary_path


def _done_payload(gdbmi: GdbController, cmd: str) -> dict:
    for resp in gdbmi.write(cmd):
        if resp.get("type") == "result":
            assert resp.get("message") == "done", "%s failed: %s" % (cmd, resp)
            return resp.get("payload") or {}
    raise AssertionError("no result record for %s" % cmd)


def _worker_thread_ids(gdbmi: GdbController) -> list:
    payload = _done_payload(gdbmi, "-thread-info")
    return [t["id"] for t in payload["threads"] if t["frame"].get("func") == "recurse"]


def _current_selection(gdbmi: GdbController) -> tuple:
    payload = _done_payload(gdbmi, "-thread-info")
    frame = _done_payload(gdbmi, "-stack-info-frame")["frame"]
    return payload["current-thread-id"], frame["level"]


def _gdb_frame_values(gdbmi: GdbController, thread_id: str, frame_level: int) -> dict:
    gdbmi.write("-thread-select %s" % thread_id)
    gdbmi.write("-stack-select-frame %d" % frame_level)
    variables = _done_payload(gdbmi, "-stack-list-variables 1")["variables"]
    return {v["name"]: v["value"] for v in variables}


def _gdb_registers(gdbmi: GdbController, names) -> dict:
    all_names = _done_payload(gdbmi, "-data-list-register-names")["register-names"]
    index_of = {name: i for i, name in enumerate(all_names)}
    cmd = "-data-list-register-values x " + " ".join(str(index_of[n]) for n in names)
    values = _done_payload(gdbmi, cmd)["register-values"]
    by_number = {int(v["number"]): v["value"] for v in values}
    return {n: by_number[index_of[n]] for n in names}


def _continue_thread(gdbmi: GdbController, sampler: VarSampler, thread_id: str):
    gdbmi.write("-thread-select %s" % thread_id)
    return sampler.notify_stopped(gdbmi.write("-exec-continue", timeout_sec=5))


@pytest.fixture()
def session():
    binary = _get_c_program("twothreads", BINARY_NAME)
    if USING_WINDOWS:
        binary = binary.replace("\\", "/")
    gdbmi = GdbController()
    gdbmi.write("-file-exec-and-symbols %s" % binary)
    gdbmi.write("-break-insert twothreads.c:%d" % RECURSE_ENTRY_LINE)
    gdbmi.write("-break-insert twothreads.c:%d" % LOOP_LINE)
    sampler = VarSampler(gdbmi)
    sampler.notify_stopped(gdbmi.write("-exec-run", timeout_sec=5))
    # make sure both worker threads are inside recurse() before locking the scheduler
    for _ in range(10):
        if len(_worker_thread_ids(gdbmi)) >= 2:
            break
        sampler.notify_stopped(gdbmi.write("-exec-continue", timeout_sec=5))
    gdbmi.write("-gdb-set scheduler-locking on")
    yield gdbmi, sampler
    sampler.close()
    # kill the stopped inferior so its executable is not locked for the next build
    try:
        gdbmi.write("-exec-abort", timeout_sec=1, raise_error_on_timeout=False)
    except Exception:
        pass
    gdbmi.exit()


def test_first_sample_matches_gdb(session) -> None:
    gdbmi, sampler = session
    thread_id = _worker_thread_ids(gdbmi)[0]

    result = sampler.sample(thread_id, 0)

    assert result.stop.seq == sampler.current_stop.seq
    assert result.thread_id == thread_id
    assert result.frame["func"] == "recurse"
    by_name = {v.name: v for v in result.vars}
    assert {"depth", "tag", "local_val", "marker"} <= set(by_name)
    assert all(v.status is VarStatus.NEW for v in result.vars)
    # values and registers must match what gdb reports for that thread/frame
    gdb_values = _gdb_frame_values(gdbmi, thread_id, 0)
    for change in result.vars:
        assert change.value == gdb_values[change.name]
        assert change.snapshot.value == gdb_values[change.name]
    assert result.registers == _gdb_registers(gdbmi, result.registers.keys())


def test_frame_return_concludes_objects_and_reentry_creates_new(session) -> None:
    gdbmi, sampler = session
    thread_id = _worker_thread_ids(gdbmi)[0]

    first = sampler.sample(thread_id, 0)
    first_ids = {v.name: v.object_id for v in first.vars}
    first_vals = {v.name: v.value for v in first.vars}

    # walk this thread until recurse() has fully returned (stop in worker)
    stop = _continue_thread(gdbmi, sampler, thread_id)
    while stop.func != "worker":
        stop = _continue_thread(gdbmi, sampler, thread_id)

    at_caller = sampler.sample(thread_id, 0)
    concluded = {v.name: v for v in at_caller.concluded}
    # every object of the returned frame has an explicit conclusion
    assert set(concluded) == {"depth", "tag", "local_val", "marker"}
    for name, change in concluded.items():
        assert change.status is VarStatus.OUT_OF_SCOPE
        assert change.value is None  # no live value anymore
        assert change.object_id == first_ids[name]
        # the read-only snapshot still shows the last confirmed stop's value
        assert change.snapshot.value == first_vals[name]
        assert change.snapshot.stop_seq == first.stop.seq
    # the confirmed old sample itself is still readable and attributed to its stop
    assert sampler.get_result(first.stop.seq) is first
    assert sampler.get_result(at_caller.stop.seq) is at_caller
    assert at_caller.stop.seq > first.stop.seq

    # walk to the next entry of recurse(); the query is attributed to that stop
    stop = _continue_thread(gdbmi, sampler, thread_id)
    while stop.func != "recurse":
        stop = _continue_thread(gdbmi, sampler, thread_id)

    reentry = sampler.sample(thread_id, 0)
    assert reentry.stop.seq == sampler.current_stop.seq
    by_name = {v.name: v for v in reentry.vars}
    assert {"depth", "tag", "local_val", "marker"} <= set(by_name)
    gdb_values = _gdb_frame_values(gdbmi, thread_id, 0)
    for name, change in by_name.items():
        assert change.status is VarStatus.NEW
        assert change.object_id != first_ids[name]  # same name, different object
        assert change.value == gdb_values[name]
    # the dead object's snapshot is not confused with the new live value
    old_snapshot = sampler.snapshot_of(first_ids["local_val"])
    assert old_snapshot.value == first_vals["local_val"]
    assert old_snapshot.stop_seq == first.stop.seq
    if by_name["local_val"].value != first_vals["local_val"]:
        assert old_snapshot.value != by_name["local_val"].value


def test_first_sample_of_other_thread_matches_gdb(session) -> None:
    gdbmi, sampler = session
    thread_a, thread_b = _worker_thread_ids(gdbmi)[:2]

    # move thread a through a few stops while thread b stays put
    for _ in range(3):
        _continue_thread(gdbmi, sampler, thread_a)
        sampler.sample(thread_a, 0)

    # thread b never moved; its first sample must match gdb's current report
    result = sampler.sample(thread_b, 0)
    assert result.stop.seq == sampler.current_stop.seq
    assert result.thread_id == thread_b
    assert result.vars and all(v.status is VarStatus.NEW for v in result.vars)
    gdb_values = _gdb_frame_values(gdbmi, thread_b, 0)
    for change in result.vars:
        assert change.value == gdb_values[change.name]
    assert result.registers == _gdb_registers(gdbmi, result.registers.keys())


def test_parallel_frame_views_do_not_interfere(session) -> None:
    gdbmi, sampler = session
    thread_id = _worker_thread_ids(gdbmi)[0]

    # stop one level deeper so frames 0 and 1 are both recurse()
    stop = _continue_thread(gdbmi, sampler, thread_id)
    assert stop.func == "recurse"
    selection_before = _current_selection(gdbmi)

    frame0 = sampler.sample(thread_id, 0)
    frame1 = sampler.sample(thread_id, 1)
    assert _current_selection(gdbmi) == selection_before

    assert frame0.stop.seq == frame1.stop.seq  # same actual stop
    val0 = {v.name: v for v in frame0.vars}["local_val"]
    val1 = {v.name: v for v in frame1.vars}["local_val"]
    # same variable name, same function, different live objects and values
    assert val0.object_id != val1.object_id
    assert val0.value != val1.value
    assert val0.value == _gdb_frame_values(gdbmi, thread_id, 0)["local_val"]
    assert val1.value == _gdb_frame_values(gdbmi, thread_id, 1)["local_val"]

    # the direct gdb reads above moved the selected frame; put it back
    gdbmi.write("-thread-select %s" % thread_id)
    gdbmi.write("-stack-select-frame %s" % selection_before[1])

    # viewing frame 1 did not disturb frame 0's objects
    again0 = sampler.sample(thread_id, 0)
    val0_again = {v.name: v for v in again0.vars}["local_val"]
    assert val0_again.object_id == val0.object_id
    assert val0_again.status is VarStatus.UNCHANGED
    assert val0_again.value == val0.value
    assert _current_selection(gdbmi) == selection_before


def test_unknown_expression_reports_no_value(session) -> None:
    gdbmi, sampler = session
    thread_id = _worker_thread_ids(gdbmi)[0]

    result = sampler.sample(thread_id, 0, expressions=["no_such_variable"])

    assert len(result.vars) == 1
    change = result.vars[0]
    assert change.status is VarStatus.NO_VALUE
    assert change.object_id is None
    assert change.value is None


def test_notify_stopped_requires_stopped_record(session) -> None:
    _, sampler = session
    with pytest.raises(VarSamplerError):
        sampler.notify_stopped([])


def test_state_stays_bounded_over_many_stops(session) -> None:
    gdbmi, sampler = session
    thread_id = _worker_thread_ids(gdbmi)[0]

    sampler.sample(thread_id, 0)  # warm up (register names cached etc.)
    gc.collect()
    tracemalloc.start()
    gc.collect()
    mem_before = tracemalloc.get_traced_memory()[0]
    for _ in range(12):
        _continue_thread(gdbmi, sampler, thread_id)
        sampler.sample(thread_id, 0)
    gc.collect()
    mem_after = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()

    stats = sampler.stats()
    # a dozen stops of this program cycle through ~15 live objects at peak;
    # an unbounded implementation would hold dozens of varobjs and results
    assert stats["live_varobjs"] <= 20
    assert stats["results_retained"] <= sampler.max_results
    assert stats["concluded_retained"] <= sampler.max_concluded
    assert mem_after - mem_before < 512 * 1024