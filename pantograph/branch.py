"""
Branch combination for proof search that shares an unknown.

Consider a short existential exercise that reduces to two remaining goals
which both mention the same, still undetermined metavariable (the
*witness*). A Python driver may advance each goal on its own branch and only
later discover that the two successful segments require different witnesses.

:class:`BranchExplorer` drives this process on top of the ordinary
:class:`~pantograph.server.Server` tactic primitives. It distinguishes three
outcomes when combining two branches that started from the same split:

* ``CombineStatus.CONTINUES`` -- the branches agree on the witness and the
  combination can be proved further;
* ``CombineStatus.CONFLICT`` -- the branches each succeed individually but
  pin the shared unknown to incompatible witnesses;
* ``CombineStatus.CONSTRAINED`` -- the branches agree on the witness but the
  combination still leaves an explicit condition (an open goal) that has to
  be discharged before the proof is complete.

Failed combinations never destroy the original branches, which stay available
for another attempt. The explorer keeps at most a bounded number of
checkpoint states for each split so that many candidates growing from the same
two branches do not leak kernel memory.
"""
from .server import Server, ServerError
from .expr import GoalState, Goal, Site

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class CombineStatus(Enum):
    """
    Outcome of combining two branches that share an unknown.
    """
    CONTINUES = 1
    CONFLICT = 2
    CONSTRAINED = 3


@dataclass(frozen=True)
class WitnessAssignment:
    """
    A value assigned to a shared unknown inside a branch.

    `witness` is the pretty printed term substituted for the unknown, taken
    from the partially assembled root expression. `open` is true while the
    unknown is still an undetermined metavariable.
    """
    mvar: str
    witness: Optional[str]
    open: bool


@dataclass(frozen=True)
class CombineResult:
    """
    Result of attempting to combine two branches.

    * `status` classifies the combination (see :class:`CombineStatus`).
    * `state` is the combined goal state for `CONTINUES` / `CONSTRAINED`, and
      `None` on a conflict (the original branches remain usable).
    * `constraints` are the goals still left open by a `CONSTRAINED`
      combination so the pending condition is explicitly visible.
    * `assignments` records what each branch pinned the shared unknowns to.
    * `conflict` describes the clashing assignments when `status` is
      `CONFLICT`.
    """
    status: CombineStatus
    state: Optional[GoalState]
    constraints: list[Goal]
    assignments: tuple[WitnessAssignment, WitnessAssignment]
    conflict: Optional[str] = None

    @property
    def is_solved(self) -> bool:
        """
        True only when the combination produced a state with no remaining
        goals. A `CONSTRAINED` result is never reported as solved.
        """
        return (
            self.status == CombineStatus.CONTINUES
            and self.state is not None
            and self.state.is_solved
        )


@dataclass
class _Checkpoint:
    """
    A retained split state and the bookkeeping around it.
    """
    split: GoalState
    shared: set[str]
    branches: dict[int, GoalState]


