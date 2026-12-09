"""Optional Lean 4 checking for confirmed segmented-last-event results."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable, TypeVar

from .model import ConfirmedLast, LastEvent, Segment

T = TypeVar("T")

FORMAL_DIR = Path(__file__).resolve().parents[1] / "formal"
FORMAL_MODULE = FORMAL_DIR / "LastEvent.lean"


class LeanVerificationError(RuntimeError):
    """Raised when Lean verification cannot be executed or fails."""


@dataclass(frozen=True, slots=True)
class LeanCheckResult:
    """Outcome of running Lean on a module or generated claim."""

    ok: bool
    executable: str | None
    declaration: str
    command: tuple[str, ...]
    stdout: str
    stderr: str
    returncode: int | None
    skipped: bool = False


def find_lean_executable() -> str | None:
    """Find a Lean executable from the environment, PATH, or bundled toolchains."""
    configured = os.environ.get("LEAN") or os.environ.get("LEAN_EXECUTABLE")
    if configured:
        path = Path(configured)
        if path.is_file():
            return str(path)

    on_path = shutil.which("lean")
    if on_path:
        return on_path

    roots: list[Path] = []
    for variable in ("LEAN_TOOLCHAIN_ROOT", "GSB_LEAN_ROOT"):
        value = os.environ.get(variable)
        if value:
            roots.append(Path(value))
    roots.extend(
        [
            Path("E:/GSB/lowlevel-formal-20261209/tools/lean"),
            Path("F:/GSB/batches/lowlevel-formal-20261209/tools/lean"),
            Path.home() / ".elan" / "bin",
            Path.home() / ".cache" / "codex-runtimes",
        ]
    )

    candidate_names = ("lean.exe", "lean")
    for root in roots:
        try:
            if root.is_file() and root.name in candidate_names:
                return str(root)
            candidates = [root / name for name in candidate_names]
            candidates.extend(root.glob("lean-*/bin/lean.exe"))
            candidates.extend(root.glob("lean-*/bin/lean"))
            candidates.extend(root.glob("**/bin/lean.exe"))
            candidates.extend(root.glob("**/bin/lean"))
        except OSError:
            continue
        for candidate in candidates:
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
    return None


def _run_lean(
    command: list[str],
    *,
    input_text: str | None = None,
    cwd: Path | None = None,
    timeout: float = 180.0,
    lean_path: str | None = None,
) -> LeanCheckResult:
    executable = command[0] if command else find_lean_executable()
    declaration = input_text or " ".join(command)
    env = os.environ.copy()
    if lean_path:
        existing = env.get("LEAN_PATH")
        env["LEAN_PATH"] = lean_path + (os.pathsep + existing if existing else "")
    try:
        completed = subprocess.run(
            command,
            input=input_text,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise LeanVerificationError(f"Lean check timed out after {timeout:g}s") from exc
    except OSError as exc:
        raise LeanVerificationError(f"could not start Lean: {exc}") from exc

    return LeanCheckResult(
        ok=completed.returncode == 0,
        executable=executable,
        declaration=declaration,
        command=tuple(command),
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
        returncode=completed.returncode,
    )


def check_formal_module(
    *,
    lean_executable: str | None = None,
    timeout: float = 180.0,
) -> LeanCheckResult:
    """Type-check the reusable Lean model and its narrative theorems."""
    if not FORMAL_MODULE.is_file():
        raise LeanVerificationError(f"formal Lean module is missing: {FORMAL_MODULE}")
    executable = lean_executable or find_lean_executable()
    if executable is None:
        return LeanCheckResult(
            ok=False,
            executable=None,
            declaration=f"lean {FORMAL_MODULE}",
            command=(),
            stdout="",
            stderr="Lean executable was not found",
            returncode=None,
            skipped=True,
        )

    olean_output = FORMAL_DIR / "LastEvent.olean"
    command = [
        executable,
        "-q",
        "-o",
        str(olean_output),
        str(FORMAL_MODULE),
    ]
    result = _run_lean(command, cwd=FORMAL_DIR, timeout=timeout)
    if not result.ok:
        raise LeanVerificationError(
            "LastEvent.lean failed: " + (result.stderr or result.stdout)
        )
    return result


def _lean_scalar(value: Any) -> tuple[str, str] | None:
    if isinstance(value, bool):
        return ("true" if value else "false", "Bool")
    if isinstance(value, int):
        if value >= 0:
            return str(value), "Nat"
        return str(value), "Int"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False), "String"
    return None


def _segment_events(segment: Segment[Any] | Iterable[Any]) -> list[Any]:
    if isinstance(segment, Segment):
        return list(segment.events)
    return list(segment)


def render_replay_claim(
    segments: Iterable[Segment[Any] | Iterable[Any]],
    result: LastEvent[Any] | ConfirmedLast[Any],
) -> str | None:
    """Render a concrete Lean claim for scalar payloads.

    Returns ``None`` when a payload type has no direct decidable Lean literal.
    The generic theorem in ``formal/LastEvent.lean`` remains usable for such
    payloads.
    """
    confirmed = result.result if isinstance(result, ConfirmedLast) else result
    materialized_segments = [_segment_events(segment) for segment in segments]

    lean_type: str | None = None
    if confirmed.has_event and confirmed.value is not None:
        scalar = _lean_scalar(confirmed.value)
        if scalar is None:
            return None
        lean_type = scalar[1]
    else:
        lean_type = "Nat"

    rendered_segments: list[str] = []
    for events in materialized_segments:
        if not events:
            rendered_segments.append(f"([] : List {lean_type})")
            continue
        literals: list[str] = []
        for event in events:
            scalar = _lean_scalar(event)
            if scalar is None or scalar[1] != lean_type:
                return None
            literals.append(scalar[0])
        rendered_segments.append("[" + ", ".join(literals) + "]")

    segments_literal = "[" + ", ".join(rendered_segments) + "]"
    segments_expr = f"({segments_literal} : List (List {lean_type}))"
    claim_id = confirmed.batch_id or f"result-{confirmed.event_count}-{confirmed.segment_count}"
    safe_id = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in str(claim_id))

    if confirmed.is_empty:
        expected_presence = "Presence.empty"
        expected_value = f"(none : Option {lean_type})"
        provenance = "True"
    else:
        value_literal = _lean_scalar(confirmed.value)
        if value_literal is None or value_literal[1] != lean_type:
            return None
        expected_presence = "Presence.found"
        expected_value = f"(some {value_literal[0]} : Option {lean_type})"
        segment_index = confirmed.segment_index if confirmed.segment_index is not None else 0
        event_index = confirmed.event_index if confirmed.event_index is not None else 0
        provenance = (
            f"(resolveSegments {segments_expr}).segmentIndex = some {segment_index} "
            f"∧ (resolveSegments {segments_expr}).eventIndex = some {event_index}"
        )

    return f"""import LastEvent

