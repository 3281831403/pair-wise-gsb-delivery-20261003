"""
**Module:** `lean_interact.compare`

Semantic comparison of Lean proof states.

Pretty-printed goals are not a reliable notion of proof progress:

- Two branches may print identically up to hypothesis names while being the exact same
  provable goal (they are *interchangeable*).
- Two branches may print almost identically while using different local bindings or
  implicit instances, making them genuinely *different* goals.

This module compares the actual Lean goals of two proof states instead of their text.
For each goal it computes a closed statement (the goal target abstracted over its local
context) inside the Lean session, and classifies goal pairs as:

- `INTERCHANGEABLE`: the goals are alpha-equivalent (same statement up to binder names)
  or verified definitionally equal by the Lean kernel within the heartbeat budget;
- `DIFFERENT`: the kernel checked the pair and the statements are not definitionally equal;
- `UNKNOWN`: equivalence could not be established in this round (e.g. the heartbeat
  budget was exhausted, or a statement could not be re-elaborated).

How it works under the hood:

- The meta-program used for inspection lives outside `Init`, so proof states are first
  pickled and unpickled on top of an `import Lean` environment. The original proof
  states are never modified.
- Goal statements are alpha-invariant hashes, so explicitly renamed states compare
  equal without any further kernel call, and repeated comparisons are served from
  caches without replaying anything in the Lean session.
- Kernel checks run under a configurable heartbeat budget and restore the tactic state
  afterwards, so expensive definitions terminate without blocking the session and no
  unassigned metavariable gets bound as a side effect of comparing.

Example:
    ```python
    from lean_interact import AutoLeanServer, Command, LeanREPLConfig
    from lean_interact.compare import GoalComparator, GoalVerdict

    config = LeanREPLConfig()
    server = AutoLeanServer(config)

    r1 = server.run(Command(cmd="theorem t1 (a b : Nat) (h : a = b) : b = a := by sorry"))
    r2 = server.run(Command(cmd="theorem t2 (x y : Nat) (h : x = y) : y = x := by sorry"))

    comparator = GoalComparator(server)
    result = comparator.compare(r1.sorries[0].proof_state, r2.sorries[0].proof_state)
    assert result.verdict == GoalVerdict.INTERCHANGEABLE
    ```
"""

import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from enum import Enum
from os import PathLike
from pathlib import Path
from uuid import uuid4

from lean_interact.interface import (
    Command,
    CommandResponse,
    LeanError,
    PickleProofState,
    ProofStep,
    ProofStepResponse,
    UnpickleProofState,
)
from lean_interact.server import LeanServer

_MARKER = "GOALCMP|"

_IMPORT_LEAN_COMMAND = "import Lean"

_SETUP_DEFS_COMMAND = """
namespace LeanInteractGoalCmp

open Lean Elab Tactic Meta

/-- Closed statement of a goal: its type abstracted over the whole local context.
Auxiliary declarations (such as the self-reference to the declaration being elaborated)
are hidden from the goal display and excluded here as well. Binder names are kept, but
`Expr.hash` ignores them, so the hash is alpha-invariant. Let bindings are abstracted
with their values, so goals over different local bindings compare differently. -/
def stmtOfGoal (goal : MVarId) : MetaM Expr := do
  goal.withContext do
    let decl ← goal.getDecl
    let mut fvars := #[]
    for fid in decl.lctx.getFVarIds do
      let fdecl ← fid.getDecl
      unless fdecl.isAuxDecl do
        fvars := fvars.push (Expr.fvar fid)
    let ty ← instantiateMVars decl.type
    mkForallFVars fvars ty (usedLetOnly := false)

/-- Log one `GOALCMP|<hash>|<statement>` line per open goal. Purely observational. -/
def extract : TacticM Unit := do
  for goal in ← getGoals do
    let stmt ← stmtOfGoal goal
    let pp ← withOptions (·.setBool `pp.all true) (ppExpr stmt)
    logInfo m!"GOALCMP|{hash stmt}|{pp}"

/-- Re-elaborate a closed statement and check definitional equality within a heartbeat
budget. Runtime exceptions (heartbeat / recursion depth limits) are caught and reported
as `unknown` so the session is never blocked by an expensive comparison. -/
def elabAndCheck (stmtA : Expr) (stmtStr : String) (budget : Nat) : TacticM String := do
  Lean.tryCatchRuntimeEx
    (do
      match Parser.runParserCategory (← MonadEnv.getEnv) `term stmtStr with
      | .error err => return s!"parse_error|{err}"
      | .ok stx =>
        let stmtB ← elabTerm stx none
        let hb ← IO.getNumHeartbeats
        let res ← withTheReader Core.Context (fun ctx => { ctx with initHeartbeats := hb, maxHeartbeats := budget }) do
          withNewMCtxDepth (isDefEq stmtA stmtB)
        return s!"defeq|{res}")
    (fun e => return s!"unknown|{← e.toMessageData.toString}")

/-- Compare goal `idx` of the current state against a serialized statement.
The tactic state is saved and restored, so no metavariable is assigned and no goal is
modified as a side effect of the comparison. -/
def check (idx : Nat) (stmtStr : String) (budget : Nat) : TacticM Unit := do
  match (← getGoals)[idx]? with
  | none => logInfo "GOALCMP|nogoal"
  | some goal =>
    let saved ← saveState
    let result ← try
      let stmtA ← stmtOfGoal goal
      elabAndCheck stmtA stmtStr budget
    catch e =>
      pure s!"error|{← e.toMessageData.toString}"
    saved.restore
    logInfo s!"GOALCMP|{result}"

end LeanInteractGoalCmp
"""

