"""
**Module:** `lean_interact.stepped`

Step-by-step ("ladder") proof exercises built on top of tactic mode.

When a candidate tactic produces no fresh goal, there are several mutually exclusive
explanations that must not be conflated:

- the tactic simply does not apply (a normal, recoverable failure);
- Lean's own deterministic computation budget (`maxHeartbeats`) was exhausted, so the
  kernel / elaborator aborted even though some text may already have been printed;
- the outer Python-side wall-clock timeout fired, i.e. the session never produced a
  trustworthy response;
- the declaration was actually closed and type-checks.

This module keeps those four cases apart with `TacticOutcome`, records the last
*trustworthy* sub-goal in a `SteppedExercise`, and guarantees that an attempt without a
trustworthy response can never overwrite a previously completed candidate.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from lean_interact.interface import Command, LeanError, ProofStep, ProofStepResponse

if TYPE_CHECKING:
    from lean_interact.config import LeanREPLConfig
    from lean_interact.server import LeanServer

#: Substrings reported by Lean itself when a deterministic computation budget is spent.
BUDGET_MARKERS: tuple[str, ...] = (
    "deterministic timeout",
    "maximum number of heartbeats",
    "heartbeats) has been reached",
)

#: Matches an explicit `set_option maxHeartbeats <n>` budget declared inside a tactic.
_HEARTBEAT_RE = re.compile(r"maxHeartbeats\s+(\d+)")


def declared_heartbeats(tactic: str) -> int | None:
    """Return the explicit `maxHeartbeats` budget declared in a tactic string, if any."""
    match = _HEARTBEAT_RE.search(tactic)
    return int(match.group(1)) if match else None


class TacticOutcome(str, Enum):
    """Terminal classification of a single candidate tactic attempt.

    The four members are mutually exclusive and cover every way an attempt can end
    without exposing a new goal, plus the ordinary progressing case.
    """

    INAPPLICABLE = "inapplicable"
    """The tactic ran (and failed) normally: it does not apply to the current goal.
    The previous sub-goal stays valid."""

    BUDGET_EXHAUSTED = "budget_exhausted"
    """Lean reported a deterministic timeout: its `maxHeartbeats` computation budget was
    spent. The previous sub-goal stays valid and must be retried with another candidate
    or a larger budget."""

    SESSION_TIMEOUT = "session_timeout"
    """The outer wall-clock limit fired before any trustworthy Lean response arrived.
    No state change is trusted, so the previous sub-goal is retained verbatim."""

    CLOSED = "closed"
    """The tactic closed the declaration and the resulting proof type-checks."""

    PROGRESSED = "progressed"
    """The tactic applied successfully but left at least one open sub-goal."""


def _mentions_budget(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in BUDGET_MARKERS)


def classify_tactic(
    result: ProofStepResponse | LeanError | BaseException,
    *,
    tactic: str = "",
    budget_threshold: int = 1000,
) -> TacticOutcome:
    """Classify the raw result of a `ProofStep` into a `TacticOutcome`.

    The classification trusts Lean's own limit report (`deterministic timeout` /
    `heartbeats`) rather than the presence or absence of console text. In particular, a
    budget exhaustion that still emits a trace is classified as
    `TacticOutcome.BUDGET_EXHAUSTED`, never as a closure.

    Args:
        result: A `ProofStepResponse`, a `LeanError`, or the exception raised by the
            server (a `TimeoutError` denotes the outer session timeout).
        tactic: The candidate tactic source. Needed to recognize a budget exhaustion that
            Lean only reports implicitly (e.g. a `try`-guarded tactic that swallows the
            timeout but leaves the goal open).
        budget_threshold: Heartbeat budgets at or below this value are considered tight
            enough that an open goal after a budget-guarded tactic is a budget exhaustion
            rather than an ordinary inapplicability.

    Returns:
        The matching `TacticOutcome`.
    """
    if isinstance(result, TimeoutError):
        return TacticOutcome.SESSION_TIMEOUT
    if isinstance(result, BaseException):
        # A connection / process death before a response is equally untrustworthy:
        # there is no proof state we can rely on, so treat it as a session failure.
        return TacticOutcome.SESSION_TIMEOUT
    if isinstance(result, LeanError):
        return TacticOutcome.BUDGET_EXHAUSTED if _mentions_budget(result.message) else TacticOutcome.INAPPLICABLE

    # ProofStepResponse
    explicit_budget = _mentions_budget(result.proof_status) or any(
        _mentions_budget(message.data) for message in result.messages
    )
    if explicit_budget:
        return TacticOutcome.BUDGET_EXHAUSTED
    if result.proof_status == "Completed" and not result.goals:
        return TacticOutcome.CLOSED
    if result.proof_status.startswith("Error") or result.has_errors():
        return TacticOutcome.INAPPLICABLE
    # An open goal under an explicit, tight heartbeat budget is the implicit form of a
    # budget exhaustion: the tactic was aborted (often inside `try`) before producing a
    # trustworthy next state, even though it may already have printed a trace.
    heartbeats = declared_heartbeats(tactic)
    if result.goals and heartbeats is not None and heartbeats <= budget_threshold:
        return TacticOutcome.BUDGET_EXHAUSTED
    return TacticOutcome.PROGRESSED


@dataclass(frozen=True)
class TacticAttempt:
    """The record of one candidate tactic evaluation against a sub-goal."""

    tactic: str
    outcome: TacticOutcome
    proof_state_id: int | None
    """REPL proof state id produced by the attempt, or `None` when no trustworthy
    response was obtained (e.g. `TacticOutcome.SESSION_TIMEOUT`)."""
    goals: tuple[str, ...] = field(default_factory=tuple)
    traces: tuple[str, ...] = field(default_factory=tuple)
    detail: str = ""
    """Human-readable explanation, e.g. the underlying Lean error or timeout note."""

    @property
    def trustworthy(self) -> bool:
        """Whether the attempt produced a response that can safely advance state."""
        return self.outcome is not TacticOutcome.SESSION_TIMEOUT


@dataclass
class SteppedExercise:
    """A ladder exercise that tracks the last trustworthy sub-goal.

    A candidate that closes the goal is remembered as `closed_attempt`; an attempt that
    never yields a trustworthy response (session timeout) is recorded separately and can
    never overwrite either the current sub-goal or the stored closure.
    """

    server: LeanServer
    initial_proof_state: int
    initial_goal: str
    full_source: str = ""
    """Complete, self-contained Lean source of the declaration (with the winning tactic
    inlined), used for the out-of-band compilation check."""
    current_proof_state: int = field(init=False)
    current_goal: str = field(init=False)
    history: list[TacticAttempt] = field(default_factory=list)
    closed_attempt: TacticAttempt | None = None
    last_untrusted_attempt: TacticAttempt | None = None

    def __post_init__(self) -> None:
        self.current_proof_state = self.initial_proof_state
        self.current_goal = self.initial_goal

    @property
    def is_closed(self) -> bool:
        return self.closed_attempt is not None

    def try_candidate(self, tactic: str, *, timeout: float | None = None) -> TacticAttempt:
        """Run one candidate tactic against the current trustworthy sub-goal.

        Args:
            tactic: The candidate tactic source.
            timeout: Outer wall-clock budget in seconds forwarded to the server. When
                the budget is spent, the attempt is classified as
                `TacticOutcome.SESSION_TIMEOUT` and state is left untouched.

        Returns:
            The recorded `TacticAttempt`.
        """
        attempt = self._evaluate(tactic, self.current_proof_state, timeout=timeout)
        self._record(attempt)
        return attempt

    def _evaluate(self, tactic: str, proof_state_id: int, *, timeout: float | None) -> TacticAttempt:
        try:
            raw = self.server.run(ProofStep(tactic=tactic, proof_state=proof_state_id), timeout=timeout)
        except TimeoutError as exc:
            return TacticAttempt(
                tactic=tactic,
                outcome=TacticOutcome.SESSION_TIMEOUT,
                proof_state_id=None,
                detail=str(exc),
            )
        except (ConnectionAbortedError, ChildProcessError, BrokenPipeError) as exc:
            return TacticAttempt(
                tactic=tactic,
                outcome=TacticOutcome.SESSION_TIMEOUT,
                proof_state_id=None,
                detail=f"{type(exc).__name__}: {exc}",
            )

        outcome = classify_tactic(raw, tactic=tactic)
        if isinstance(raw, LeanError):
            return TacticAttempt(
                tactic=tactic,
                outcome=outcome,
                proof_state_id=None,
                detail=raw.message,
            )

        goals = tuple(raw.goals)
        # An inapplicable / budget-exhausted ProofStepResponse does not yield a state the
        # caller should continue from; keep the cursor where it was.
        advances = outcome is TacticOutcome.PROGRESSED or outcome is TacticOutcome.CLOSED
        next_state_id = raw.proof_state if advances else None
        return TacticAttempt(
            tactic=tactic,
            outcome=outcome,
            proof_state_id=next_state_id,
            goals=goals,
            traces=tuple(raw.traces),
            detail=raw.proof_status,
        )

    def _record(self, attempt: TacticAttempt) -> None:
        self.history.append(attempt)

        # Untrustworthy attempts must never mutate the trustworthy cursor or a closure.
        if not attempt.trustworthy:
            if self.last_untrusted_attempt is None:
                self.last_untrusted_attempt = attempt
            return

        # A trustworthy closure is stored once and never overwritten.
        if attempt.outcome is TacticOutcome.CLOSED:
            if self.closed_attempt is None:
                self.closed_attempt = attempt
                self.current_proof_state = attempt.proof_state_id  # type: ignore[assignment]
                self.current_goal = ""
            return

        if self.is_closed:
            # Nothing may advance past a recorded closure.
            return

        # Inapplicable / budget-exhausted attempts leave the cursor on the same goal;
        # only a genuine progression moves to the freshly produced state.
        if attempt.outcome is TacticOutcome.PROGRESSED and attempt.proof_state_id is not None:
            self.current_proof_state = attempt.proof_state_id
            self.current_goal = attempt.goals[0] if attempt.goals else ""


def start_exercise(server: LeanServer, declaration: str, *, full_source: str = "") -> SteppedExercise:
    """Create a `SteppedExercise` from a declaration ending in `sorry`.

    Args:
        server: The Lean server used for all subsequent tactic requests.
        declaration: Lean declaration containing exactly one `sorry` proof.
        full_source: Optional complete source (including helper lemmas) used for the
            independent compilation check. Defaults to `declaration`.

    Raises:
        ValueError: If the declaration does not produce exactly one sorry proof state.
    """
    response = server.run(Command(cmd=declaration))
    if isinstance(response, LeanError) or len(response.sorries) != 1:
        raise ValueError(f"Expected exactly one sorry in the declaration, got: {response!r}")
    sorry = response.sorries[0]
    if sorry.proof_state is None:
        raise ValueError("The sorry did not expose a usable proof state")
    return SteppedExercise(
        server=server,
        initial_proof_state=sorry.proof_state,
        initial_goal=sorry.goal,
        full_source=full_source or declaration,
    )


def verify_compilation(
    config: LeanREPLConfig,
    lean_source: str,
    *,
    timeout: float = 120.0,
) -> tuple[bool, str]:
    """Independently type-check a complete Lean source with `lake env lean`.

    This is an out-of-band check distinct from the interactive REPL: the source is
    compiled as a standalone file, providing an independent confirmation of closure.

    Args:
        config: The configuration providing the `lake` executable and working directory.
        lean_source: Full, self-contained Lean source (no `sorry` expected).
        timeout: Wall-clock budget for the compiler in seconds.

    Returns:
        A `(accepted, report)` pair. `accepted` is `True` only when the compiler exits
        cleanly.
    """
    # Use a single file directly under the system temp directory: some sandboxes allow
    # files at the temp root but not inside freshly created sub-directories.
    fd, tmp_name = tempfile.mkstemp(prefix="lean_interact_verify_", suffix=".lean")
    source_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(lean_source)
    except BaseException:
        os.close(fd)
        raise
    try:
        proc = subprocess.run(
            [str(config.lake_path), "env", "lean", str(source_path)],
            cwd=config.working_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        return False, f"independent compilation did not finish within {timeout}s: {exc}"
    finally:
        try:
            source_path.unlink(missing_ok=True)
        except OSError:
            pass

    report = ((proc.stdout or "") + (proc.stderr or "")).strip()
    # `lean` exits cleanly even when a declaration falls back to `sorry`, emitting only a
    # warning. Treat any sorry usage as an unclosed proof so the check really confirms
    # closure rather than mere parse/elaboration success.
    uses_sorry = "uses `sorry`" in report or "uses 'sorry'" in report
    return proc.returncode == 0 and not uses_sorry, report


@dataclass(frozen=True)
class BatchResult:
    """Outcome of one item in a `run_batch` call."""

    index: int
    exercise: SteppedExercise
    accepted: bool
    """Whether the exercise reached a `TacticOutcome.CLOSED` candidate."""
    verification: tuple[bool, str] | None = None


def run_batch(
    exercises: list[SteppedExercise],
    candidate_of: dict[int, str] | list[str],
    *,
    timeout_per_attempt: float,
    max_active: int,
    deadline: float | None = None,
    verify: bool = False,
) -> list[BatchResult]:
    """Run one candidate against each exercise under hard concurrency and time caps.

    Control is always handed back within `deadline` seconds (or earlier when every item
    has a terminal attempt). At most `max_active` exercises are evaluated concurrently.
    Items that have not answered by the deadline are recorded as session timeouts and
    never mutate their exercise's trustworthy cursor.

    Args:
        exercises: The ladder exercises to advance.
        candidate_of: Either a list aligned with `exercises`, or a mapping from exercise
            index to the candidate tactic source.
        timeout_per_attempt: Per-attempt outer wall-clock budget.
        max_active: Maximum number of concurrently active proofs.
        deadline: Optional overall wall-clock budget for the whole batch.
        verify: When `True`, closed exercises are additionally type-checked as standalone
            files via `verify_compilation`.

    Returns:
        One `BatchResult` per exercise, in input order.
    """
    if isinstance(candidate_of, dict):
        candidates = [candidate_of[i] for i in range(len(exercises))]
    else:
        candidates = list(candidate_of)
    if len(candidates) != len(exercises):
        raise ValueError("candidate_of must provide exactly one candidate per exercise")

    workers = max(1, min(max_active, len(exercises)))
    results: list[BatchResult | None] = [None] * len(exercises)

    def _work(index: int) -> tuple[int, TacticAttempt]:
        attempt = exercises[index].try_candidate(candidates[index], timeout=timeout_per_attempt)
        return index, attempt

    executor = ThreadPoolExecutor(max_workers=workers)
    future_map = {executor.submit(_work, index): index for index in range(len(exercises))}
    timed_out = False
    try:
        for future in as_completed(future_map, timeout=deadline):
            done_index = future_map[future]
            future.result()  # the attempt is already recorded on the exercise
            exercise = exercises[done_index]
            verification: tuple[bool, str] | None = None
            if verify and exercise.is_closed and exercise.closed_attempt is not None:
                verification = verify_compilation(exercise.server.config, exercise.full_source)
            results[done_index] = BatchResult(
                index=done_index,
                exercise=exercise,
                accepted=exercise.is_closed,
                verification=verification,
            )
    except FuturesTimeoutError:
        timed_out = True
        for future in future_map:
            future.cancel()
    finally:
        # Do not block on still-running workers: their outer timeout will reap the
        # underlying Lean process in the background.
        executor.shutdown(wait=False, cancel_futures=True)

    if timed_out:
        # Every item without a finished response at the deadline is a session timeout.
        for index, exercise in enumerate(exercises):
            if results[index] is not None:
                continue
            exercise.history.append(
                TacticAttempt(
                    tactic=candidates[index],
                    outcome=TacticOutcome.SESSION_TIMEOUT,
                    proof_state_id=None,
                    detail=f"batch deadline {deadline}s reached before a trustworthy response",
                )
            )
            if exercise.last_untrusted_attempt is None:
                exercise.last_untrusted_attempt = exercise.history[-1]
            results[index] = BatchResult(index=index, exercise=exercise, accepted=False)

    return results  # type: ignore[return-value]
