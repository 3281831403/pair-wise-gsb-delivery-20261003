"""Render and kernel-check the Lean certificate and generated batch."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .model import REGION_CODES

ROOT = Path(__file__).resolve().parents[1]
CANONICAL_LEAN_PATH = ROOT / "formal" / "Uint8SamplingWrap.lean"


@dataclass(frozen=True)
class LeanMessage:
    severity: str
    line: int | None
    column: int | None
    data: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "line": self.line,
            "column": self.column,
            "data": self.data,
        }


@dataclass
class LeanResult:
    success: bool
    returncode: int | None
    version: str
    exe: str
    duration_seconds: float
    command: list[str]
    messages: list[LeanMessage] = field(default_factory=list)
    raw_log: str = ""
    timed_out: bool = False

    @property
    def errors(self) -> list[LeanMessage]:
        return [message for message in self.messages if message.severity == "error"]

    def to_report_dict(self, log_relative_path: str) -> dict[str, Any]:
        return {
            "backend": "lean-kernel",
            "status": "verified" if self.success else "failed",
            "exe": self.exe,
            "version": self.version,
            "returncode": self.returncode,
            "duration_seconds": round(self.duration_seconds, 4),
            "command": self.command,
            "error_count": len(self.errors),
            "errors": [message.to_dict() for message in self.errors[:20]],
            "log_path": log_relative_path,
            "timed_out": self.timed_out,
        }


def find_lean_exe(explicit: str | Path | None = None) -> str:
    if explicit:
        return str(explicit)
    environment_exe = os.environ.get("UINT8_SAMPLING_LEAN")
    if environment_exe:
        return environment_exe
    found = shutil.which("lean")
    if found:
        return found
    return "lean"


def lean_version(lean_exe: str, timeout: int = 10) -> str:
    try:
        completed = subprocess.run(
            [lean_exe, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return (completed.stdout or completed.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"unavailable: {type(exc).__name__}: {exc}"


def sanitize_theorem_id(identifier: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", identifier)
    if cleaned and cleaned[0].isdigit():
        cleaned = f"generated_{cleaned}"
    return cleaned


def render_certificate(canonical_source: str, checks: list[dict[str, Any]]) -> str:
    """Append one `decide` theorem per local/witness candidate."""

    lines = [
        canonical_source.rstrip(),
        "",
        "/-! Generated 160-case and witness checks. Do not edit by hand. -/",
        "namespace Uint8SamplingWrap",
        "",
        "set_option maxRecDepth 100000",
        "",
    ]
    used_names: set[str] = set()
    for check in checks:
        base_name = sanitize_theorem_id(str(check["theorem_id"]))
        name = base_name
        suffix = 2
        while name in used_names:
            name = f"{base_name}_{suffix}"
            suffix += 1
        used_names.add(name)
        carry_literal = "true" if check["carry"] else "false"
        region_code = REGION_CODES[check["region"]]
        lines.append(
            f"theorem {name} : "
            f"checkObservation {check['a']} {check['b']} "
            f"{check['reading']} {check['total']} "
            f"{carry_literal} {region_code} = true := by decide"
        )
    lines.extend(["", "end Uint8SamplingWrap", ""])
    return "\n".join(lines)


def _parse_lean_json_log(log_text: str) -> list[LeanMessage]:
    messages: list[LeanMessage] = []
    for line in log_text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or "severity" not in payload:
            continue
        position = payload.get("pos") or {}
        end_position = payload.get("endPos") or {}
        messages.append(
            LeanMessage(
                severity=str(payload.get("severity", "unknown")),
                line=position.get("line")
                if isinstance(position, dict)
                else end_position.get("line"),
                column=position.get("column")
                if isinstance(position, dict)
                else end_position.get("column"),
                data=str(payload.get("data", "")),
            )
        )
    return messages


def run_lean_certificate(
    certificate_path: str | Path,
    lean_exe: str | None = None,
    timeout: int = 60,
) -> LeanResult:
    path = Path(certificate_path).resolve()
    exe = find_lean_exe(lean_exe)
    version = lean_version(exe)
    command = [exe, "--json", str(path)]
    started = time.perf_counter()
    timed_out = False
    raw_log = ""
    returncode: int | None = None
    try:
        completed = subprocess.run(
            command,
            cwd=str(path.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        returncode = completed.returncode
        raw_log = completed.stdout or ""
        if completed.stderr:
            raw_log += "\n[stderr]\n" + completed.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = None
        raw_log = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        if exc.stderr:
            raw_log += "\n[stderr]\n" + (
                exc.stderr if isinstance(exc.stderr, str) else str(exc.stderr)
            )
        raw_log += f"\nLean certificate timed out after {timeout} seconds."
    except OSError as exc:
        raw_log = f"Failed to launch Lean: {type(exc).__name__}: {exc}"

    duration = time.perf_counter() - started
    messages = _parse_lean_json_log(raw_log)
    has_error = returncode != 0 or any(message.severity == "error" for message in messages)
    if timed_out:
        has_error = True
    return LeanResult(
        success=not has_error,
        returncode=returncode,
        version=version,
        exe=exe,
        duration_seconds=duration,
        command=command,
        messages=messages,
        raw_log=raw_log,
        timed_out=timed_out,
    )


def verify_generic_with_pantograph(timeout: int = 30) -> dict[str, Any]:
    """Check the arbitrary-UInt8 theorem through the local Pantograph REPL."""

    from pantograph import Server

    started = time.perf_counter()
    with Server(timeout=timeout) as server:
        state = server.goal_start(
            "∀ (a b : UInt8), "
            "(a + b).toNat = (a.toNat + b.toNat) % 256"
        )
        state = server.goal_tactic(state, tactic="intro a b")
        state = server.goal_tactic(state, tactic="exact UInt8.toNat_add a b")
        root = server.goal_root(state)
    duration = time.perf_counter() - started
    return {
        "backend": "pantograph-repl",
        "status": "verified",
        "duration_seconds": round(duration, 4),
        "theorem": "∀ (a b : UInt8), (a + b).toNat = (a.toNat + b.toNat) % 256",
        "root_excerpt": str(root)[:1000],
    }
