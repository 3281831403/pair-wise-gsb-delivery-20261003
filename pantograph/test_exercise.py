from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

from pantograph.exercise import ExerciseCollector, ExerciseError, scan_sorry_holes
from pantograph.message import TacticFailure
from pantograph.server import Server


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = REPO_ROOT / "examples" / "exercises" / "local_let_exercise.lean"
ACCEPTANCE = REPO_ROOT / "examples" / "exercises" / "accept_exercises.py"


def _load_acceptance_module():
    spec = importlib.util.spec_from_file_location("gsb_accept_exercises", ACCEPTANCE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


accept_exercises = _load_acceptance_module()


class SyncReplServer(Server):
    """Synchronous subprocess backend used by tests in restricted Windows shells."""

    def __init__(self, executable: Path) -> None:
        super().__init__(imports=["Init"], timeout=180, _sync_init=False)
        self._sync_proc = subprocess.Popen(
            [str(executable), *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(Path(__file__).parent),
        )
        ready = self._sync_proc.stdout.readline().strip()
        if ready != "ready.":
            stderr = self._sync_proc.stderr.read() if self._sync_proc.stderr else ""
            raise RuntimeError(f"Pantograph REPL did not become ready: {ready!r}\n{stderr}")

    def call_sync(self, command: str, payload: dict) -> dict:
        assert self._sync_proc.stdin is not None
        assert self._sync_proc.stdout is not None
        self._sync_proc.stdin.write(command + " " + json.dumps(payload, ensure_ascii=False) + "\n")
        self._sync_proc.stdin.flush()
        line = self._sync_proc.stdout.readline()
        if not line:
            stderr = self._sync_proc.stderr.read() if self._sync_proc.stderr else ""
            raise RuntimeError(f"Pantograph REPL closed unexpectedly: {stderr}")
        return json.loads(line)

    async def run_async(self, command: str, payload: dict) -> dict:  # type: ignore[override]
        return self.call_sync(command, payload)

    def _close(self) -> None:
        process = getattr(self, "_sync_proc", None)
        if process is None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def _repl_executable() -> Path | None:
    configured = os.environ.get("PANTOGRAPH_REPL_EXE")
    if configured and Path(configured).is_file():
        return Path(configured)
    package_dir = Path(__file__).parent
    for name in ("pantograph-repl.exe", "pantograph-repl"):
        candidate = package_dir / name
        if candidate.is_file():
            return candidate
    return None


@pytest.fixture(scope="module")
def repl_server():
    if shutil.which("lean") is None:
        pytest.skip("Lean toolchain is required for Pantograph exercise integration tests")
    executable = _repl_executable()
    if executable is None:
        pytest.skip("Pantograph REPL binary is not built; set PANTOGRAPH_REPL_EXE")
    server = SyncReplServer(executable)
    try:
        yield server
    finally:
        server._close()


class RepositoryTemporaryDirectory:
    def __init__(self, prefix: str | None = None, dir: str | None = None) -> None:
        self.path = REPO_ROOT / ".pytest-tmp" / f"{prefix or 'tmp'}{uuid.uuid4().hex}"
        self.path.mkdir(parents=True, exist_ok=True)

    def __enter__(self) -> str:
        return str(self.path)

    def __exit__(self, exc_type, exc, traceback) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def test_scan_sorry_holes_ignores_comments_and_strings():
    source = '''
-- sorry in a line comment
/- sorry in a block comment -/
theorem example : True := by
  -- another sorry comment
  exact sorry
  let message := "sorry in a string"
  trivial
'''
    holes = scan_sorry_holes(source)
    assert len(holes) == 1
    assert holes[0].line == 6
    assert holes[0].column == 9
    assert source[holes[0].start:holes[0].end] == "sorry"


def test_selector_and_isolated_context_keep_branch_scope():
    source = FIXTURE.read_text(encoding="utf-8")
    collector = ExerciseCollector(server=None)  # type: ignore[arg-type]
    catalog = collector._build_catalog(source, str(FIXTURE), ())

    assert [location.display_name for location in catalog.locations] == ["exercise", "exercise"]
    left = collector.select(catalog, display_name="exercise", occurrence=0)
    right = collector.select(catalog, display_name="exercise", occurrence=1)

    assert left.qualified_name == "GsbExercise.LeftBranch.exercise"
    assert right.qualified_name == "GsbExercise.RightBranch.exercise"
    assert left.span.start.line == 33 and left.span.start.column == 5
    assert right.span.start.line == 44 and right.span.start.column == 5

    left_source = collector._isolated_source(catalog, left)
    right_source = collector._isolated_source(catalog, right)
    assert "let value : Nat := 3" in left_source
    assert "namespace LeftBranch" in left_source
    assert "namespace RightBranch" not in left_source
    assert "gsb_unrelated_00" not in left_source
    assert "let value : Nat := 7" not in left_source

    assert "let value : Nat := 7" in right_source
    assert "namespace RightBranch" in right_source
    assert "namespace LeftBranch" not in right_source
    assert "gsb_unrelated_00" not in right_source
    assert "let value : Nat := 3" not in right_source

    with pytest.raises(ExerciseError):
        collector.select(catalog, display_name="exercise", occurrence=2)
    with pytest.raises(ExerciseError):
        collector.select(catalog, qualified_name="Missing.exercise")


def test_position_selector_matches_each_duplicate_display_site():
    source = FIXTURE.read_text(encoding="utf-8")
    collector = ExerciseCollector(server=None)  # type: ignore[arg-type]
    catalog = collector._build_catalog(source, str(FIXTURE), ())
    left = collector.select(catalog, position=catalog.locations[0].span.start)
    right = collector.select(catalog, position=catalog.locations[1].span.start)
    assert left.index == 0 and right.index == 1
    assert left.qualified_name != right.qualified_name


def test_legacy_file_view_still_returns_real_invocations(repl_server, monkeypatch):
    monkeypatch.setattr(tempfile, "TemporaryDirectory", RepositoryTemporaryDirectory)

    units = repl_server.tactic_invocations(FIXTURE)
    sorry_invocations = [
        invocation
        for unit in units
        for invocation in (unit.invocations or [])
        if invocation.tactic.strip() == "sorry"
    ]

    assert len(sorry_invocations) == 2
    assert "value : Nat := 3" in sorry_invocations[0].before
    assert "value = 3" in sorry_invocations[0].before
    assert "value : Nat := 7" in sorry_invocations[1].before
    assert "value = 7" in sorry_invocations[1].before


def test_large_external_file_keeps_unrelated_lemmas_out_of_selected_goal(
    repl_server, monkeypatch
):
    monkeypatch.setattr(tempfile, "TemporaryDirectory", RepositoryTemporaryDirectory)
    source = FIXTURE.read_text(encoding="utf-8")
    branch_source = source[source.index("namespace GsbExercise"):]
    unrelated = [
        f"theorem gsb_large_unrelated_{index:03d} : ({index} : Nat) = {index} := rfl"
        for index in range(200)
    ]
    with RepositoryTemporaryDirectory(prefix="large-exercise-") as directory:
        large_fixture = Path(directory) / "large_exercise.lean"
        large_fixture.write_text(
            "\n".join(unrelated) + "\n\n" + branch_source,
            encoding="utf-8",
        )

        collector = ExerciseCollector(repl_server)
        catalog = collector.index_file(large_fixture)
        assert len(catalog.locations) == 2

        left = collector.collect(catalog, catalog.locations[0])
        right = collector.collect(catalog, catalog.locations[1])

        assert left.target == "value = 3"
        assert right.target == "value = 7"
        assert any(variable.name == "value" and variable.v == "3" for variable in left.premises)
        assert any(variable.name == "value" and variable.v == "7" for variable in right.premises)
        assert "gsb_large_unrelated_000" not in left.isolated_source
        assert "gsb_large_unrelated_199" not in left.isolated_source
        assert "gsb_large_unrelated_000" not in right.isolated_source
        assert "gsb_large_unrelated_199" not in right.isolated_source


def test_collect_one_can_skip_whole_file_invocation_scan(repl_server, monkeypatch):
    source = FIXTURE.read_text(encoding="utf-8")

    def forbidden_file_view(*args, **kwargs):
        raise AssertionError("selecting one item should not require the whole-file invocation scan")

    monkeypatch.setattr(repl_server, "tactic_invocations", forbidden_file_view)
    exercise = ExerciseCollector(repl_server).collect_one(
        source=source,
        file_name=str(FIXTURE),
        display_name="exercise",
        occurrence=0,
        with_invocations=False,
    )

    assert exercise.location.goal_before is None
    assert exercise.target == "value = 3"
    assert any(
        variable.name == "value" and variable.v == "3"
        for variable in exercise.premises
    )
    finished = repl_server.goal_tactic(exercise.state, "rfl")
    assert finished.is_solved


def test_repeated_same_display_selector_observes_in_place_let_change(repl_server):
    source = FIXTURE.read_text(encoding="utf-8")
    with RepositoryTemporaryDirectory(prefix="dynamic-let-") as directory:
        fixture_path = Path(directory) / "dynamic_local_let.lean"
        fixture_path.write_text(source, encoding="utf-8")
        collector = ExerciseCollector(repl_server)

        first = collector.collect_one(
            file_name=fixture_path,
            display_name="exercise",
            occurrence=0,
            with_invocations=False,
        )
        assert first.target == "value = 3"
        assert first.premises[0].v == "3"

        fixture_path.write_text(
            source.replace("let value : Nat := 3", "let value : Nat := 4", 1),
            encoding="utf-8",
        )
        changed = collector.collect_one(
            file_name=fixture_path,
            display_name="exercise",
            occurrence=0,
            with_invocations=False,
        )
        assert changed.target == "value = 3"
        assert changed.premises[0].v == "4"
        with pytest.raises(TacticFailure):
            repl_server.goal_tactic(changed.state, "rfl")

        right = collector.collect_one(
            file_name=fixture_path,
            display_name="exercise",
            occurrence=1,
            with_invocations=False,
        )
        assert right.target == "value = 7"
        assert right.premises[0].v == "7"


def test_exercise_acceptance_end_to_end(repl_server, monkeypatch):
    monkeypatch.setattr(accept_exercises.tempfile, "TemporaryDirectory", RepositoryTemporaryDirectory)
    report = accept_exercises.run(repl_server)

    assert report["originalFixtureLeanExit"] == 0
    assert report["approximationLeanExit"] != 0
    assert report["left"]["target"] == "value = 3"
    assert report["right"]["target"] == "value = 7"
    assert report["left"]["premises"][0]["name"] == "value"
    assert report["left"]["premises"][0]["value"] == "3"
    assert report["right"]["premises"][0]["value"] == "7"
    assert "value := 3" in report["leftDirectProof"]
    assert "gsb_acceptance_left_helper" in report["leftHelperProof"]
    assert report["restoredCompile"]["returncode"] == 0
    assert report["dynamicValues"] == {"left": "4", "right": "8"}
