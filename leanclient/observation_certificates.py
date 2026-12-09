"""Layered observation certificates for the two-update order exercise.

The canonical scenario writes two slots of ``Nat × Nat``.  The final storage
state is order-independent, while the complete records are not.  This module
keeps three conclusions separate:

* final-state agreement;
* equality of the complete ordered observation trace;
* equality inside an explicitly selected observation scope or emission policy.

Every positive equivalence and every distinction/counterexample has a named
Lean theorem in ``examples/observation_order/ObservationOrder.lean``.  The
Lean kernel compilation is the same bounded check for all of them.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .client import LeanLSPClient

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEAN_FILE = (
    REPO_ROOT / "examples" / "observation_order" / "ObservationOrder.lean"
)
CASE_ID = "observation-order-certificate"

Pair = tuple[int, int]
Trace = tuple[Pair, ...]

FINAL_STATE = "final_state"
SCOPED_VIEW = "scoped_observation"
COMPLETE_TRACE = "complete_trace"
COUNTEREXAMPLE = "counterexample"
VACUOUS_VIEW = "vacuous_observation"


def write_first(state: Pair, value: int) -> Pair:
    """Set the first storage slot while preserving the second."""
    return (value, state[1])


def write_second(state: Pair, value: int) -> Pair:
    """Set the second storage slot while preserving the first."""
    return (state[0], value)


def canonical_left_trace() -> Trace:
    """First write slot one (3), then slot two (7)."""
    first = write_first((0, 0), 3)
    final = write_second(first, 7)
    return (first, final)


def canonical_right_trace() -> Trace:
    """First write slot two (7), then slot one (3)."""
    first = write_second((0, 0), 7)
    final = write_first(first, 3)
    return (first, final)


def with_initial_point(trace: Trace, initial: Pair = (0, 0)) -> tuple[Pair, ...]:
    return (initial, *trace)


def emitted_states(
    record_first: bool,
    record_second: bool,
    first_record: Pair,
    final_state: Pair,
) -> tuple[Pair, ...]:
    """Project a two-step run through an emission policy.

    A ``False`` flag means that this step is allowed to produce no recorded
    event under the current observation convention.
    """
    events: list[Pair] = []
    if record_first:
        events.append(first_record)
    if record_second:
        events.append(final_state)
    return tuple(events)


@dataclasses.dataclass(frozen=True)
class ObservationScope:
    key: str
    title: str
    points: tuple[int, ...]
    description: str

    def view(self, trace: tuple[Pair, ...]) -> tuple[Pair, ...]:
        return tuple(trace[index] for index in self.points)


FINAL_POINT_SCOPE = ObservationScope(
    "final_point",
    "Only the fixed last observation point",
    (1,),
    "Observe only the state after the second update.",
)

FIRST_POINT_SCOPE = ObservationScope(
    "first_point",
    "Only the first post-update record",
    (0,),
    "Observe only the state after the first update.",
)

FIRST_AND_FINAL_SCOPE = ObservationScope(
    "first_and_final_points",
    "Both first and last observation points",
    (0, 1),
    "Observe both intermediate and final records; this is the complete two-point trace.",
)

INITIAL_FIRST_FINAL_SCOPE = ObservationScope(
    "initial_first_final_points",
    "Initial, first, and final points",
    (0, 1, 2),
    "Expand the boundary to include the initial state.",
)

EMPTY_SCOPE = ObservationScope(
    "empty",
    "No observation points",
    (),
    "An empty observer has no content and must not be treated as a meaningful order result.",
)


@dataclasses.dataclass(frozen=True)
class CertificateCheck:
    key: str
    title: str
    boundary: str
    left_evidence: Any
    right_evidence: Any
    equivalent: bool
    informative: bool
    level: str
    lean_theorems: tuple[str, ...]
    detail: str
    unresolved: tuple[str, ...] = ()
    kernel_certified: bool = False


def build_checks() -> list[CertificateCheck]:
    """Build the ordered evidence ladder for the canonical exercise."""
    left = canonical_left_trace()
    right = canonical_right_trace()
    left_final = left[-1]
    right_final = right[-1]
    left_timeline = with_initial_point(left)
    right_timeline = with_initial_point(right)

    return [
        CertificateCheck(
            key="final_state_exchange",
            title="Final two-slot values agree",
            boundary="No intermediate observation is required.",
            left_evidence=left_final,
            right_evidence=right_final,
            equivalent=left_final == right_final,
            informative=True,
            level=FINAL_STATE,
            lean_theorems=(
                "final_state_exchange",
                "canonical_final_states_are_both_3_7",
            ),
            detail="Both schedules terminate at (3, 7). This proves final-state exchange only.",
        ),
        CertificateCheck(
            key="complete_trace_counterexample",
            title="Complete ordered traces are different",
            boundary="Both post-update records are observed in order.",
            left_evidence=left,
            right_evidence=right,
            equivalent=left == right,
            informative=True,
            level=COUNTEREXAMPLE,
            lean_theorems=(
                "canonical_traces_are_not_exchangeable",
                "canonical_first_records_differ",
            ),
            detail="The first records are (3, 0) and (0, 7); the traces are a kernel-checked counterexample to unrestricted event exchange.",
            unresolved=("The claim that the complete event sequences are interchangeable is refuted.",),
        ),
        CertificateCheck(
            key="final_point_scoped_equivalence",
            title="Final-only observer sees equivalence",
            boundary=FINAL_POINT_SCOPE.description,
            left_evidence=FINAL_POINT_SCOPE.view(left),
            right_evidence=FINAL_POINT_SCOPE.view(right),
            equivalent=FINAL_POINT_SCOPE.view(left) == FINAL_POINT_SCOPE.view(right),
            informative=True,
            level=SCOPED_VIEW,
            lean_theorems=(
                "final_point_view_agrees",
                "final_point_view_general",
                "verdict_final_point_is_equivalent",
            ),
            detail="A consumer fixed at the last point observes [(3, 7)] on both schedules.",
        ),
        CertificateCheck(
            key="first_and_final_scope_distinction",
            title="First-and-last observer distinguishes the schedules",
            boundary=FIRST_AND_FINAL_SCOPE.description,
            left_evidence=FIRST_AND_FINAL_SCOPE.view(left),
            right_evidence=FIRST_AND_FINAL_SCOPE.view(right),
            equivalent=(
                FIRST_AND_FINAL_SCOPE.view(left) == FIRST_AND_FINAL_SCOPE.view(right)
            ),
            informative=True,
            level=COMPLETE_TRACE,
            lean_theorems=(
                "first_and_final_views_differ",
                "verdict_first_and_final_is_different",
            ),
            detail="The small target that also observes the first moment receives different traces.",
        ),
        CertificateCheck(
            key="first_point_scope_distinction",
            title="First-point observer distinguishes the schedules",
            boundary=FIRST_POINT_SCOPE.description,
            left_evidence=FIRST_POINT_SCOPE.view(left),
            right_evidence=FIRST_POINT_SCOPE.view(right),
            equivalent=FIRST_POINT_SCOPE.view(left) == FIRST_POINT_SCOPE.view(right),
            informative=True,
            level=SCOPED_VIEW,
            lean_theorems=("first_point_view_differs", "verdict_first_point_is_different"),
            detail="The first recorded values are exactly (3, 0) and (0, 7).",
        ),
        CertificateCheck(
            key="expanded_initial_scope_distinction",
            title="Expanding the scope to the initial point preserves the distinction",
            boundary=INITIAL_FIRST_FINAL_SCOPE.description,
            left_evidence=INITIAL_FIRST_FINAL_SCOPE.view(left_timeline),
            right_evidence=INITIAL_FIRST_FINAL_SCOPE.view(right_timeline),
            equivalent=(
                INITIAL_FIRST_FINAL_SCOPE.view(left_timeline)
                == INITIAL_FIRST_FINAL_SCOPE.view(right_timeline)
            ),
            informative=True,
            level=SCOPED_VIEW,
            lean_theorems=("expanded_initial_view_differs",),
            detail="Including the shared initial (0, 0) does not repair the first-update difference.",
        ),
        CertificateCheck(
            key="silent_first_policy_equivalence",
            title="Silent-first emission policy yields scoped equivalence",
            boundary="The first step is permitted not to emit a record; the final event is retained.",
            left_evidence=emitted_states(False, True, left[0], left[-1]),
            right_evidence=emitted_states(False, True, right[0], right[-1]),
            equivalent=emitted_states(False, True, left[0], left[-1])
            == emitted_states(False, True, right[0], right[-1]),
            informative=True,
            level=SCOPED_VIEW,
            lean_theorems=("silent_first_emission_view_agrees",),
            detail="Both filtered streams contain only the final (3, 7) event.",
            unresolved=("The differing first intermediate state was not observed under this policy.",),
        ),
        CertificateCheck(
            key="silent_second_policy_first_view_distinction",
            title="Suppressing the final event leaves the first-record distinction",
            boundary="The second step is permitted not to emit; the first record is retained.",
            left_evidence=emitted_states(True, False, left[0], left[-1]),
            right_evidence=emitted_states(True, False, right[0], right[-1]),
            equivalent=emitted_states(True, False, left[0], left[-1])
            == emitted_states(True, False, right[0], right[-1]),
            informative=True,
            level=SCOPED_VIEW,
            lean_theorems=("suppress_final_first_view_differs",),
            detail="The visible streams are [(3, 0)] and [(0, 7)], so final equality cannot be used here.",
            unresolved=("The final emission is absent from this observation boundary.",),
        ),
        CertificateCheck(
            key="silent_both_policy_vacuous",
            title="Suppressing both events gives only a vacuous equality",
            boundary="Neither step emits a recorded event.",
            left_evidence=emitted_states(False, False, left[0], left[-1]),
            right_evidence=emitted_states(False, False, right[0], right[-1]),
            equivalent=True,
            informative=False,
            level=VACUOUS_VIEW,
            lean_theorems=("both_silent_emission_is_vacuous", "verdict_empty_scope_is_empty"),
            detail="Empty views are equal, but this says nothing about update order or storage.",
            unresolved=("No exercise-specific observation remains.",),
        ),
    ]


@dataclasses.dataclass(frozen=True)
class LedgerStep:
    order: int
    refinement: str
    confirmed_conclusion: str
    outcome: str
    certificate: str
    carried_forward: bool
    visible_gap: str | None


def build_ledger() -> list[LedgerStep]:
    return [
        LedgerStep(
            1,
            "Compute the two final storage values.",
            "Final states are both (3, 7).",
            "kernel_certified_positive",
            "final_state_exchange",
            True,
            None,
        ),
        LedgerStep(
            2,
            "Refine the convention to the complete ordered trace.",
            "The two traces are not equal.",
            "kernel_certified_counterexample",
            "canonical_traces_are_not_exchangeable",
            False,
            "Do not carry final-state exchange forward as event-order exchange.",
        ),
        LedgerStep(
            3,
            "Narrow observation to the fixed last point.",
            "The selected last-point views are equal.",
            "kernel_certified_scoped_equivalence",
            "final_point_view_agrees",
            True,
            "The conclusion is limited to scope [1].",
        ),
        LedgerStep(
            4,
            "Add the first observation point.",
            "The first-and-last views are different.",
            "kernel_certified_distinction",
            "first_and_final_views_differ",
            False,
            "The previous final-only equivalence does not cover this expanded scope.",
        ),
        LedgerStep(
            5,
            "Expand further to include the initial point.",
            "The expanded timelines remain different.",
            "kernel_certified_distinction",
            "expanded_initial_view_differs",
            False,
            "Shared initial state does not resolve the first-record mismatch.",
        ),
        LedgerStep(
            6,
            "Allow the first step to be silent.",
            "The filtered final-event streams are equal.",
            "kernel_certified_scoped_equivalence",
            "silent_first_emission_view_agrees",
            True,
            "The first intermediate difference stays explicitly unobserved, not disproved.",
        ),
        LedgerStep(
            7,
            "Allow the second step to be silent while retaining the first record.",
            "The retained first records are different.",
            "kernel_certified_distinction",
            "suppress_final_first_view_differs",
            False,
            "Final-state agreement cannot justify equivalence under this narrower event policy.",
        ),
    ]


@dataclasses.dataclass(frozen=True)
class VerificationBudget:
    lean_timeout_seconds: float = 20.0
    lean_memory_mb: int = 512
    lsp_diagnostic_timeout_seconds: float = 8.0
    lsp_request_limit: int = 8
    max_open_files: int = 1


@dataclasses.dataclass(frozen=True)
class KernelReceipt:
    lean_bin: str
    command: list[str]
    exit_code: int | None
    timed_out: bool
    elapsed_seconds: float
    lean_version: str | None
    source_sha256: str
    output: str
    trace_lines: list[str]
    error_lines: list[str]

    @property
    def ok(self) -> bool:
        return (
            not self.timed_out
            and self.exit_code == 0
            and not self.error_lines
        )


def find_lean_executable() -> str | None:
    explicit = os.environ.get("LEAN_BIN")
    if explicit and Path(explicit).is_file():
        return explicit

    on_path = shutil.which("lean")
    if on_path:
        return on_path

    known_roots = (
        os.environ.get("LEAN_TOOLCHAIN_ROOT"),
        r"F:\GSB\batches\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows",
    )
    executable_name = "lean.exe" if os.name == "nt" else "lean"
    for root in known_roots:
        if root:
            candidate = Path(root) / "bin" / executable_name
            if candidate.is_file():
                return str(candidate)
    return None


def source_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def theorem_names_present(source: str, checks: Sequence[CertificateCheck]) -> list[str]:
    missing: list[str] = []
    for check in checks:
        for theorem_name in check.lean_theorems:
            pattern = rf"^\s*theorem\s+{re.escape(theorem_name)}\b"
            if not re.search(pattern, source, flags=re.MULTILINE):
                missing.append(theorem_name)
    return missing


def run_lean_certificate(
    lean_file: Path | str = DEFAULT_LEAN_FILE,
    *,
    lean_bin: str | None = None,
    budget: VerificationBudget | None = None,
) -> KernelReceipt:
    """Compile the certificate file once under the bounded kernel budget."""
    budget = budget or VerificationBudget()
    path = Path(lean_file).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Lean certificate file not found: {path}")

    executable = lean_bin or find_lean_executable()
    if not executable:
        raise RuntimeError(
            "Lean 4 executable was not found. Put `lean` on PATH or set LEAN_BIN."
        )

    source_hash = source_sha256(path)
    try:
        version_process = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        lean_version = (version_process.stdout or version_process.stderr).strip() or None
    except (OSError, subprocess.SubprocessError):
        lean_version = None

    command = [
        executable,
        "-M",
        str(budget.lean_memory_mb),
        str(path),
    ]
    started = time.monotonic()
    timed_out = False
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=budget.lean_timeout_seconds,
            check=False,
        )
        output = f"{completed.stdout or ''}{completed.stderr or ''}"
        exit_code = completed.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = None
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        output = f"{stdout}{stderr}\nLean certificate check timed out."
    elapsed = round(time.monotonic() - started, 3)

    trace_lines = [
        line.strip()
        for line in output.splitlines()
        if re.fullmatch(r"\[\(.*\)\]", line.strip())
    ]
    error_lines = [
        line.strip()
        for line in output.splitlines()
        if re.search(r"(?:^|\s)error\s*:", line, flags=re.IGNORECASE)
    ]

    return KernelReceipt(
        lean_bin=str(Path(executable).resolve()),
        command=command,
        exit_code=exit_code,
        timed_out=timed_out,
        elapsed_seconds=elapsed,
        lean_version=lean_version,
        source_sha256=source_hash,
        output=output,
        trace_lines=trace_lines,
        error_lines=error_lines,
    )


def _proof_position(source: str, theorem_name: str) -> tuple[int, int] | None:
    lines = source.splitlines()
    theorem_line: int | None = None
    for index, line in enumerate(lines):
        if re.search(rf"^\s*theorem\s+{re.escape(theorem_name)}\b", line):
            theorem_line = index
            break
    if theorem_line is None:
        return None

    for index in range(theorem_line, min(theorem_line + 8, len(lines))):
        line = lines[index]
        match = re.search(r"\b(?:decide|rfl|refine)\b", line)
        if match and (index != theorem_line or ":=" in line):
            return index, match.start()
    return None


def _collect_document_symbol_names(symbols: list[Any]) -> list[str]:
    names: list[str] = []
    for symbol in symbols:
        if not isinstance(symbol, dict):
            continue
        name = symbol.get("name")
        if name is not None:
            names.append(str(name))
        children = symbol.get("children")
        if isinstance(children, list):
            names.extend(_collect_document_symbol_names(children))
    return names


@contextmanager
def _observation_lsp_project(source_path: Path, use_temp_project: bool):
    """Yield the Lake project used by the interactive-window check."""
    if not use_temp_project:
        lakefile = source_path.parent / "lakefile.toml"
        if not lakefile.is_file():
            raise FileNotFoundError(f"Missing Lake project file: {lakefile}")
        yield source_path.parent
        return

    temp_directory = Path(
        tempfile.mkdtemp(prefix=".lsp-tmp-", dir=REPO_ROOT / "examples" / "observation_order")
    )
    try:
        shutil.copyfile(source_path, temp_directory / source_path.name)
        (temp_directory / "lakefile.toml").write_text(
            'name = "ObservationOrderProbe"\nversion = "0.1.0"\n\n'
            "[[lean_lib]]\n"
            'name = "ObservationOrder"\n',
            encoding="utf-8",
        )
        yield temp_directory
    finally:
        shutil.rmtree(temp_directory, ignore_errors=True)


@dataclasses.dataclass(frozen=True)
class LSPWindowReceipt:
    project_root: str
    file_name: str
    diagnostics_success: bool
    error_count: int
    diagnostic_messages: list[str]
    document_symbols: list[str]
    goals: list[dict[str, Any]]
    rpc_requests_observed: int
    request_limit: int
    max_open_files: int
    ok: bool
    error: str | None = None


def verify_interactive_window(
    lean_file: Path | str = DEFAULT_LEAN_FILE,
    *,
    budget: VerificationBudget | None = None,
    lean_bin: str | None = None,
    use_temp_project: bool = False,
) -> LSPWindowReceipt:
    """Open the certificate in leanclient and query the two key goals.

    The window check is intentionally small: one document, one diagnostics
    wait, one symbol request, and two goal requests.  The request and file
    capacities are reported against ``VerificationBudget``.
    """
    budget = budget or VerificationBudget()
    source_path = Path(lean_file).resolve()
    source = source_path.read_text(encoding="utf-8")
    executable = lean_bin or find_lean_executable()
    if executable:
        lean_directory = str(Path(executable).parent)
        os.environ["PATH"] = lean_directory + os.pathsep + os.environ.get("PATH", "")

    with _observation_lsp_project(source_path, use_temp_project) as project_root:
        file_name = source_path.name

        client: LeanLSPClient | None = None
        try:
            client = LeanLSPClient(
                str(project_root),
                max_opened_files=budget.max_open_files,
                prevent_cache_get=True,
            )
            file_client = client.create_file_client(file_name)
            diagnostics = file_client.get_diagnostics(
                inactivity_timeout=budget.lsp_diagnostic_timeout_seconds
            )

            symbols_response = client.get_document_symbols(file_name)
            symbols = _collect_document_symbol_names(symbols_response)

            goals: list[dict[str, Any]] = []
            for theorem_name in (
                "final_point_view_agrees",
                "first_and_final_views_differ",
            ):
                position = _proof_position(source, theorem_name)
                if position is None:
                    goals.append({"theorem": theorem_name, "error": "proof position not found"})
                    continue
                line, character = position
                goal = client.get_goal(file_name, line, character)
                goals.append(
                    {
                        "theorem": theorem_name,
                        "line_zero_based": line,
                        "character": character,
                        "response": goal,
                    }
                )

            rpc_requests = int(client.request_id)
            error_messages = [
                str(diagnostic.get("message", diagnostic))
                for diagnostic in diagnostics
                if isinstance(diagnostic, dict)
                and diagnostic.get("severity") == 1
            ]
            expected_symbols = {
                "final_state_exchange",
                "canonical_traces_are_not_exchangeable",
                "final_point_view_agrees",
                "first_and_final_views_differ",
                "observation_order_ladder",
            }
            symbols_ok = all(
                any(expected == symbol or symbol.endswith("." + expected) for symbol in symbols)
                for expected in expected_symbols
            )
            goals_ok = all(
                isinstance(goal.get("response"), dict)
                and "error" not in goal.get("response", {})
                for goal in goals
            )
            requests_ok = rpc_requests <= budget.lsp_request_limit
            ok = (
                bool(diagnostics.success)
                and not error_messages
                and symbols_ok
                and goals_ok
                and requests_ok
            )
            return LSPWindowReceipt(
                project_root=str(project_root),
                file_name=file_name,
                diagnostics_success=bool(diagnostics.success),
                error_count=len(error_messages),
                diagnostic_messages=list(error_messages),
                document_symbols=symbols,
                goals=goals,
                rpc_requests_observed=rpc_requests,
                request_limit=budget.lsp_request_limit,
                max_open_files=budget.max_open_files,
                ok=ok,
            )
        except Exception as error:  # noqa: BLE001 - report window failure to caller
            return LSPWindowReceipt(
                project_root=str(project_root),
                file_name=file_name,
                diagnostics_success=False,
                error_count=1,
                diagnostic_messages=[f"{type(error).__name__}: {error}"],
                document_symbols=[],
                goals=[],
                rpc_requests_observed=getattr(client, "request_id", 0) if client else 0,
                request_limit=budget.lsp_request_limit,
                max_open_files=budget.max_open_files,
                ok=False,
                error=f"{type(error).__name__}: {error}",
            )
        finally:
            if client is not None:
                client.close()


def verify_certificates(
    *,
    lean_file: Path | str = DEFAULT_LEAN_FILE,
    lean_bin: str | None = None,
    budget: VerificationBudget | None = None,
    with_lsp: bool = False,
    lsp_use_temp_project: bool = False,
) -> dict[str, Any]:
    """Run the model ladder, kernel certificate, and optional LSP window."""
    budget = budget or VerificationBudget()
    source_path = Path(lean_file).resolve()
    source = source_path.read_text(encoding="utf-8")
    checks = build_checks()
    missing_theorems = theorem_names_present(source, checks)
    kernel = run_lean_certificate(source_path, lean_bin=lean_bin, budget=budget)

    kernel_certified = kernel.ok and not missing_theorems
    certified_checks = [
        dataclasses.replace(check, kernel_certified=kernel_certified)
        for check in checks
    ]

    left_trace = canonical_left_trace()
    right_trace = canonical_right_trace()
    expected_trace_output = [
        "[(3, 0), (3, 7)]",
        "[(0, 7), (3, 7)]",
    ]
    traces_replayed = all(line in kernel.trace_lines for line in expected_trace_output)

    lsp = verify_interactive_window(
        source_path,
        budget=budget,
        lean_bin=lean_bin,
        use_temp_project=lsp_use_temp_project,
    ) if with_lsp else None

    positive_levels = sorted(
        {
            check.level
            for check in certified_checks
            if check.equivalent and check.informative and check.kernel_certified
        }
    )
    distinction_keys = [
        check.key
        for check in certified_checks
        if not check.equivalent and check.kernel_certified
    ]

    ok = (
        kernel_certified
        and traces_replayed
        and all(check.kernel_certified for check in certified_checks)
        and (lsp is None or lsp.ok)
    )

    return {
        "case_id": CASE_ID,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "ok": ok,
        "canonical_lean_file": str(source_path),
        "source_sha256": kernel.source_sha256,
        "scenario": {
            "initial_state": [0, 0],
            "first_update_value": 3,
            "second_update_value": 7,
            "left_trace": [list(pair) for pair in left_trace],
            "right_trace": [list(pair) for pair in right_trace],
            "final_states": [[3, 7], [3, 7]],
            "first_records": [[3, 0], [0, 7]],
        },
        "confirmed_conclusions": {
            "final_state_agreement": True,
            "complete_observation_agreement": False,
            "final_only_scoped_agreement": True,
            "first_and_final_scoped_agreement": False,
            "positive_certificate_levels": positive_levels,
            "kernel_certified_distinctions": distinction_keys,
            "traces_replayed_from_lean_output": traces_replayed,
            "missing_theorem_names": missing_theorems,
        },
        "checks": [dataclasses.asdict(check) for check in certified_checks],
        "ledger": [dataclasses.asdict(step) for step in build_ledger()],
        "budget": dataclasses.asdict(budget),
        "kernel": dataclasses.asdict(kernel),
        "lsp_window": dataclasses.asdict(lsp) if lsp is not None else None,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify final-state, trace, and scoped observation certificates with Lean."
    )
    parser.add_argument("--lean-file", default=str(DEFAULT_LEAN_FILE), help="Lean certificate file")
    parser.add_argument("--lean-bin", default=None, help="Path to the Lean executable")
    parser.add_argument("--timeout", type=float, default=VerificationBudget.lean_timeout_seconds)
    parser.add_argument("--memory-mb", type=int, default=VerificationBudget.lean_memory_mb)
    parser.add_argument("--with-lsp", action="store_true", help="Also drive leanclient LSP goals/diagnostics")
    parser.add_argument(
        "--lsp-temp-project",
        action="store_true",
        help="Copy the certificate into a temporary Lake project instead of using examples/observation_order",
    )
    parser.add_argument("--output", type=Path, default=None, help="Write the JSON report to this path")
    args = parser.parse_args(argv)

    budget = VerificationBudget(
        lean_timeout_seconds=args.timeout,
        lean_memory_mb=args.memory_mb,
    )
    report = verify_certificates(
        lean_file=args.lean_file,
        lean_bin=args.lean_bin,
        budget=budget,
        with_lsp=args.with_lsp,
        lsp_use_temp_project=args.lsp_temp_project,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output is not None:
        args.output.write_text(rendered + "\n", encoding="utf-8")
        summary = {
            "ok": report["ok"],
            "output": str(args.output),
            "kernel_exit": report["kernel"]["exit_code"],
            "traces": report["scenario"]["left_trace"],
            "right_trace": report["scenario"]["right_trace"],
            "confirmed": report["confirmed_conclusions"],
            "lsp_ok": report["lsp_window"]["ok"] if report["lsp_window"] else None,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(rendered)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
