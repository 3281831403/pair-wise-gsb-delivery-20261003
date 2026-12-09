"""Pantograph-backed verification bridge.

One long-lived Pantograph REPL session verifies every group with explicit
``goal.start`` / ``goal.tactic("decide")`` rounds. Each result is returned to
the Python caller together with the originating ``group_id``; the bridge never
shares mutable result state between groups.

The generated Lean source is additionally fed through the same REPL's
``frontend.process`` command so the named declarations and the short consumer
theorems are compiled by the Lean kernel in the session.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .dataset import Group, lean_list
from .oracle import ACCEPTED, Verdict

REPO_ROOT = Path(__file__).resolve().parent.parent
GSB_ENV_PATH = REPO_ROOT / ".gsb-environment.json"


class BridgeError(RuntimeError):
    """Raised when one instance cannot be completed/verified."""


@dataclass(frozen=True)
class PointProof:
    value: int
    count_a: int
    count_b: int
    verified: bool = True


@dataclass
class GroupProof:
    group_id: str
    arrangement_prop: str
    arrangement_verified: bool
    root_proof: str | None
    points: list[PointProof] = field(default_factory=list)
    elapsed_s: float = 0.0


@dataclass
class FrontendReport:
    unit_count: int
    error_count: int
    errors: list[dict[str, Any]]
    raw: dict[str, Any]


def arrangement_proposition(group: Group, verdict: Verdict) -> str:
    left = lean_list(group.a)
    right = lean_list(group.b)
    if verdict.status == ACCEPTED:
        return f"List.Perm {left} {right}"
    return f"¬ List.Perm {left} {right}"


def find_lean() -> str | None:
    """Locate a Lean 4.33 toolchain binary, preferring PATH and GSB config."""
    env_lean = os.environ.get("REARRANGE_LAB_LEAN")
    if env_lean and Path(env_lean).is_file():
        return env_lean
    on_path = shutil.which("lean")
    if on_path:
        return on_path
    if GSB_ENV_PATH.is_file():
        try:
            config = json.loads(GSB_ENV_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            config = {}
        root = Path(config.get("toolchain_root", ""))
        candidates = [
            root / "lean" / "lean-4.33.1-windows" / "bin" / "lean.exe",
            root / "lean" / "lean-4.33.1-windows" / "bin" / "lean",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return None


def compile_lean_file(path: str | Path, timeout: int = 120) -> tuple[bool, str]:
    """Compile a Lean file in a fresh process; returns ``(ok, output)``."""
    lean = find_lean()
    if lean is None:
        return False, "lean executable not found on PATH or in .gsb-environment.json"
    try:
        completed = subprocess.run(
            [lean, str(path)],
            cwd=str(Path(path).parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        return False, f"lean compile timed out after {timeout}s: {exc}"
    output = (completed.stdout or "") + (completed.stderr or "")
    return completed.returncode == 0, output


class PantographVerifier:
    """Owns one Pantograph REPL subprocess for a batch or consumer session."""

    def __init__(self, timeout: int = 120):
        from pantograph.server import Server
        from pantograph.message import Severity  # noqa: F401 (import guard)

        self.started_at = time.perf_counter()
        self._server_cls = Server
        self.server = Server(imports=["Init"], timeout=timeout, buffer_limit=4_000_000)

    def close(self) -> None:
        server = getattr(self, "server", None)
        if server is not None:
            try:
                server._close()  # noqa: SLF001
            except Exception:
                pass

    def gc(self) -> None:
        try:
            self.server.gc()
        except Exception:
            pass

    def verify_group(self, group: Group, verdict: Verdict,
                      root_check: bool = False,
                      verify_points: bool = True) -> GroupProof:
        started = time.perf_counter()
        proposition = arrangement_proposition(group, verdict)

        state = self.server.goal_start(proposition)
        after = self.server.goal_tactic(state, tactic="decide")
        if after.goals:
            raise BridgeError(
                f"{group.group_id}: arrangement goal remained open: "
                + "; ".join(str(goal) for goal in after.goals)
            )

        root_proof: str | None = None
        if root_check:
            try:
                root = self.server.goal_root(after)
                if isinstance(root, str):
                    root_proof = root
            except Exception as exc:  # noqa: BLE001 - root failure fails the instance
                raise BridgeError(
                    f"{group.group_id}: completed proof failed root/sorry check: {exc}"
                ) from exc

        point_proofs: list[PointProof] = []
        if verify_points and verdict.points:
            point_conjuncts = [
                "("
                f"List.count {point.value} {lean_list(group.a)} = "
                f"{point.count_a} ∧ "
                f"List.count {point.value} {lean_list(group.b)} = "
                f"{point.count_b}"
                ")"
                for point in verdict.points
            ]
            point_prop = "(" + " ∧ ".join(point_conjuncts) + ")"
            point_state = self.server.goal_start(point_prop)
            point_after = self.server.goal_tactic(point_state, tactic="decide")
            if point_after.goals:
                raise BridgeError(
                    f"{group.group_id}: multiplicity point bundle remained open"
                )
            point_proofs = [
                PointProof(point.value, point.count_a, point.count_b, True)
                for point in verdict.points
            ]

        return GroupProof(
            group_id=group.group_id,
            arrangement_prop=proposition,
            arrangement_verified=True,
            root_proof=root_proof,
            points=point_proofs,
            elapsed_s=time.perf_counter() - started,
        )

    def process_source(self, source: str) -> FrontendReport:
        from pantograph.data import CompilationUnit
        from pantograph.message import Severity

        repl_source = source
        if repl_source.lstrip().startswith("import Init"):
            lines = repl_source.splitlines(keepends=True)
            if lines and lines[0].strip() == "import Init":
                repl_source = "".join(lines[1:]).lstrip("\n")

        result = self.server.run(
            "frontend.process",
            {
                "file": repl_source,
                "readHeader": False,
                "inheritEnv": True,
                "newConstants": False,
            },
        )
        if "error" in result:
            raise BridgeError(f"frontend.process returned error: {result['error']}")

        units = [CompilationUnit.parse(payload) for payload in result.get("units", [])]
        errors: list[dict[str, Any]] = []
        for unit in units:
            for message in unit.messages:
                if message.severity == Severity.ERROR:
                    errors.append(
                        {
                            "boundary": [unit.i_begin, unit.i_end],
                            "message": str(message),
                        }
                    )
        return FrontendReport(
            unit_count=len(units),
            error_count=len(errors),
            errors=errors[:50],
            raw={"unit_count": len(units)},
        )

    def check_count_equality(self, left: list[int], right: list[int],
                             target: int) -> dict[str, Any]:
        proposition = (
            f"List.count {target} {lean_list(left)} = "
            f"List.count {target} {lean_list(right)}"
        )
        state = self.server.goal_start(proposition)
        after = self.server.goal_tactic(state, tactic="decide")
        verified = not after.goals
        root_proof = None
        if verified:
            try:
                root = self.server.goal_root(after)
                root_proof = root if isinstance(root, str) else None
            except Exception:
                verified = False
        return {
            "proposition": proposition,
            "verified": verified,
            "root_proof": (root_proof or "")[:800],
        }
