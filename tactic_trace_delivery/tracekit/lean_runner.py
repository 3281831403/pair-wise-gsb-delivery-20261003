"""LeanInteract-backed runner for the tactic-trace delivery.

Two entry points are kept strictly separate:

* :meth:`LeanTraceRunner.goal_only` is the original lightweight entry: a plain
  ``Command`` with no InfoTree / tactic options, returning validity and
  diagnostics. Turning detailed tracing off never touches this path.
* :meth:`LeanTraceRunner.traced` requests the full InfoTree plus all tactics
  and declaration info used by :mod:`tracekit.analyzer`.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lean_interact import LeanREPLConfig, LeanServer, Command

from .analyzer import build_arm_replay_command
from .model import TraceReport, compile_lean_file


DEFAULT_GSB_ROOT = Path(r"E:/GSB/lowlevel-formal-20261209")
LEAN_VERSION_DIR = "lean-4.33.1-windows"


@dataclass(frozen=True)
class DeliveryPaths:
    gsb_root: Path
    lean_exe: Path
    lake_exe: Path
    repl_dir: Path
    cache_dir: Path

    @classmethod
    def resolve(cls, *, delivery_dir: Path | None = None) -> "DeliveryPaths":
        gsb_root = Path(os.environ.get("TACTIC_TRACE_GSB_ROOT", "")) if os.environ.get("TACTIC_TRACE_GSB_ROOT") else None
        if gsb_root is None and delivery_dir is not None:
            current = delivery_dir.resolve()
            for parent in [current, *current.parents]:
                candidate = parent / "tools" / "lean" / LEAN_VERSION_DIR / "bin" / "lean.exe"
                if candidate.exists():
                    gsb_root = parent
                    break
        if gsb_root is None and DEFAULT_GSB_ROOT.exists():
            gsb_root = DEFAULT_GSB_ROOT
        if gsb_root is None:
            raise FileNotFoundError(
                "Could not locate the GSB root with tools/lean and tools/lean-interact-repl; "
                "set TACTIC_TRACE_GSB_ROOT."
            )

        lean_exe = Path(os.environ["TACTIC_TRACE_LEAN_EXE"]) if os.environ.get("TACTIC_TRACE_LEAN_EXE") else (
            gsb_root / "tools" / "lean" / LEAN_VERSION_DIR / "bin" / "lean.exe"
        )
        lake_exe = gsb_root / "tools" / "lean" / LEAN_VERSION_DIR / "bin" / "lake.exe"
        repl_dir = Path(os.environ["TACTIC_TRACE_REPL_DIR"]) if os.environ.get("TACTIC_TRACE_REPL_DIR") else (
            gsb_root / "tools" / "lean-interact-repl"
        )
        cache_dir = gsb_root / "tools" / "lean-interact-cache"
        return cls(
            gsb_root=gsb_root,
            lean_exe=lean_exe,
            lake_exe=lake_exe,
            repl_dir=repl_dir,
            cache_dir=cache_dir,
        )

    def lean_path_env(self) -> dict[str, str]:
        return {"PATH": str(self.lean_exe.parent) + os.pathsep + os.environ.get("PATH", "")}


@dataclass
class GoalOnlyResult:
    valid: bool
    elapsed_s: float
    errors: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    env: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry": "goal_only",
            "valid": self.valid,
            "allow_sorry": False,
            "elapsed_s": round(self.elapsed_s, 3),
            "errors": self.errors,
            "warnings": self.warnings,
            "env": self.env,
            "trace_options": None,
        }


class LeanTraceRunner:
    """Owns one LeanInteract REPL server for a demo / analysis session."""

    def __init__(self, paths: DeliveryPaths | None = None, *, verbose: bool = False):
        self.paths = paths or DeliveryPaths.resolve(delivery_dir=Path(__file__).resolve().parents[1])
        self._verbose = verbose
        self._config: LeanREPLConfig | None = None
        self.server: LeanServer | None = None

    def start(self) -> "LeanTraceRunner":
        self._config = LeanREPLConfig(
            local_repl_path=self.paths.repl_dir,
            build_repl=False,
            cache_dir=self.paths.cache_dir,
            lake_path=str(self.paths.lake_exe),
            verbose=self._verbose,
        )
        self.server = LeanServer(self._config)
        return self

    def close(self) -> None:
        if self.server is not None:
            try:
                self.server.kill()
            finally:
                self.server = None

    def __enter__(self) -> "LeanTraceRunner":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def repl_alive(self) -> bool:
        return self.server is not None and self.server.is_alive()

    def goal_only(self, code: str, *, timeout: float = 180.0) -> GoalOnlyResult:
        """Original goal/validity entry: plain Command, no tracing options."""
        assert self.server is not None, "call start()/enter the runner first"
        started = time.time()
        response = self.server.run(Command(cmd=code), timeout=timeout)
        elapsed = time.time() - started
        if hasattr(response, "message"):  # LeanError
            return GoalOnlyResult(
                valid=False,
                elapsed_s=elapsed,
                errors=[{"severity": "error", "data": getattr(response, "message", str(response))}],
                warnings=[],
                env=None,
            )
        errors = [m.model_dump(by_alias=True) for m in response.get_errors()]
        warnings = [m.model_dump(by_alias=True) for m in response.get_warnings()]
        return GoalOnlyResult(
            valid=response.lean_code_is_valid(allow_sorry=False),
            elapsed_s=elapsed,
            errors=errors,
            warnings=warnings,
            env=response.env,
        )

    def traced(self, code: str, *, timeout: float = 240.0) -> tuple[dict[str, Any], int | None]:
        """Detailed trace call: full InfoTree + all tactics + declarations."""
        assert self.server is not None, "call start()/enter the runner first"
        request = {
            "cmd": code,
            "infotree": "full",
            "allTactics": True,
            "declarations": True,
        }
        raw = self.server.run_dict(request, timeout=timeout)
        return raw, raw.get("env")

    def replay_failed_arm(
        self,
        code: str,
        report: TraceReport,
        branch_id: str,
        env_id: int | None,
        *,
        timeout: float = 240.0,
    ) -> dict[str, Any] | None:
        """Re-run one aborted arm as a standalone command in the sample env.

        The replay intentionally fails; its exact Lean diagnostic is the
        preserved failure observation for the failed attempt.
        """
        assert self.server is not None
        branch = report.branch(branch_id)
        if branch is None or not branch.source_text.strip():
            return None
        probe = build_arm_replay_command(code, report, branch)
        if probe is None:
            return None
        request: dict[str, Any] = {"cmd": probe}
        if env_id is not None:
            request["env"] = env_id
        raw = self.server.run_dict(request, timeout=timeout)
        messages = raw.get("messages") or []
        errors = [m for m in messages if isinstance(m, dict) and m.get("severity") == "error"]
        failure = None
        if errors:
            first = errors[0]
            failure = {
                "message": first.get("data", ""),
                "pos": first.get("pos"),
                "endPos": first.get("endPos"),
            }
        view = {
            "branch_id": branch_id,
            "replay_command": probe,
            "env": env_id,
            "replay_error_count": len(errors),
            "failure": failure,
            "all_messages": messages,
            "replay_tactic_count": len(raw.get("tactics") or []),
        }
        branch.replay = view
        branch.failure = failure
        return view

    def compile_file(self, file_path: str | Path, *, timeout: float = 240.0) -> dict[str, Any]:
        return compile_lean_file(
            self.paths.lean_exe,
            file_path,
            timeout=timeout,
            extra_env=self.paths.lean_path_env(),
        )


def compile_delivery_lean_files(lean_dir: Path, paths: DeliveryPaths) -> list[dict[str, Any]]:
    results = []
    for file_path in sorted(Path(lean_dir).glob("*.lean")):
        results.append(
            compile_lean_file(
                paths.lean_exe,
                file_path,
                extra_env=paths.lean_path_env(),
            )
        )
    return results
