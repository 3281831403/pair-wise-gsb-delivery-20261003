"""End-to-end acceptance verification for the Coq Exercise Lab.

Running ``python -m coqexercise verify`` (or :func:`run_verification`) does,
with the real local Coq toolchain:

1. independently compiles every exercise ``.v`` with ``coqc`` in a temp dir;
2. scans the sources to separate executed sentences from comment/string mentions;
3. executes the two JSON scenarios in ONE persistent coqtop session and
   classifies every step from real before/after goals;
4. runs a repeated short-query latency probe on the same session;
5. executes every executable sentence of each ``.v`` in a fresh coqtop;
6. writes ``exercise_evidence/exercise_report.json`` and
   ``exercise_evidence/EXERCISE_EVIDENCE.md``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .classify import ExerciseLab, LatencyStats, ScenarioReport, load_scenario
from .discovery import CoqToolchain, coq_version, discover_toolchain
from .lexer import scan_file
from .report import render_markdown
from .session import CoqSession


EXERCISE_FILES = ["nonempty_list.v", "surprise_check.v"]
SCENARIO_FILES = [
    "nonempty_list.json",
    "surprise_check.json",
    "ordinary_failure.json",
]

# Command text that must never appear as executable code in a given file.
NON_CODE_NEEDLES: dict[str, list[str]] = {
    "nonempty_list.v": [
        "apply temp_nonempty_decomp.",
        "temp_nonempty_decomp",
    ],
    "surprise_check.v": [],
}

MENTION_NEEDLES: dict[str, list[str]] = {
    "nonempty_list.v": ["apply temp_nonempty_decomp.", "simpl."],
    "surprise_check.v": ["apply cons_length_pos."],
}


@dataclass
class CompileResult:
    file: str
    command: str
    exit_code: int
    ok: bool
    stdout: str
    stderr: str
    vo: Optional[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LexerCheck:
    file: str
    executable_sentences: int
    mention_count: int
    mentions: list[dict[str, Any]]
    needle_checks: list[dict[str, Any]]
    distinction_ok: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FileSessionCheck:
    file: str
    ok: bool
    elapsed_ms: int
    error_lines: list[str]
    excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VerificationResult:
    root: str
    evidence_dir: str
    generated_at: str
    python: str
    toolchain: dict[str, str]
    coqtop_version: str
    coqc_version: str
    compile: list[CompileResult]
    lexer: list[LexerCheck]
    file_session: list[FileSessionCheck]
    scenarios: list[ScenarioReport]
    latency: Optional[LatencyStats]
    checks: list[dict[str, Any]] = field(default_factory=list)
    passed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "evidence_dir": self.evidence_dir,
            "generated_at": self.generated_at,
            "python": self.python,
            "toolchain": self.toolchain,
            "coqtop_version": self.coqtop_version,
            "coqc_version": self.coqc_version,
            "compile": [item.to_dict() for item in self.compile],
            "lexer": [item.to_dict() for item in self.lexer],
            "file_session": [item.to_dict() for item in self.file_session],
            "scenarios": [item.to_dict() for item in self.scenarios],
            "latency": self.latency.to_dict() if self.latency else None,
            "checks": self.checks,
            "passed": self.passed,
        }


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _compile_with_coqc(
    v_path: Path, toolchain: CoqToolchain, timeout: float = 180.0
) -> CompileResult:
    command = [str(toolchain.coqc), v_path.name]
    started = time.monotonic()
    proc = subprocess.run(
        command,
        cwd=v_path.parent,
        env=toolchain.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    vo_path = v_path.with_suffix(".vo")
    vo_exists = vo_path.is_file()
    # coqc emits build artifacts next to the source; remove them so the
    # delivered exercises/ tree keeps only the teaching sources.
    for artifact in (
        v_path.with_suffix(".vo"),
        v_path.with_suffix(".glob"),
        v_path.with_suffix(".vok"),
        v_path.with_suffix(".vos"),
        v_path.parent / ("." + v_path.stem + ".aux"),
    ):
        try:
            if artifact.is_file():
                artifact.unlink()
        except OSError:
            pass
    return CompileResult(
        file=v_path.name,
        command=" ".join(command),
        exit_code=proc.returncode,
        ok=proc.returncode == 0 and vo_exists,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        vo=str(vo_path) if vo_exists else None,
    )


def _lexer_check(exercises_dir: Path, name: str) -> LexerCheck:
    source = scan_file(exercises_dir / name)
    mentions = [
        {"line": m.line, "kind": m.kind, "text": m.text}
        for m in source.mentions
    ]
    needle_checks: list[dict[str, Any]] = []
    distinction_ok = True
    needles = list(NON_CODE_NEEDLES.get(name, [])) + list(MENTION_NEEDLES.get(name, []))
    for needle in dict.fromkeys(needles):
        occurrences = [
            {"line": line, "kind": kind}
            for line, kind, _ in source.occurrence_kinds(needle)
        ]
        needle_checks.append({"needle": needle, "occurrences": occurrences})
        if needle in NON_CODE_NEEDLES.get(name, []):
            if any(occ["kind"] == "code" for occ in occurrences):
                distinction_ok = False
            if not any(occ["kind"] in ("comment", "string") for occ in occurrences):
                distinction_ok = False
    for needle in MENTION_NEEDLES.get(name, []):
        if not any(
            occ["kind"] in ("comment", "string") for check in needle_checks
            if check["needle"] == needle for occ in check["occurrences"]
        ):
            distinction_ok = False
    return LexerCheck(
        file=name,
        executable_sentences=len(source.sentences),
        mention_count=len(mentions),
        mentions=mentions,
        needle_checks=needle_checks,
        distinction_ok=distinction_ok,
    )


def _run_v_file_in_session(v_path: Path, toolchain: CoqToolchain) -> FileSessionCheck:
    source = scan_file(v_path)
    wire = "\n".join(sentence.text for sentence in source.sentences)
    session = CoqSession(toolchain=toolchain, timeout=90.0)
    started = time.monotonic()
    try:
        result = session.exec(wire, timeout=90.0)
        return FileSessionCheck(
            file=v_path.name,
            ok=result.ok,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            error_lines=result.error_lines,
            excerpt=result.diagnostics[-1500:],
        )
    finally:
        session.close()


def run_verification(
    root: str | Path | None = None,
    *,
    evidence_dir: str | Path | None = None,
    latency_queries: int = 16,
) -> VerificationResult:
    root_path = Path(root).resolve() if root else _repo_root()
    exercises_dir = root_path / "exercises"
    scenarios_dir = exercises_dir / "scenarios"
    evidence_path = Path(evidence_dir).resolve() if evidence_dir else root_path / "exercise_evidence"
    evidence_path.mkdir(parents=True, exist_ok=True)

    checks: list[dict[str, Any]] = []
    toolchain = discover_toolchain()
    coqtop_ver = coq_version(toolchain.coqtop, toolchain.env)
    coqc_ver = coq_version(toolchain.coqc, toolchain.env)

    compile_results: list[CompileResult] = []
    for name in EXERCISE_FILES:
        result = _compile_with_coqc(exercises_dir / name, toolchain)
        compile_results.append(result)
        checks.append({
            "name": f"coqc_compiles::{name}",
            "ok": result.ok,
            "detail": f"exit={result.exit_code}; {result.command}",
        })

    lexer_results: list[LexerCheck] = []
    for name in EXERCISE_FILES:
        lex = _lexer_check(exercises_dir, name)
        lexer_results.append(lex)
        checks.append({
            "name": f"lexer_distinction::{name}",
            "ok": lex.distinction_ok,
            "detail": (
                f"{lex.executable_sentences} executable sentences, "
                f"{lex.mention_count} comment/string mentions"
            ),
        })

    file_session_results: list[FileSessionCheck] = []
    for name in EXERCISE_FILES:
        fs_check = _run_v_file_in_session(exercises_dir / name, toolchain)
        file_session_results.append(fs_check)
        checks.append({
            "name": f"coqtop_executes_file::{name}",
            "ok": fs_check.ok,
            "detail": f"{fs_check.elapsed_ms} ms; {len(fs_check.error_lines)} error lines",
        })

    scenarios: list[ScenarioReport] = []
    latency: Optional[LatencyStats] = None
    shared_pid: Optional[int] = None
    with ExerciseLab(timeout=45.0) as lab:
        for scenario_name in SCENARIO_FILES:
            spec = load_scenario(scenarios_dir / scenario_name)
            report = lab.run_scenario(spec)
            scenarios.append(report)
            if shared_pid is None:
                shared_pid = report.pid
            checks.append({
                "name": f"scenario_passed::{spec.name}",
                "ok": report.passed,
                "detail": (
                    f"pid={report.pid}, queries={report.query_count}, "
                    f"steps={len(report.steps)}, conclude_ok="
                    f"{all(item.ok for item in report.conclude)}"
                ),
            })
        latency = lab.latency_probe(latency_queries, "Check 1.")
        checks.append({
            "name": "latency_reuses_single_session",
            "ok": latency.same_pid and shared_pid == latency.pid
            and lab.session.pid == latency.pid and latency.session_restarts == 0,
            "detail": (
                f"{latency.queries} queries on pid={latency.pid}; "
                f"median={latency.median_ms}ms p95={latency.p95_ms}ms "
                f"max={latency.max_ms}ms total={latency.total_ms}ms"
            ),
        })
        # Expose the shared session's full query count for the JSON report.
        shared_session_query_count = lab.session.query_count

    checks.append({
        "name": "scenarios_share_one_persistent_session",
        "ok": all(report.pid == shared_pid for report in scenarios) and shared_pid is not None,
        "detail": f"all scenario reports reference pid={shared_pid}; "
                  f"total session queries={shared_session_query_count}",
    })

    result = VerificationResult(
        root=str(root_path),
        evidence_dir=str(evidence_path),
        generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        python=sys.executable,
        toolchain=toolchain.as_dict(),
        coqtop_version=coqtop_ver,
        coqc_version=coqc_ver,
        compile=compile_results,
        lexer=lexer_results,
        file_session=file_session_results,
        scenarios=scenarios,
        latency=latency,
        checks=checks,
        passed=all(check["ok"] for check in checks),
    )

    report_json = evidence_path / "exercise_report.json"
    report_json.write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report_md = evidence_path / "EXERCISE_EVIDENCE.md"
    report_md.write_text(render_markdown(result), encoding="utf-8")
    return result
