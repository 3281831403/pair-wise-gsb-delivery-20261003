import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List

import pytest

from pygdbmi.gdbmiparser import GdbMiList, parse_response


SOURCE = r"""
#include <cstdio>
#include <thread>

__attribute__((noinline)) int foo(int x) { return x + 1; }
__attribute__((noinline)) double foo(double x) { return x + 1.0; }

__attribute__((noinline)) void hit_int() {
    std::printf("int result %d\n", foo(1));
}

__attribute__((noinline)) void hit_double() {
    std::printf("double result %f\n", foo(2.0));
}

int main() {
    std::thread first(hit_int);
    std::thread second(hit_double);
    first.join();
    second.join();
    return 0;
}
"""

GDB_COMMANDS = """\
-file-exec-and-symbols {exe}
-break-insert foo
-exec-run
-stack-list-frames
-exec-continue
-stack-list-frames
-exec-continue
-stack-list-frames
-exec-continue
-stack-list-frames
-gdb-exit
"""


def _require_tools() -> None:
    if shutil.which("gdb") is None or shutil.which("g++") is None:
        pytest.skip("gdb and g++ are required for this live-session test")


def _build_program(tmp_path: Path) -> Path:
    source = tmp_path / "two_threads.cpp"
    exe = tmp_path / "two_threads.exe"
    source.write_text(SOURCE, encoding="utf-8")
    try:
        subprocess.run(
            [
                "g++",
                "-g",
                "-O0",
                "-pthread",
                "-o",
                str(exe),
                str(source),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        pytest.skip("could not build the live-session fixture: %s" % exc)
    return exe


def _run_session(exe: Path) -> str:
    commands = GDB_COMMANDS.format(exe=exe.as_posix()).encode()
    completed = subprocess.run(
        ["gdb", "--interpreter=mi2", "--nx", "--quiet"],
        input=commands,
        capture_output=True,
        timeout=60,
    )
    return completed.stdout.decode(errors="replace")


def _records(raw: str) -> Iterable[Dict[str, Any]]:
    for line in raw.splitlines():
        if not line or line.startswith("(gdb)"):
            continue
        yield parse_response(line)


def _add_location(values: List[Dict[str, Any]], value: Any) -> None:
    if not isinstance(value, dict):
        return
    if "number" in value and "addr" in value:
        values.append(value)
    locations = value.get("locations")
    if isinstance(locations, list):
        for location in locations:
            _add_location(values, location)


def _locations(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    values: List[Dict[str, Any]] = []
    for record in records:
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        if "bkpt" in payload:
            if hasattr(payload, "getall"):
                for value in payload.getall("bkpt"):
                    _add_location(values, value)
            else:
                _add_location(values, payload["bkpt"])
        table = payload.get("BreakpointTable")
        if isinstance(table, dict):
            body = table.get("body")
            if isinstance(body, list):
                for value in body:
                    _add_location(values, value)
    return values


def _stops(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    stops = []
    for record in records:
        payload = record.get("payload")
        if (
            record.get("type") == "notify"
            and record.get("message") == "stopped"
            and isinstance(payload, dict)
            and payload.get("reason") == "breakpoint-hit"
        ):
            stops.append(payload)
    return stops


def _stacks(records: Iterable[Dict[str, Any]]) -> List[GdbMiList]:
    stacks = []
    for record in records:
        payload = record.get("payload")
        if isinstance(payload, dict) and "stack" in payload:
            stack = payload["stack"]
            if isinstance(stack, GdbMiList):
                stacks.append(stack)
    return stacks


def _check_session(raw: str) -> None:
    records = list(_records(raw))
    locations = _locations(records)
    numbers = {location["number"] for location in locations}
    assert {"1.1", "1.2"}.issubset(numbers)

    stops = _stops(records)
    assert len(stops) >= 2
    assert {stop["locno"] for stop in stops[:2]} == {"1", "2"}
    assert len({stop["thread-id"] for stop in stops[:2]}) == 2

    for stop in stops[:2]:
        frame = stop["frame"]
        matched = [
            location
            for location in locations
            if location["addr"] == frame["addr"]
        ]
        assert matched
        assert matched[0]["line"] == frame["line"]
        assert isinstance(frame["args"], GdbMiList)
        assert frame["args"].entries[0][1]["value"] in {"1", "2"}

    stacks = _stacks(records)
    assert len(stacks) >= 2
    for stack in stacks[:2]:
        assert stack.entry_keys[:2] == ["frame", "frame"]
        assert stack.getall("frame")[0]["level"] == "0"


def test_two_live_gdb_sessions() -> None:
    _require_tools()
    build_dir = Path("_pygdbmi_live_test_%d" % os.getpid())
    shutil.rmtree(build_dir, ignore_errors=True)
    build_dir.mkdir()
    try:
        exe = _build_program(build_dir)
        for _ in range(2):
            _check_session(_run_session(exe))
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)