_EXTRACT_TACTIC = "run_tac LeanInteractGoalCmp.extract"


def _check_tactic(goal_index: int, statement: str, heartbeats: int) -> str:
    # `json.dumps` produces a string literal whose escaping is compatible with Lean
    # string literals for the characters that can occur in pretty-printed statements.
    stmt_literal = json.dumps(statement, ensure_ascii=False)
    return f"run_tac LeanInteractGoalCmp.check {goal_index} {stmt_literal} {heartbeats}"


class GoalVerdict(str, Enum):
    """Verdict of a goal or proof state comparison."""

    INTERCHANGEABLE = "interchangeable"
    """The goals are the same provable goal: alpha-equivalent, or verified definitionally equal by the kernel."""

    DIFFERENT = "different"
    """The goals were checked by the kernel and are not definitionally equal."""

    UNKNOWN = "unknown"
    """Equivalence could not be established in this round (e.g. heartbeat budget exhausted)."""


@dataclass(frozen=True)
class GoalSignature:
    """Semantic signature of a single goal of a proof state."""

    index: int
    """Position of the goal in the goal list of its proof state."""

    goal: str
    """Pretty-printed goal as returned by the Lean server."""

    hash: int
    """Alpha-invariant structural hash of the closed goal statement."""

    statement: str
    """Closed statement of the goal (target abstracted over its local context), fully explicit."""


@dataclass(frozen=True)
class GoalMatch:
    """Result of comparing one goal of state A with one goal of state B."""

    goal_a: int | None
    """Position of the goal in state A, or `None` if this entry is an unmatched goal of B."""

    goal_b: int | None
    """Position of the goal in state B, or `None` if this entry is an unmatched goal of A."""

    verdict: GoalVerdict

    via: str
    """How the verdict was established: `"alpha"` (hash equality), `"kernel"` (definitional equality check), or `"none"`."""

    detail: str = ""
    """Additional information, e.g. the reason for an `UNKNOWN` verdict."""


@dataclass
class StateComparison:
    """Result of comparing two proof states."""

    verdict: GoalVerdict
    """Overall verdict: `INTERCHANGEABLE` if all goals of both states could be matched,
    `UNKNOWN` if some goal could not be classified, otherwise `DIFFERENT`."""

    matches: list[GoalMatch] = field(default_factory=list)
    """Per-goal comparison results, including unmatched goals (with the other side set to `None`)."""

    open_goals_a: list[int] = field(default_factory=list)
    """Positions of the goals of state A that remain unmatched."""

    open_goals_b: list[int] = field(default_factory=list)
    """Positions of the goals of state B that remain unmatched."""

    goals_a: list[GoalSignature] = field(default_factory=list)
    """Signatures of the goals of state A."""

    goals_b: list[GoalSignature] = field(default_factory=list)
    """Signatures of the goals of state B."""


