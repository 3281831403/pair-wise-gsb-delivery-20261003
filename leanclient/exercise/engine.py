"""Pure-Python engine that explains one small type-class resolution attempt.

The engine models the part of Lean's type-class resolution the exercise tool
has to account for: a goal is an *indexed* type-class application (a class
name plus concrete index arguments), candidates are instance declarations
ordered by priority, local declarations shadow global ones inside a scope, and
resolution is a depth-first search over candidate premises with a finite
budget.

Goals that merely share a class name never compare equal: ``Solve 4`` and
``Solve 7`` are distinct :class:`GoalKey` values from creation.  A cycle on
one index is therefore never reported against another index, an unrelated
same-name revisit is not a cycle, and revisiting a candidate reports only the
parameterised goal that candidate actually returned to.

The search is an explicit-stack depth-first traversal.  Every frame records
the edges it added so that a failed candidate can roll its own edges back
while a fully failed branch retains the complete chain of premises it
necessarily depended on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable


class ResolutionStatus(str, Enum):
    """The four outcomes a single exercise round must distinguish."""

    SOLVED = "solved"
    """A fully closed piece of evidence was produced and recorded."""

    PREMISE_MISMATCH = "premise_mismatch"
    """A candidate matched the head but a premise could not be closed."""

    NO_INSTANCE = "no_instance"
    """No candidate is in scope for the parameterised goal."""

    BUDGET_EXHAUSTED = "budget_exhausted"
    """The search spent its budget before closing or disproving the goal."""


@dataclass(frozen=True)
class GoalKey:
    """A type-class goal identified by class name *and* every index.

    Two goals with the same ``type_name`` but different ``indices`` never
    compare equal, which keeps unrelated same-name visits apart.
    """

    type_name: str
    indices: tuple[str, ...]

    @classmethod
    def of(cls, type_name: str, indices: Iterable[str]) -> "GoalKey":
        return cls(type_name=type_name, indices=tuple(str(i) for i in indices))

    def render(self) -> str:
        return f"{self.type_name} {' '.join(self.indices)}".strip()


@dataclass(frozen=True)
class InstanceCandidate:
    """One instance declaration that may close a goal of ``head_name``.

    Attributes:
        name: The instance declaration name (the evidence head).
        head_name: Type-class name this instance produces.
        head_indices: Concrete indices the instance head claims.
        premises: Parameterised goals this instance requires as inputs.
        priority: Higher priority candidates are tried first.
        local: Whether the candidate comes from a local declaration.
    """

    name: str
    head_name: str
    head_indices: tuple[str, ...]
    premises: tuple[GoalKey, ...] = ()
    priority: int = 100
    local: bool = False

    def head_key(self) -> GoalKey:
        return GoalKey(type_name=self.head_name, indices=self.head_indices)


@dataclass(frozen=True)
class ResolutionBudget:
    """Limits on the work a single resolution attempt may perform."""

    max_steps: int = 256
    max_depth: int = 32

    def __post_init__(self) -> None:
        if self.max_steps < 1 or self.max_depth < 1:
            raise ValueError("budget limits must be positive")


@dataclass(frozen=True)
class DependencyEdge:
    """One edge in the path the search actually followed."""

    goal: GoalKey
    candidate: str
    premise: GoalKey


@dataclass(frozen=True)
class ResolvedEvidence:
    """The explainable conclusion of resolving one goal.

    For a solved goal ``evidence`` names the closed instance and
    ``dependency_path`` records every edge used to build it.  For a failed
    goal ``evidence`` is ``None`` and ``dependency_path`` is the complete
    chain of *necessary* dependencies reached on the branch that could not
    close.
    """

    goal: GoalKey
    status: ResolutionStatus
    evidence: str | None
    dependency_path: tuple[DependencyEdge, ...]
    steps_used: int
    revisited_goal: GoalKey | None = None
    detail: str = ""

    @property
    def is_solved(self) -> bool:
        return self.status is ResolutionStatus.SOLVED

    def necessary_dependencies(self) -> tuple[GoalKey, ...]:
        """Distinct goals the failing branch could not avoid depending on."""
        ordered: list[GoalKey] = []
        for edge in self.dependency_path:
            if edge.premise not in ordered:
                ordered.append(edge.premise)
        return tuple(ordered)


@dataclass
class _Frame:
    """One suspended goal on the explicit DFS stack."""

    goal: GoalKey
    candidates: list[InstanceCandidate]
    candidate_index: int = 0
    premise_index: int = 0
    edges_added: list[DependencyEdge] = field(default_factory=list)


@dataclass
class _Search:
    root: GoalKey
    budget: ResolutionBudget
    stack: list[_Frame]
    edges: list[DependencyEdge]
    steps: int = 0
    revisited: GoalKey | None = None
    deepest_path: tuple[DependencyEdge, ...] = ()

    def frame(self) -> _Frame:
        return self.stack[-1]

    def active_goals(self) -> set[GoalKey]:
        return {frame.goal for frame in self.stack}

    def snapshot(self) -> tuple[DependencyEdge, ...]:
        return tuple(self.edges)

    def remember_deepest(self) -> None:
        if len(self.edges) > len(self.deepest_path):
            self.deepest_path = tuple(self.edges)

    def budget_result(self, detail: str) -> ResolvedEvidence:
        return ResolvedEvidence(
            goal=self.root,
            status=ResolutionStatus.BUDGET_EXHAUSTED,
            evidence=None,
            dependency_path=self.snapshot(),
            steps_used=self.steps,
            revisited_goal=self.revisited,
            detail=detail,
        )


class Resolver:
    """Resolve indexed type-class goals inside a scoped instance environment.

    Global candidates are registered once.  Local candidates are added inside
    :meth:`enter_scope` / :meth:`exit_scope` and disappear on exit; evidence
    closed inside a scope is kept as a historical fact keyed by the exact goal
    it proved, and is never used to make a different goal look solvable.
    """

    def __init__(self, budget: ResolutionBudget | None = None) -> None:
        self._budget = budget or ResolutionBudget()
        self._global: list[InstanceCandidate] = []
        self._scopes: list[list[InstanceCandidate]] = []
        self._closed: dict[GoalKey, ResolvedEvidence] = {}

    # --------------------------------------------------------------- scoping
    def add_global(self, candidate: InstanceCandidate) -> None:
        self._global.append(candidate)

    def enter_scope(self) -> None:
        self._scopes.append([])

    def add_local(self, candidate: InstanceCandidate) -> None:
        if not self._scopes:
            raise RuntimeError("add_local requires an active enter_scope")
        self._scopes[-1].append(
            InstanceCandidate(
                name=candidate.name,
                head_name=candidate.head_name,
                head_indices=candidate.head_indices,
                premises=candidate.premises,
                priority=candidate.priority,
                local=True,
            )
        )

    def exit_scope(self) -> None:
        if not self._scopes:
            raise RuntimeError("exit_scope without a matching enter_scope")
        self._scopes.pop()

    def closed_evidence(self, goal: GoalKey) -> ResolvedEvidence | None:
        """Recorded evidence, only when it closed *this exact* goal."""
        return self._closed.get(goal)

    def candidates_for(self, goal: GoalKey) -> list[InstanceCandidate]:
        """Visible candidates for ``goal`` with local overrides winning.

        A local candidate shadows every outer candidate whose head matches the
        same parameterised goal.  Candidates producing a different index are
        never considered, regardless of the shared class name.
        """
        locals_for = [
            candidate
            for scope in self._scopes
            for candidate in scope
            if candidate.head_key() == goal
        ]
        if locals_for:
            return sorted(locals_for, key=lambda c: c.priority, reverse=True)
        globals_for = [c for c in self._global if c.head_key() == goal]
        return sorted(globals_for, key=lambda c: c.priority, reverse=True)

    # ------------------------------------------------------------- resolution
    def resolve(self, goal: GoalKey) -> ResolvedEvidence:
        """Explain the real conclusion of a single attempt at ``goal``."""
        cached = self._closed.get(goal)
        if cached is not None:
            return cached

        search = _Search(
            root=goal,
            budget=self._budget,
            stack=[_Frame(goal=goal, candidates=self.candidates_for(goal))],
            edges=[],
        )
        return self._run(search)

    def _run(self, search: _Search) -> ResolvedEvidence:
        while search.stack:
            frame = search.frame()

            if len(search.stack) > search.budget.max_depth:
                return search.budget_result(
                    f"depth budget {search.budget.max_depth} exhausted at "
                    f"{frame.goal.render()}"
                )

            # All candidates of this goal failed: pop and report to the parent.
            if frame.candidate_index >= len(frame.candidates):
                self._pop_frame(search)
                if not search.stack:
                    return self._goal_failed(search, frame)
                # The premise this parent was waiting on could not close.
                # Roll the edge the parent added for it and move the parent on
                # to its next premise/candidate instead of retrying forever.
                self._parent_advance_after_failure(search)
                continue

            candidate = frame.candidates[frame.candidate_index]
            search.steps += 1
            if search.steps > search.budget.max_steps:
                return search.budget_result(
                    f"step budget {search.budget.max_steps} exhausted while "
                    f"trying {candidate.name} on {frame.goal.render()}"
                )

            # Every premise of this candidate closed: this candidate closes
            # the frame's goal.
            if frame.premise_index >= len(candidate.premises):
                closed = self._record_frame_success(search, frame, candidate)
                if closed is not None:
                    return closed
                continue

            premise = candidate.premises[frame.premise_index]
            edge = DependencyEdge(frame.goal, candidate.name, premise)
            frame.edges_added.append(edge)
            search.edges.append(edge)
            search.remember_deepest()

            # A premise already on the stack is a genuine cycle only when it
            # is the same parameterised goal; same-name other indices are
            # independent and simply get pushed.
            if premise in search.active_goals():
                search.revisited = premise
                self._advance_premise_or_candidate(search)
                continue

            cached = self._closed.get(premise)
            if cached is not None:
                frame.premise_index += 1
                continue

            search.stack.append(
                _Frame(
                    goal=premise,
                    candidates=self.candidates_for(premise),
                )
            )

        raise RuntimeError("resolver terminated without a conclusion")

    def _parent_advance_after_failure(self, search: _Search) -> None:
        parent = search.frame()
        candidate = parent.candidates[parent.candidate_index]
        # Drop the edge that led to the failed premise.
        if parent.edges_added:
            edge = parent.edges_added.pop()
            if search.edges and search.edges[-1] is edge:
                search.edges.pop()
        parent.premise_index += 1
        if parent.premise_index >= len(candidate.premises):
            # This candidate cannot close the goal; try the next candidate.
            parent.candidate_index += 1
            parent.premise_index = 0

    def _advance_premise_or_candidate(self, search: _Search) -> None:
        frame = search.frame()
        candidate = frame.candidates[frame.candidate_index]
        frame.premise_index += 1
        if frame.premise_index >= len(candidate.premises):
            # The cyclic premise makes this candidate unusable; roll its edges
            # and move to the next candidate.
            self._rollback_frame_edges(search)
            frame.candidate_index += 1
            frame.premise_index = 0

    def _pop_frame(self, search: _Search) -> None:
        frame = search.stack.pop()
        for edge in frame.edges_added:
            if search.edges and search.edges[-1] is edge:
                search.edges.pop()

    def _rollback_frame_edges(self, search: _Search) -> None:
        frame = search.frame()
        while frame.edges_added:
            edge = frame.edges_added.pop()
            if search.edges and search.edges[-1] is edge:
                search.edges.pop()

    def _record_frame_success(
        self, search: _Search, frame: _Frame, candidate: InstanceCandidate
    ) -> ResolvedEvidence | None:
        # Record evidence against the exact goal this frame was solving.  A
        # solved sub-goal must never be mis-attributed to the root goal.
        frame_evidence = ResolvedEvidence(
            goal=frame.goal,
            status=ResolutionStatus.SOLVED,
            evidence=candidate.name,
            dependency_path=tuple(frame.edges_added),
            steps_used=search.steps,
            detail=f"closed by {candidate.name}"
            + (" (local)" if candidate.local else ""),
        )
        self._closed[frame.goal] = frame_evidence

        if frame.goal == search.root:
            root_evidence = ResolvedEvidence(
                goal=search.root,
                status=ResolutionStatus.SOLVED,
                evidence=candidate.name,
                dependency_path=search.snapshot(),
                steps_used=search.steps,
                detail=frame_evidence.detail,
            )
            # The cached record for the root is exactly what resolve returns.
            self._closed[search.root] = root_evidence
            search.stack.clear()
            return root_evidence

        # A sub-goal closed: pop it and let the parent consume the success.
        search.stack.pop()
        if search.stack:
            parent = search.frame()
            # The edge that led to this now-closed premise is part of the
            # successful dependency path and must remain in search.edges.
            parent.premise_index += 1
        return None

    def _goal_failed(self, search: _Search, root_frame: _Frame) -> ResolvedEvidence:
        had_candidates = bool(root_frame.candidates)
        status = (
            ResolutionStatus.PREMISE_MISMATCH
            if had_candidates
            else ResolutionStatus.NO_INSTANCE
        )
        # Edges added by the root frame itself were rolled back when its
        # candidates failed, but the necessary-dependency chain is precisely
        # what the exercise tool has to report.  Reconstruct it from the edges
        # the traversal recorded before the final rollbacks by capturing the
        # deepest path observed during the search.
        path = search.snapshot() or search.deepest_path
        return ResolvedEvidence(
            goal=search.root,
            status=status,
            evidence=None,
            dependency_path=path,
            steps_used=search.steps,
            revisited_goal=search.revisited,
            detail=self._failure_detail(
                status, search.root, search.revisited
            ),
        )

    @staticmethod
    def _failure_detail(
        status: ResolutionStatus, goal: GoalKey, revisited: GoalKey | None
    ) -> str:
        if status is ResolutionStatus.NO_INSTANCE:
            return f"no candidate in scope for {goal.render()}"
        if revisited is not None:
            return (
                f"dependency cycle returned to {revisited.render()} while "
                f"solving {goal.render()}"
            )
        return f"no candidate could close every premise of {goal.render()}"
