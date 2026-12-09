"""Re-confirm genuinely closed evidence with a real ``lean`` process.

The pure-Python engine decides *which* candidate closes a goal.  The exercise
tool does not simply trust that bookkeeping: a closed result is rendered back
into Lean source and handed to an actual ``lean`` executable.  Only evidence
Lean accepts without diagnostics is reported as confirmed; anything Lean
rejects is surfaced as a rejection instead of being silently kept.

Two entry points cover both ways the tool is driven:

* :meth:`LeanVerifier.confirm` appends an ``inferInstance`` check to a caller
  supplied Lean prelude (the real exercise declarations).
* :meth:`LeanVerifier.confirm_self_contained` builds a minimal class/instance
  skeleton from the goal and the winning candidate, useful for tests that only
  need to prove the confirmation plumbing itself works.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from .engine import GoalKey, ResolvedEvidence


class LeanVerificationError(RuntimeError):
    """Raised when the verifier environment itself cannot be used."""


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of asking Lean to re-check one piece of closed evidence."""

    confirmed: bool
    goal: GoalKey
    lean_source: str
    stdout: str
    stderr: str

    @property
    def rejected(self) -> bool:
        return not self.confirmed


class LeanVerifier:
    """Render closed evidence to Lean and confirm it with ``lean``."""

    def __init__(
        self,
        lean_executable: str | None = None,
        *,
        timeout: float = 60.0,
    ) -> None:
        resolved = lean_executable or shutil.which("lean")
        if not resolved:
            raise LeanVerificationError(
                "no 'lean' executable found on PATH and none was provided"
            )
        if not os.path.isfile(resolved):
            raise LeanVerificationError(
                f"lean executable does not exist: {resolved}"
            )
        self._lean = resolved
        self._timeout = timeout

    def confirm(
        self,
        evidence: ResolvedEvidence,
        *,
        prelude: str,
        workdir: Path | None = None,
    ) -> VerificationResult:
        """Append an ``inferInstance`` assertion to ``prelude`` and run Lean."""
        if evidence.evidence is None:
            raise LeanVerificationError(
                "cannot verify evidence that was never closed: "
                f"{evidence.goal.render()} is {evidence.status.value}"
            )
        assertion = (
            f"#check (inferInstance : {evidence.goal.render()}) "
            f"-- re-confirm {evidence.evidence}"
        )
        source = prelude.rstrip() + "\n\n" + assertion + "\n"
        return self._run_lean(evidence.goal, source, workdir)

    def confirm_self_contained(
        self,
        evidence: ResolvedEvidence,
        *,
        workdir: Path | None = None,
    ) -> VerificationResult:
        """Build a minimal class/instance skeleton and confirm it with Lean."""
        goal = evidence.goal
        if evidence.evidence is None:
            raise LeanVerificationError(
                "cannot verify evidence that was never closed: "
                f"{goal.render()} is {evidence.status.value}"
            )
        indices = " ".join(goal.indices)
        applied = f"{goal.type_name} {indices}".strip()
        source = "\n".join(
            [
                f"class {goal.type_name} (n : Nat) : Type",
                f"instance {evidence.evidence} : {applied} := ⟨⟩",
                f"#check (inferInstance : {applied})",
                "",
            ]
        )
        return self._run_lean(goal, source, workdir)

    def _run_lean(
        self,
        goal: GoalKey,
        source: str,
        workdir: Path | None,
    ) -> VerificationResult:
        if workdir:
            target_dir = Path(workdir)
            target_dir.mkdir(parents=True, exist_ok=True)
            managed = False
        else:
            base = Path(os.environ.get("LEANCLIENT_TMP", Path.cwd() / ".lean_scratch"))
            target_dir = base / f"verify-{uuid.uuid4().hex}"
            target_dir.mkdir(parents=True, exist_ok=True)
            managed = True
        source_file = target_dir / "ExerciseCheck.lean"
        source_file.write_text(source, encoding="utf-8")

        try:
            try:
                completed = subprocess.run(
                    [self._lean, str(source_file)],
                    cwd=str(target_dir),
                    capture_output=True,
                    text=True,
                    timeout=self._timeout,
                    creationflags=getattr(
                        subprocess, "CREATE_NO_WINDOW", 0
                    ),
                )
            except FileNotFoundError as exc:
                raise LeanVerificationError(
                    f"lean executable missing: {self._lean}"
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise LeanVerificationError(
                    f"lean did not finish within {self._timeout}s"
                ) from exc
        finally:
            if managed:
                shutil.rmtree(target_dir, ignore_errors=True)

        diagnostics = completed.stderr + completed.stdout
        confirmed = completed.returncode == 0 and "error" not in diagnostics
        return VerificationResult(
            confirmed=confirmed,
            goal=goal,
            lean_source=source,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