class GoalComparator:
    """
    Compares Lean proof states semantically on a given Lean server.

    The comparator maintains caches so that repeated comparisons — in particular of
    explicitly renamed states, which share alpha-invariant hashes — do not replay
    anything in the Lean session.

    Args:
        server: The Lean server hosting the proof states to compare.
        heartbeats: Heartbeat budget (in thousands, like `maxHeartbeats`) for each kernel
            definitional-equality check. When the budget is exceeded, the comparison of
            that goal pair ends with `UNKNOWN` instead of blocking the session.
        timeout: Timeout in seconds for each individual Lean server request.
        work_dir: Existing directory used for temporary proof state pickle files.
            Defaults to the system temporary directory. The directory must be writable
            by the Lean server process and is not created by the comparator.
        verbose: Whether to print additional information.
    """

    def __init__(
        self,
        server: LeanServer,
        *,
        heartbeats: int = 200000,
        timeout: float | None = None,
        work_dir: str | PathLike | None = None,
        verbose: bool = False,
    ):
        self._server = server
        self._heartbeats = heartbeats
        self._timeout = timeout
        self._verbose = verbose
        self._work_dir = Path(work_dir) if work_dir is not None else Path(tempfile.gettempdir())
        self._pickle_prefix = f"goalcmp_{os.getpid()}_{uuid4().hex[:12]}"
        self._lock = threading.RLock()
        self._setup_env: int | None = None
        self._lifted_states: dict[int, int] = {}
        self._signatures: dict[int, list[GoalSignature]] = {}
        self._pair_cache: dict[tuple[str, str], tuple[GoalVerdict, str, str]] = {}
        self._pickle_counter = 0

    def _run(self, request, expect: type[CommandResponse] | type[ProofStepResponse]):
        response = self._server.run(request, verbose=self._verbose, timeout=self._timeout)
        if isinstance(response, LeanError):
            raise RuntimeError(f"Lean server error while running {type(request).__name__}: {response.message}")
        if not isinstance(response, expect):
            raise RuntimeError(f"Unexpected response type {type(response).__name__} for {type(request).__name__}")
        return response

    def _ensure_setup(self) -> int:
        """Set up the `import Lean` environment holding the meta-program, once per comparator."""
        with self._lock:
            if self._setup_env is not None:
                return self._setup_env
            response = self._run(Command(cmd=_IMPORT_LEAN_COMMAND), CommandResponse)
            response = self._run(Command(cmd=_SETUP_DEFS_COMMAND, env=response.env), CommandResponse)
            if response.has_errors():
                raise RuntimeError(
                    "Failed to set up the goal comparison environment:\n"
                    + "\n".join(msg.data for msg in response.get_errors())
                )
            self._setup_env = response.env
            return self._setup_env

    def _lift_state(self, proof_state: int) -> int:
        """
        Return a copy of `proof_state` living in the `import Lean` environment, so that the
        inspection meta-program can run on it. The original proof state is left untouched.
        """
        with self._lock:
            if proof_state in self._lifted_states:
                return self._lifted_states[proof_state]
            env = self._ensure_setup()
            self._pickle_counter += 1
            pickle_file = self._work_dir / f"{self._pickle_prefix}_{self._pickle_counter}.olean"
            self._run(PickleProofState(proof_state=proof_state, pickle_to=str(pickle_file)), ProofStepResponse)
            response = self._run(
                UnpickleProofState(unpickle_proof_state_from=str(pickle_file), env=env), ProofStepResponse
            )
            try:
                pickle_file.unlink()
            except OSError:
                pass
            self._lifted_states[proof_state] = response.proof_state
            return response.proof_state

    @staticmethod
    def _parse_payloads(response: ProofStepResponse) -> list[str]:
        return [msg.data[len(_MARKER) :] for msg in response.messages if msg.data.startswith(_MARKER)]

    def signatures(self, proof_state: int) -> list[GoalSignature]:
        """
        Compute the semantic signature of every open goal of a proof state.

        Args:
            proof_state: The proof state id, as returned by the Lean server.

        Returns:
            One `GoalSignature` per open goal, in goal order. Results are cached.
        """
        with self._lock:
            if proof_state in self._signatures:
                return self._signatures[proof_state]
            lifted = self._lift_state(proof_state)
            response = self._run(ProofStep(proof_state=lifted, tactic=_EXTRACT_TACTIC), ProofStepResponse)
            payloads = self._parse_payloads(response)
            if len(payloads) != len(response.goals):
                raise RuntimeError(
                    f"Failed to extract goal signatures: got {len(payloads)} signatures for {len(response.goals)} goals."
                )
            signatures = []
            for index, (payload, goal) in enumerate(zip(payloads, response.goals)):
                hash_str, _, statement = payload.partition("|")
                signatures.append(
                    GoalSignature(index=index, goal=goal, hash=int(hash_str), statement=statement.strip())
                )
            self._signatures[proof_state] = signatures
            return signatures

    def _kernel_compare(self, lifted_a: int, goal_a: GoalSignature, goal_b: GoalSignature) -> GoalMatch:
        """Kernel-level comparison of a goal pair, with caching in both argument orders."""
        key = (goal_a.statement, goal_b.statement)
        with self._lock:
            cached = self._pair_cache.get(key)
        if cached is None:
            tactic = _check_tactic(goal_a.index, goal_b.statement, self._heartbeats)
            response = self._run(ProofStep(proof_state=lifted_a, tactic=tactic), ProofStepResponse)
            payloads = self._parse_payloads(response)
            if len(payloads) != 1:
                raise RuntimeError(f"Failed to compare goals: unexpected response payloads {payloads!r}.")
            payload = payloads[0]
            status, _, detail = payload.partition("|")
            if status == "defeq" and detail.strip() == "true":
                cached = (GoalVerdict.INTERCHANGEABLE, "kernel", "")
            elif status == "defeq":
                cached = (GoalVerdict.DIFFERENT, "kernel", "")
            else:
                cached = (GoalVerdict.UNKNOWN, "none", f"{status}: {detail}".strip())
            with self._lock:
                self._pair_cache[key] = cached
                self._pair_cache[(key[1], key[0])] = cached
        verdict, via, detail = cached
        return GoalMatch(goal_a=goal_a.index, goal_b=goal_b.index, verdict=verdict, via=via, detail=detail)

    def compare(self, proof_state_a: int, proof_state_b: int) -> StateComparison:
        """
        Compare two proof states semantically.

        Goals are first matched across states by alpha-invariant hash (no kernel call),
        then remaining goals are checked pairwise for definitional equality under the
        heartbeat budget. The comparison is symmetric: swapping the two states yields the
        same overall verdict.

        Args:
            proof_state_a: First proof state id, as returned by the Lean server.
            proof_state_b: Second proof state id, as returned by the Lean server.

        Returns:
            A `StateComparison` with the overall verdict, per-goal matches, and the
            positions of the goals that remain open (unmatched) on each side.
        """
        goals_a = self.signatures(proof_state_a)
        goals_b = self.signatures(proof_state_b)
        lifted_a = self._lift_state(proof_state_a)

        matches: list[GoalMatch] = []
        used_b: set[int] = set()

        # Pass 1: alpha-equivalence via hash equality, no Lean server interaction.
        remaining_a: list[GoalSignature] = []
        for goal_a in goals_a:
            found = next((g for g in goals_b if g.index not in used_b and g.hash == goal_a.hash), None)
            if found is not None:
                used_b.add(found.index)
                matches.append(
                    GoalMatch(goal_a=goal_a.index, goal_b=found.index, verdict=GoalVerdict.INTERCHANGEABLE, via="alpha")
                )
            else:
                remaining_a.append(goal_a)

        # Pass 2: kernel definitional-equality checks under the heartbeat budget.
        has_unknown = False
        unmatched_a: list[GoalSignature] = []
        for goal_a in remaining_a:
            matched = None
            saw_unknown = False
            unknown_detail = ""
            for goal_b in goals_b:
                if goal_b.index in used_b:
                    continue
                match = self._kernel_compare(lifted_a, goal_a, goal_b)
                if match.verdict == GoalVerdict.INTERCHANGEABLE:
                    matched = match
                    break
                if match.verdict == GoalVerdict.UNKNOWN:
                    saw_unknown = True
                    unknown_detail = match.detail
            if matched is not None:
                used_b.add(matched.goal_b)
                matches.append(matched)
            else:
                unmatched_a.append(goal_a)
                has_unknown = has_unknown or saw_unknown
                matches.append(
                    GoalMatch(
                        goal_a=goal_a.index,
                        goal_b=None,
                        verdict=GoalVerdict.UNKNOWN if saw_unknown else GoalVerdict.DIFFERENT,
                        via="none",
                        detail=unknown_detail,
                    )
                )

        open_goals_a = [goal.index for goal in unmatched_a]
        open_goals_b = [goal.index for goal in goals_b if goal.index not in used_b]
        for index in open_goals_b:
            matches.append(GoalMatch(goal_a=None, goal_b=index, verdict=GoalVerdict.DIFFERENT, via="none"))

        if not open_goals_a and not open_goals_b:
            verdict = GoalVerdict.INTERCHANGEABLE
        elif has_unknown:
            verdict = GoalVerdict.UNKNOWN
        else:
            verdict = GoalVerdict.DIFFERENT

        return StateComparison(
            verdict=verdict,
            matches=matches,
            open_goals_a=open_goals_a,
            open_goals_b=open_goals_b,
            goals_a=goals_a,
            goals_b=goals_b,
        )

    def clear_caches(self) -> None:
        """Clear all caches (lifted states, goal signatures, and pairwise verdicts).

        Call this if the Lean server was restarted, since all REPL-side state ids
        become invalid after a restart.
        """
        with self._lock:
            self._lifted_states.clear()
            self._signatures.clear()
            self._pair_cache.clear()
            self._setup_env = None


def compare_proof_states(
    server: LeanServer,
    proof_state_a: int,
    proof_state_b: int,
    *,
    heartbeats: int = 200000,
    timeout: float | None = None,
    verbose: bool = False,
) -> StateComparison:
    """
    Compare two proof states semantically. Convenience wrapper around `GoalComparator`.

    Note:
        Prefer reusing a `GoalComparator` instance when comparing many states: it caches
        the setup environment, goal signatures, and pairwise verdicts, avoiding repeated
        work in the Lean session.
    """
    comparator = GoalComparator(server, heartbeats=heartbeats, timeout=timeout, verbose=verbose)
    return comparator.compare(proof_state_a, proof_state_b)

