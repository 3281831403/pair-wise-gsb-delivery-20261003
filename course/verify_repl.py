#!/usr/bin/env python3
"""Verify the concatenated-record Lean course through fresh Lean REPL sessions."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

logging.getLogger("lean_interact").setLevel(logging.ERROR)

from lean_interact import (  # noqa: E402
    Command,
    FileCommand,
    LeanREPLConfig,
    LeanServer,
)
from lean_interact.interface import CommandResponse, LeanError

ROOT = Path(__file__).resolve().parents[1]
COURSE_DIR = ROOT / "course"
SOURCE = COURSE_DIR / "ConcatenatedRecords.lean"
BENCHMARK = COURSE_DIR / "Benchmark.lean"

DEFAULT_REPL_DIR = Path(
    r"E:\GSB\lowlevel-formal-20261209\tools\lean-interact-repl"
)
DEFAULT_LAKE = Path(
    r"E:\GSB\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lake.exe"
)

TWENTY_RECORDS_QUERY = r"""
open CourseRecords

def replLeft (k : Nat) : Segment Nat 2 :=
  Segment.ofList [k % 10, 7]

def replRight (k : Nat) : Segment Nat 2 :=
  Segment.ofList [7, (k + 1) % 10]

def replFailures : Nat :=
  ((List.range 200).filter fun k =>
    let expected0 := Classification.left 0 (k % 10)
    let expected1 := Classification.left 1 7
    let expected2 := Classification.right 0 7
    let expected3 := Classification.right 1 ((k + 1) % 10)
    let expected4 := Classification.outOfBounds 4 4
    let actual0 := classify (replLeft k) (replRight k) 0
    let actual1 := classify (replLeft k) (replRight k) 1
    let actual2 := classify (replLeft k) (replRight k) 2
    let actual3 := classify (replLeft k) (replRight k) 3
    let actual4 := classify (replLeft k) (replRight k) 4
    !(actual0 == expected0 && actual1 == expected1 &&
        actual2 == expected2 && actual3 == expected3 &&
        actual4 == expected4)).length