class BranchExplorer:
    """
    Drive and combine proof branches that share an unknown.

    The explorer wraps a :class:`~pantograph.server.Server` and remembers a
    bounded number of *checkpoints*: split states from which several candidate
    branches may grow. When the checkpoint budget is exhausted the oldest
    checkpoint is released (its kernel state is garbage collected on the next
    :meth:`~pantograph.server.Server.gc`).
    """

    def __init__(self, server: Server, max_checkpoints: int = 8):
        if max_checkpoints < 1:
            raise ValueError("max_checkpoints must be at least 1")
        self.server = server
        self.max_checkpoints = max_checkpoints
        self._checkpoints: list[_Checkpoint] = []
        # Sibling-dependency information (used to find the shared unknown) is
        # only reported when the server prints dependent metavariables.
        if not server.options.get("printDependentMVars", False):
            server.run("options.set", {"printDependentMVars": True})
            server.options["printDependentMVars"] = True

    def open_split(self, split: GoalState) -> int:
        """
        Register `split` as a checkpoint and return its handle.

        The shared unknowns are derived from the sibling dependencies of the
        goals: a goal that another goal depends on stands for the common
        metavariable. Ordinary subgoals with no shared unknown yield an empty
        set and are still combinable through the regular continuation path.
        """
        shared = self._shared_mvars(split)
        checkpoint = _Checkpoint(split=split, shared=shared, branches={})
        self._checkpoints.append(checkpoint)
        self._enforce_limit()
        return len(self._checkpoints) - 1

    def _enforce_limit(self):
        while len(self._checkpoints) > self.max_checkpoints:
            stale = self._checkpoints.pop(0)
            self._release(stale)

    def _release(self, checkpoint: _Checkpoint):
        states = [checkpoint.split, *checkpoint.branches.values()]
        for state in states:
            if state.state_id not in self.server.to_remove_goal_states:
                self.server.to_remove_goal_states.append(state.state_id)

    def close(self, handle: int):
        """
        Release a checkpoint and every branch derived from it.
        """
        checkpoint = self._checkpoints[handle]
        self._release(checkpoint)
        del self._checkpoints[handle]

    @property
    def n_checkpoints(self) -> int:
        return len(self._checkpoints)

    @staticmethod
    def _shared_mvars(state: GoalState) -> set[str]:
        depended_on: set[int] = set()
        for goal in state.goals:
            if goal.sibling_dep:
                depended_on.update(goal.sibling_dep)
        return {state.goals[index].id for index in depended_on}

    def branch(self, handle: int, label: int) -> GoalState:
        """
        Return the recorded branch `label` of a checkpoint.

        Branches are created lazily by :meth:`advance`; this accessor raises
        if the label has not been produced yet.
        """
        checkpoint = self._checkpoints[handle]
        if label not in checkpoint.branches:
            raise KeyError(f"Unknown branch label {label}")
        return checkpoint.branches[label]

    def advance(
            self,
            handle: int,
            label: int,
            tactic,
            site: Site = Site(),
            seed: Optional[GoalState] = None) -> GoalState:
        """
        Apply `tactic` to branch `label`, creating the branch on first use.

        The tactic starts from the checkpoint split when the label is new.
        Supplying `seed` restarts the label from that state (typically the
        checkpoint split itself) instead of continuing its current state; this
        is how a failed combination is retried with a different witness.
        Otherwise successive calls continue from the branch's current state.
        The resulting state is remembered and returned.
        """
        checkpoint = self._checkpoints[handle]
        if seed is not None:
            current = seed
        else:
            current = checkpoint.branches.get(label, checkpoint.split)
        nxt = self.server.goal_tactic(current, tactic, site=site)
        checkpoint.branches[label] = nxt
        return nxt

    def reset_branch(self, handle: int, label: int) -> GoalState:
        """
        Restart branch `label` from the checkpoint split and return it.

        The previously recorded state for the label is dropped. This keeps the
        original split available as a fresh starting point after a conflict.
        """
        checkpoint = self._checkpoints[handle]
        checkpoint.branches[label] = checkpoint.split
        return checkpoint.split

    def _root_payload(self, state: GoalState) -> dict:
        return self.server.goal_print(state, root_expr=True)

    def assignments(self, state: GoalState, shared: set[str]) -> list[WitnessAssignment]:
        """
        Inspect how `state` assigns each shared unknown.

        An unknown still present in the root's `dependentMVars` is reported as
        open; otherwise the concrete substituted term is read from the root
        expression.
        """
        payload = self._root_payload(state)
        root = payload.get("root") or {}
        open_mvars = set(root.get("dependentMVars", []))
        root_pp = root.get("pp", "")
        result = []
        for mvar in sorted(shared):
            if mvar in open_mvars:
                result.append(WitnessAssignment(mvar=mvar, witness=None, open=True))
            else:
                result.append(WitnessAssignment(
                    mvar=mvar,
                    witness=self._read_witness(root_pp),
                    open=False,
                ))
        return result

    @staticmethod
    def _read_witness(root_pp: str) -> str:
        """
        Extract the term substituted for an existential witness.

        Once assigned, the unknown no longer appears by name. The existential
        root has the shape `Exists.intro <witness> <proof>`; the witness is
        the first top-level argument. Falls back to the full root expression
        when the shape cannot be recognised.
        """
        marker = "Exists.intro "
        if not root_pp.startswith(marker):
            return root_pp
        return _split_top_level(root_pp[len(marker):])[0].strip()

    def combine(self, handle: int, target_label: int, branch_label: int) -> CombineResult:
        """
        Combine two branches grown from the same checkpoint.

        `target_label` is the branch that continues after the combination and
        `branch_label` the one folded into it. Swapping the two labels yields
        the same status because the decision only depends on the witness
        assignments and the two branches' remaining goals.

        The three possible statuses are documented on :class:`CombineStatus`.
        A failed combination (conflict or unresolved constraint) leaves both
        recorded branches untouched and available for another attempt.
        """
        checkpoint = self._checkpoints[handle]
        target = checkpoint.branches[target_label]
        branch = checkpoint.branches[branch_label]
        shared = checkpoint.shared

        target_items = self.assignments(target, shared)
        branch_items = self.assignments(branch, shared)
        target_assign = {a.mvar: a for a in target_items}
        branch_assign = {a.mvar: a for a in branch_items}
        assignments = (
            self._summarize(target_items),
            self._summarize(branch_items),
        )

        conflict = self._detect_conflict(shared, target_assign, branch_assign)
        if conflict is not None:
            return CombineResult(
                status=CombineStatus.CONFLICT,
                state=None,
                constraints=[],
                assignments=assignments,
                conflict=conflict,
            )

        constraints = self._pending_constraints(target, branch)

        # The kernel's `goal.continue` only accepts a fully solved target. A
        # solved branch can absorb the other branch directly; otherwise the
        # union of the two branches' open goals is the explicit condition the
        # caller still has to discharge.
        solved_target, folded = self._solved_pair(target, branch)
        if solved_target is None:
            return CombineResult(
                status=CombineStatus.CONSTRAINED,
                state=target,
                constraints=constraints,
                assignments=assignments,
            )

        combined = self._kernel_continue(solved_target, folded)
        if combined is None or not combined.is_solved:
            return CombineResult(
                status=CombineStatus.CONSTRAINED,
                state=target,
                constraints=constraints,
                assignments=assignments,
            )
        return CombineResult(
            status=CombineStatus.CONTINUES,
            state=combined,
            constraints=[],
            assignments=assignments,
        )

    @staticmethod
    def _solved_pair(target: GoalState, branch: GoalState):
        if target.is_solved:
            return target, branch
        if branch.is_solved:
            return branch, target
        return None, None

    def complete(
            self,
            handle: int,
            label: int,
            tactics) -> GoalState:
        """
        Discharge the remaining goals of branch `label` with `tactics`.

        Each tactic is applied in order to the first open goal. This is the
        continuation path for a :class:`CombineStatus.CONSTRAINED` result,
        including adding an auxiliary lemma before invoking it. The branch is
        advanced in place and the solved state is returned.
        """
        checkpoint = self._checkpoints[handle]
        state = checkpoint.branches[label]
        for tactic in tactics:
            if state.is_solved:
                break
            state = self.server.goal_tactic(state, tactic, site=Site(goal_id=0))
            checkpoint.branches[label] = state
        return state

    @staticmethod
    def _summarize(items: list[WitnessAssignment]) -> WitnessAssignment:
        if not items:
            return WitnessAssignment(mvar="", witness=None, open=True)
        if len(items) == 1:
            return items[0]
        closed = [a.witness for a in items if not a.open]
        if len(closed) == len(items):
            return WitnessAssignment(
                mvar=",".join(a.mvar for a in items),
                witness="(" + ", ".join(closed) + ")",
                open=False,
            )
        return WitnessAssignment(
            mvar=",".join(a.mvar for a in items),
            witness=None,
            open=True,
        )

    @staticmethod
    def _detect_conflict(
            shared: set[str],
            target_assign: dict[str, WitnessAssignment],
            branch_assign: dict[str, WitnessAssignment]) -> Optional[str]:
        if not shared:
            return None
        for mvar in sorted(shared):
            left = target_assign.get(mvar)
            right = branch_assign.get(mvar)
            if left is None or right is None:
                continue
            if left.open or right.open:
                continue
            if left.witness != right.witness:
                return (
                    f"shared unknown {mvar} is assigned "
                    f"{left.witness} on the target branch but "
                    f"{right.witness} on the other branch"
                )
        return None

    def _kernel_continue(self, target: GoalState, branch: GoalState) -> Optional[GoalState]:
        try:
            return self.server.goal_continue(target, branch)
        except ServerError:
            return None

    def _pending_constraints(self, target: GoalState, branch: GoalState) -> list[Goal]:
        """
        Collect the goals that still block the combination.

        Both branches keep their own open goals; their union is the explicit
        condition a caller has to discharge. Duplicate goal ids are removed.
        """
        seen: set[str] = set()
        constraints: list[Goal] = []
        for state in (target, branch):
            for goal in state.goals:
                if goal.id not in seen:
                    seen.add(goal.id)
                    constraints.append(goal)
        return constraints


def _split_top_level(term: str) -> list[str]:
    """
    Split a whitespace separated application on top-level spaces, respecting
    parentheses and bracketed structure. Used to read the witness argument of
    an `Exists.intro` root.
    """
    parts: list[str] = []
    start = 0
    pairs = {"(": ")", "[": "]", "⟨": "⟩", "{": "}"}
    stack: list[str] = []
    for index, char in enumerate(term):
        if char in pairs:
            stack.append(pairs[char])
        elif stack and char == stack[-1]:
            stack.pop()
        elif char == " " and not stack:
            piece = term[start:index]
            if piece:
                parts.append(piece)
            start = index + 1
    tail = term[start:]
    if tail:
        parts.append(tail)
    return parts
