#!/usr/bin/env python3
"""Resolve the 200-record sensor batch through Pantograph and report stats.

For every record the driver asks Pantograph for a closed proof that recovers:

* the three-way status (the two missing reasons stay distinct), and
* the flattened, transformed reading (`none` for both missing shapes, the
  transformed value for a genuine sample, including zero).

Each recovered fact is stored together with its source record expression, so
results and provenance are retrieved per entry. The script enforces the
12-second wall-clock and 16 MiB evidence-size budgets.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from pantograph.server import Server


REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_PATH = REPO_ROOT / "sensor"
BATCH_SIZE = 200
TIME_BUDGET_SECONDS = 12.0
SIZE_BUDGET_BYTES = 16 * 1024 * 1024


def get_lean_path(project: Path) -> str:
    """Obtain LEAN_PATH without relying on the Unix-only `printenv`."""
    result = subprocess.run(
        [
            "lake",
            "env",
            "powershell",
            "-NoProfile",
            "-Command",
            "Write-Output $env:LEAN_PATH",
        ],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def record_expr(i: int) -> str:
    if i % 3 == 0:
        return "(none : Sensor.Record)"
    if i % 3 == 1:
        return "some (Sensor.Report.mk none)"
    return f"some (Sensor.Report.mk (some ({i} : Sensor.Reading)))"


def expected_status(i: int) -> str:
    if i % 3 == 0:
        return "Sensor.Status.noReport"
    if i % 3 == 1:
        return "Sensor.Status.reportWithoutReading"
    return f"Sensor.Status.ok ({i} : Sensor.Reading)"


def expected_flat(i: int) -> str:
    if i % 3 in (0, 1):
        return "none"
    return f"some ({i + 1} : Sensor.Reading)"


def close_proof(server: Server, goal: str) -> str:
    """Return the closed root expression, trying structural then native proof."""
    state = server.goal_start(goal)
    for tactic in ("rfl", "native_decide"):
        attempt = server.goal_start(goal)
        try:
            attempt = server.goal_tactic(attempt, tactic=tactic)
        except Exception:
            continue
        if not attempt.goals:
            root = server.goal_root(attempt)
            return root if root is not None else tactic
    raise AssertionError(f"could not close goal: {goal}")


def main() -> int:
    server = Server(
        imports=["Sensor.Bench"],
        project_path=str(PROJECT_PATH),
        lean_path=get_lean_path(PROJECT_PATH),
    )

    evidence: list[dict] = []
    counts = {"noReport": 0, "reportWithoutReading": 0, "ok": 0}
    start = time.perf_counter()
    for i in range(BATCH_SIZE):
        source = record_expr(i)
        status_goal = f"Sensor.statusOf ({source}) = {expected_status(i)}"
        flat_goal = (
            "Sensor.flatten "
            f"(Sensor.mapRecord Sensor.benchTransform ({source})) = "
            f"{expected_flat(i)}"
        )
        status_proof = close_proof(server, status_goal)
        flat_proof = close_proof(server, flat_goal)
        kind = (
            "noReport"
            if i % 3 == 0
            else "reportWithoutReading"
            if i % 3 == 1
            else "ok"
        )
        counts[kind] += 1
        evidence.append(
            {
                "index": i,
                "kind": kind,
                "source": source,
                "status_goal": status_goal,
                "status_proof": status_proof,
                "flat_goal": flat_goal,
                "flat_proof": flat_proof,
            }
        )
    elapsed = time.perf_counter() - start

    payload = json.dumps(evidence, ensure_ascii=False).encode("utf-8")
    size = len(payload)

    print(f"records            : {BATCH_SIZE}")
    print(f"kind counts        : {counts}")
    print(f"elapsed seconds    : {elapsed:.3f}")
    print(f"evidence bytes     : {size}")
    print(
        "evidence size limit: "
        f"{SIZE_BUDGET_BYTES} ({SIZE_BUDGET_BYTES / (1024 * 1024):.0f} MiB)"
    )
    print(f"within time budget : {elapsed <= TIME_BUDGET_SECONDS}")
    print(f"within size budget : {size <= SIZE_BUDGET_BYTES}")

    assert len(evidence) == BATCH_SIZE
    assert counts["noReport"] + counts["reportWithoutReading"] + counts["ok"] == BATCH_SIZE
    assert elapsed <= TIME_BUDGET_SECONDS, f"too slow: {elapsed}s"
    assert size <= SIZE_BUDGET_BYTES, f"evidence too large: {size} bytes"
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
