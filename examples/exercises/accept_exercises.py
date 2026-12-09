#!/usr/bin/env python3
"""
End-to-end acceptance check for position-aware PyPantograph exercises.

Run from the repository root:

    python examples/exercises/accept_exercises.py

The script uses the real Pantograph REPL and the real Lean compiler.  It does
not modify the committed fixture; generated completed sources are written to a
temporary directory.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from pantograph.exercise import ExerciseCollector  # noqa: E402
from pantograph.message import TacticFailure  # noqa: E402
from pantograph.server import Server  # noqa: E402

FIXTURE = Path(__file__).with_name("local_let_exercise.lean")
APPROXIMATION = Path(__file__).with_name("approx_without_local_let.lean")
LEFT_HELPER = "gsb_acceptance_left_helper"
PACKAGE_DIR = REPO_ROOT / "pantograph"


class BlockingReplServer(Server):
    def __init__(self) -> None:
        super().__init__(imports=["Init"], timeout=180, _sync_init=False)
        configured_executable = os.environ.get("PANTOGRAPH_REPL_EXE")
        candidates = (
            [Path(configured_executable)]
            if configured_executable
            else [
                PACKAGE_DIR / "pantograph-repl.exe",
                PACKAGE_DIR / "pantograph-repl",
            ]
        )
        executable = next((path for path in candidates if path.is_file()), None)
        if executable is None:
            raise RuntimeError("Pantograph REPL executable was not found")

        self._blocking_process = subprocess.Popen(
            [str(executable), *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(PACKAGE_DIR),
        )
        ready = self._blocking_process.stdout.readline().strip()
        if ready != "ready.":
            raise RuntimeError(f"Pantograph REPL did not become ready: {ready!r}")

    def call_sync(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert self._blocking_process.stdin is not None
        assert self._blocking_process.stdout is not None
        self._blocking_process.stdin.write(
            command + " " + json.dumps(payload, ensure_ascii=False) + "\n"
        )
        self._blocking_process.stdin.flush()
        line = self._blocking_process.stdout.readline()
        if not line:
            raise RuntimeError("Pantograph REPL closed unexpectedly")
        return json.loads(line)

    async def run_async(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:  # type: ignore[override]
        return self.call_sync(command, payload)

    def _close(self) -> None:
        process = getattr(self, "_blocking_process", None)
        if process is None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def create_server() -> Server:
    try:
        return Server(imports=["Init"], timeout=180)
    except PermissionError:
        return BlockingReplServer()


class WorkspaceTemporaryDirectory:
    def __init__(self, prefix: str = "gsb-", dir: Optional[str] = None) -> None:
        self.path = REPO_ROOT / ".tmp-accept" / f"{prefix}{uuid.uuid4().hex}"
        self.path.mkdir(parents=True, exist_ok=True)

    def __enter__(self) -> str:
        return str(self.path)

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def install_workspace_temporary_directory() -> None:
    temporary_root = REPO_ROOT / ".tmp-accept"
    temporary_root.mkdir(parents=True, exist_ok=True)
    tempfile.TemporaryDirectory = WorkspaceTemporaryDirectory  # type: ignore[assignment]


def _lean_executable() -> str:
    executable = os.environ.get("LEAN_EXE") or shutil.which("lean")
    if not executable:
        raise RuntimeError("`lean` was not found on PATH; set LEAN_EXE")
    return executable


def _run_lean(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_lean_executable(), str(path)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )


def _lean_output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def _variable(exercise: Any, name: str) -> Any:
    for variable in exercise.premises:
        if variable.name == name:
            return variable
    raise AssertionError(f"variable {name!r} not found in {exercise.render()}")


def _compile_restored_lemma() -> dict[str, Any]:
    source = FIXTURE.read_text(encoding="utf-8")
    helper = (
        f"theorem {LEFT_HELPER} : (3 : Nat) = 3 := rfl\n\n"
    )
    restored_source = source.replace("namespace GsbExercise", helper + "namespace GsbExercise", 1)
    restored_source = restored_source.replace("sorry", f"exact {LEFT_HELPER}", 1)

    with tempfile.TemporaryDirectory(prefix="gsb-exercise-restore-") as directory:
        completed = Path(directory) / "local_let_completed.lean"
        completed.write_text(restored_source, encoding="utf-8")
        result = _run_lean(completed)
        if result.returncode != 0:
            raise AssertionError(
                "Restored lemma did not compile:\n"
                f"{_lean_output(result)}"
            )
        return {
            "path": str(completed),
            "returncode": result.returncode,
            "output": _lean_output(result),
        }


def run(server: Optional[Server] = None) -> dict[str, Any]:
    owns_server = server is None
    if server is None:
        server = Server(imports=["Init"], timeout=180)

    report: dict[str, Any] = {}
    try:
        original = _run_lean(FIXTURE)
        if original.returncode != 0:
            raise AssertionError(
                "Original exercise fixture must compile with only sorry warnings:\n"
                f"{_lean_output(original)}"
            )
        report["originalFixtureLeanExit"] = original.returncode

        approximation = _run_lean(APPROXIMATION)
        if approximation.returncode == 0:
            raise AssertionError("The local-let-free approximation must be rejected by Lean")
        approximation_output = _lean_output(approximation)
        if "value\nis not definitionally equal" not in approximation_output:
            raise AssertionError(
                "Approximation failed for an unexpected reason:\n"
                f"{approximation_output}"
            )
        report["approximationLeanExit"] = approximation.returncode

        collector = ExerciseCollector(server)
        catalog = collector.index_file(FIXTURE)
        if len(catalog.locations) != 2:
            raise AssertionError(
                f"Expected two same-display exercise locations, got {len(catalog.locations)}"
            )

        left_location = collector.select(catalog, display_name="exercise", occurrence=0)
        right_location = collector.select(catalog, display_name="exercise", occurrence=1)
        if left_location.qualified_name != "GsbExercise.LeftBranch.exercise":
            raise AssertionError(f"Unexpected left identity: {left_location.qualified_name}")
        if right_location.qualified_name != "GsbExercise.RightBranch.exercise":
            raise AssertionError(f"Unexpected right identity: {right_location.qualified_name}")
        if left_location.span.start_byte >= right_location.span.start_byte:
            raise AssertionError("Locations must retain distinct source ranges")

        left = collector.collect(catalog, left_location)
        right = collector.collect(catalog, right_location)

        left_value = _variable(left, "value")
        right_value = _variable(right, "value")
        if left.target != "value = 3" or left_value.v != "3":
            raise AssertionError(f"Left context lost its local let: {left.render()}")
        if right.target != "value = 7" or right_value.v != "7":
            raise AssertionError(f"Right context lost its local let: {right.render()}")
        if "value : Nat := 3" not in (left_location.goal_before or ""):
            raise AssertionError("Collected left premises do not match real Lean goalBefore")
        if "value : Nat := 7" not in (right_location.goal_before or ""):
            raise AssertionError("Collected right premises do not match real Lean goalBefore")
        if any(variable.name == "value" and variable.v == "7" for variable in left.premises):
            raise AssertionError("Left exercise contains the right branch local value")
        if any(variable.name == "value" and variable.v == "3" for variable in right.premises):
            raise AssertionError("Right exercise contains the left branch local value")

        left_finished = server.goal_tactic(left.state, "rfl")
        if not left_finished.is_solved:
            raise AssertionError("The original left local-let equality should close by rfl")
        left_root = server.goal_root(left_finished)
        if not left_root or "Eq.refl" not in left_root or "value := 3" not in left_root:
            raise AssertionError(f"Unexpected direct proof root: {left_root!r}")

        right_finished = server.goal_tactic(right.state, "rfl")
        if not right_finished.is_solved:
            raise AssertionError("The right local-let equality should close by rfl")

        # A declaration added to the REPL environment is visible to goals
        # collected afterwards because each Pantograph goal state captures its
        # elaboration environment.  Re-collect the selected location after the
        # small helper has been loaded, then finish through that lemma.
        server.env_add(
            name=LEFT_HELPER,
            levels=[],
            t="(3 : Nat) = 3",
            v="rfl",
            is_theorem=True,
        )
        left_with_helper = collector.collect(catalog, left_location)
        helper_finished = server.goal_tactic(
            left_with_helper.state, f"exact {LEFT_HELPER}"
        )
        if not helper_finished.is_solved:
            raise AssertionError("The loaded small lemma did not close the left exercise")
        helper_root = server.goal_root(helper_finished)
        if not helper_root or LEFT_HELPER not in helper_root:
            raise AssertionError(f"Unexpected helper proof root: {helper_root!r}")
        report["leftDirectProof"] = left_root
        report["leftHelperProof"] = helper_root

        with tempfile.TemporaryDirectory(prefix="gsb-exercise-dynamic-") as directory:
            dynamic_root = Path(directory)
            changed_left = dynamic_root / "changed_left.lean"
            changed_right = dynamic_root / "changed_right.lean"
            source = FIXTURE.read_text(encoding="utf-8")
            changed_left.write_text(
                source.replace("let value : Nat := 3", "let value : Nat := 4", 1),
                encoding="utf-8",
            )
            changed_right.write_text(
                source.replace("let value : Nat := 7", "let value : Nat := 8", 1),
                encoding="utf-8",
            )

            dynamic_left = collector.collect_one(
                file_name=changed_left,
                display_name="exercise",
                occurrence=0,
            )
            dynamic_right = collector.collect_one(
                file_name=changed_right,
                display_name="exercise",
                occurrence=1,
            )
            if _variable(dynamic_left, "value").v != "4":
                raise AssertionError("Changed left local value was not observed")
            if _variable(dynamic_right, "value").v != "8":
                raise AssertionError("Changed right local value was not observed")

            try:
                server.goal_tactic(dynamic_left.state, "rfl")
            except TacticFailure:
                pass
            else:
                raise AssertionError(
                    "Changing `value` to 4 while the target remains `value = 3` "
                    "must make `rfl` fail in the real kernel"
                )

        report["left"] = left.evidence()
        report["right"] = right.evidence()
        report["restoredCompile"] = _compile_restored_lemma()
        report["dynamicValues"] = {"left": "4", "right": "8"}
        return report
    finally:
        if owns_server:
            server._close()


def main() -> int:
    install_workspace_temporary_directory()
    server = create_server()
    try:
        report = run(server)
    finally:
        server._close()
    printable = {
        key: value
        for key, value in report.items()
        if key not in {"left", "right"}
    }
    printable["leftTarget"] = report["left"]["target"]
    printable["leftPremises"] = report["left"]["premises"]
    printable["rightTarget"] = report["right"]["target"]
    printable["rightPremises"] = report["right"]["premises"]
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    print("ACCEPTANCE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