#guard replFailures == 0
"""

BAD_CANDIDATE_QUERY = """
open CourseRecords
def badReplCandidate : Segment Nat 2 := Segment.ofList [1, 2, 3]
"""

RECOVERY_QUERY = r"""
open CourseRecords
#guard firstReceipt.segment.values == [1, 2]
#check classify emptyLeft twoValues 0
"""

FRESH_SESSION_QUERY = r"""
open CourseRecords
#guard classify emptyLeft twoValues 0 == Classification.right 0 10
#guard classify emptyLeft twoValues 1 == Classification.right 1 20
#guard classify twoValues emptyLeft 0 == Classification.left 0 10
#guard classify twoValues emptyLeft 1 == Classification.left 1 20
#guard classify equalJunctionLeft equalJunctionRight 0 == Classification.left 0 7
#guard classify equalJunctionLeft equalJunctionRight 1 == Classification.right 0 7
#guard classify equalJunctionLeft equalJunctionRight 2 == Classification.outOfBounds 2 2
#guard (readConcat equalJunctionLeft equalJunctionRight 2).isReadable == false
"""


def repl_paths() -> tuple[Path, Path]:
    repl_dir = Path(os.environ.get("COURSE_REPL_DIR", DEFAULT_REPL_DIR))
    lake_path = Path(os.environ.get("COURSE_LAKE", DEFAULT_LAKE))
    if not repl_dir.is_dir():
        raise RuntimeError(f"REPL directory not found: {repl_dir}")
    if not lake_path.is_file():
        raise RuntimeError(f"Lake executable not found: {lake_path}")
    return repl_dir, lake_path


def response_ok(result: object) -> tuple[bool, list[str]]:
    if isinstance(result, LeanError):
        return False, [result.message]
    if isinstance(result, CommandResponse):
        errors = [message.data for message in result.get_errors()]
        valid = result.lean_code_is_valid(allow_sorry=False)
        return valid, errors
    return False, [f"unexpected response: {result!r}"]


def run(server: LeanServer, cmd: str, timeout: float = 120.0) -> CommandResponse | LeanError:
    return server.run(Command(cmd=cmd), timeout=timeout)


def main() -> int:
    started = time.perf_counter()
    source_text = SOURCE.read_text(encoding="utf-8")
    repl_dir, lake_path = repl_paths()
    config = LeanREPLConfig(
        local_repl_path=str(repl_dir),
        build_repl=False,
        lake_path=str(lake_path),
        verbose=False,
    )

    report: dict[str, object] = {
        "source": str(SOURCE.relative_to(ROOT)),
        "benchmark": str(BENCHMARK.relative_to(ROOT)),
        "course_bytes": sum(path.stat().st_size for path in COURSE_DIR.rglob("*") if path.is_file()),
        "limits": {"course_dir_max_bytes": 16 * 1024 * 1024, "records": 200, "query_timeout_s": 12},
    }

    with LeanServer(config) as first_server:
        session_started = time.perf_counter()
        loaded = first_server.run(
            Command(cmd=source_text, declarations=True), timeout=120.0
        )
        load_seconds = time.perf_counter() - session_started
        ok, errors = response_ok(loaded)
        report["session_1_load_seconds"] = round(load_seconds, 3)
        if not ok:
            report["session_1_load_errors"] = errors
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1
        assert isinstance(loaded, CommandResponse)
        env_id = loaded.env
        report["public_declarations"] = [
            declaration.full_name
            for declaration in loaded.declarations
            if declaration.full_name.startswith("CourseRecords.")
        ]

        benchmark_started = time.perf_counter()
        benchmark_result = first_server.run(
            Command(cmd=TWENTY_RECORDS_QUERY, env=env_id), timeout=30.0
        )
        benchmark_seconds = time.perf_counter() - benchmark_started
        ok, errors = response_ok(benchmark_result)
        report["session_1_200_records_seconds"] = round(benchmark_seconds, 3)
        if not ok:
            report["session_1_200_errors"] = errors
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1

        bad_result = first_server.run(
            Command(cmd=BAD_CANDIDATE_QUERY, env=env_id), timeout=30.0
        )
        bad_ok, bad_errors = response_ok(bad_result)
        report["local_bad_candidate_rejected"] = not bad_ok
        report["local_bad_candidate_boundary"] = bad_errors
        if bad_ok:
            report["error"] = "the intentionally invalid candidate was accepted"
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1

        recovery_result = first_server.run(
            Command(cmd=RECOVERY_QUERY, env=env_id), timeout=30.0
        )
        recovery_ok, recovery_errors = response_ok(recovery_result)
        report["existing_evidence_after_local_failure"] = recovery_ok
        if not recovery_ok:
            report["recovery_errors"] = recovery_errors
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1

    with LeanServer(config) as second_server:
        fresh_started = time.perf_counter()
        fresh_load = second_server.run(
            FileCommand(path=str(SOURCE)), timeout=120.0
        )
        fresh_load_seconds = time.perf_counter() - fresh_started
        ok, errors = response_ok(fresh_load)
        report["session_2_file_load_seconds"] = round(fresh_load_seconds, 3)
        if not ok:
            report["session_2_load_errors"] = errors
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1
        assert isinstance(fresh_load, CommandResponse)

        targets_started = time.perf_counter()
        targets_result = second_server.run(
            Command(cmd=FRESH_SESSION_QUERY, env=fresh_load.env), timeout=30.0
        )
        targets_seconds = time.perf_counter() - targets_started
        ok, errors = response_ok(targets_result)
        report["session_2_segment_targets_seconds"] = round(targets_seconds, 3)
        if not ok:
            report["session_2_target_errors"] = errors
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1

    report["total_wall_seconds"] = round(time.perf_counter() - started, 3)
    report["status"] = "passed"
    if report["course_bytes"] > 16 * 1024 * 1024:
        report["status"] = "failed"
        report["error"] = "course directory exceeds 16 MiB"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    if benchmark_seconds >= 12.0:
        report["status"] = "failed"
        report["error"] = "200-record REPL check reached the 12-second limit"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