open LastEvent

theorem python_confirmed_{safe_id} :
    (resolveSegments {segments_expr}).presence = {expected_presence}
    ∧ (resolveSegments {segments_expr}).value = {expected_value}
    ∧ {provenance} := by
  decide
"""


def verify_replay_claim(
    segments: Iterable[Segment[Any] | Iterable[Any]],
    result: LastEvent[Any] | ConfirmedLast[Any],
    *,
    lean_executable: str | None = None,
    timeout: float = 180.0,
    build_formal_module: bool = True,
) -> LeanCheckResult:
    """Check a concrete replay claim with Lean and return the process outcome."""
    declaration = render_replay_claim(segments, result)
    if declaration is None:
        raise LeanVerificationError(
            "payload is not a scalar type supported by the concrete Lean claim"
        )

    executable = lean_executable or find_lean_executable()
    if executable is None:
        raise LeanVerificationError("Lean executable was not found")

    if build_formal_module:
        module_check = check_formal_module(
            lean_executable=executable,
            timeout=timeout,
        )
        if not module_check.ok:
            raise LeanVerificationError(
                "cannot build reusable LastEvent Lean module: "
                + (module_check.stderr or module_check.stdout)
            )

    return _run_lean(
        [executable, "-q", "--stdin"],
        input_text=declaration,
        cwd=FORMAL_DIR,
        timeout=timeout,
        lean_path=str(FORMAL_DIR),
    )


def attach_lean_verification(
    confirmation: ConfirmedLast[T],
    segments: Iterable[Segment[T] | Iterable[T]],
    *,
    lean_executable: str | None = None,
    timeout: float = 180.0,
) -> tuple[ConfirmedLast[Any], LeanCheckResult]:
    """Verify a confirmation and return an evidence object carrying its claim."""
    check = verify_replay_claim(
        segments,
        confirmation,
        lean_executable=lean_executable,
        timeout=timeout,
    )
    if not check.ok:
        raise LeanVerificationError(check.stderr or check.stdout)
    verified = replace(
        confirmation,
        lean_declaration=check.declaration,
        lean_checked=True,
    )
    return verified, check
