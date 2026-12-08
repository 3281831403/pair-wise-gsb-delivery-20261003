"""
Directed proof reuse for Lean goals.

The ordinary :meth:`pantograph.server.Server.goal_subsume` API answers a
low-level question: can one goal's metavariable be assigned another goal's
solution?  This module turns that operation into a small, directed workflow:

* a candidate goal is reduced to a kernel-checked proof (either it is already
  closed, or the caller's short proof is checked against it);
* the proof is offered to the target goal through the real Lean REPL;
* the answer is directional (``candidate -> target``), so a proof that uses an
  extra local hypothesis can be reused by a stronger target but not by the
  weaker candidate;
* a still-unassigned metavariable produces ``UNDECIDED`` rather than a
  confirmed rejection;
* target-only local assumptions and candidate-only assumptions are reported
  separately, including whether a candidate-only premise would have to be
  added to the target's declaration.

Comparisons are non-destructive: the original :class:`~pantograph.expr.GoalState`
objects are never modified.  Temporary states are deleted, and a successful
target state is returned to the caller (or released automatically by
``batch_compare``).
"""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Iterator, Optional, Sequence, Tuple

from .expr import (
    Expr,
    Goal,
    GoalState,
    Site,
    Subsumption,
    Tactic,
    TacticDraft,
    TacticExpr,
    TacticHave,
    TacticLet,
    TacticMode,
)
from .message import ExprError, Message, ParseError, ServerError, TacticFailure


class ReuseStatus(Enum):
    """Outcome of one directed proof-reuse query.

    ``REUSABLE`` means Lean actually closed the target goal.  ``UNDECIDED`` is
    deliberately distinct from ``NOT_REUSABLE``: it means the query lacked
    information (normally an unassigned metavariable), so a later assignment may
    still make reuse possible.
    """

    REUSABLE = "reusable"
    REUSABLE_PENDING = "reusable_pending"
    NOT_REUSABLE = "not_reusable"
    UNDECIDED = "undecided"
    # A convenient spelling for callers that use "unknown" for "undecided".
    UNKNOWN = "undecided"
    CYCLE = "cycle"
    BUDGET_EXHAUSTED = "budget_exhausted"
    ERROR = "error"

    def __str__(self) -> str:
        return self.value

    @property
    def is_reusable(self) -> bool:
        """True when the candidate fits the target's context."""
        return self in (ReuseStatus.REUSABLE, ReuseStatus.REUSABLE_PENDING)

    @property
    def is_closed(self) -> bool:
        """True only when Lean actually closed the target goal."""
        return self is ReuseStatus.REUSABLE

    @property
    def is_decided(self) -> bool:
        """True for a definite yes/no answer, including a detected cycle."""
        return self in (
            ReuseStatus.REUSABLE,
            ReuseStatus.REUSABLE_PENDING,
            ReuseStatus.NOT_REUSABLE,
            ReuseStatus.CYCLE,
        )


class ReuseDirection(Enum):
    """Direction of a comparison: the candidate is on the left."""

    FORWARD = "forward"
    REVERSE = "reverse"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class ComparisonBudget:
    """Per-comparison resource limits.

    ``max_steps`` counts Lean interactions (tactic attempts and subsumption
    queries).  ``timeout_ms`` is installed as Pantograph's own tactic timeout
    for the duration of the comparison, so a pathological tactic is cancelled
    inside Lean and the REPL session remains usable.  ``max_seconds`` adds a
    wall-clock check between interactions.
    """

    max_steps: int = 16
    max_seconds: float = 10.0
    timeout_ms: int = 3000

    def __post_init__(self) -> None:
        if self.max_steps < 0:
            raise ValueError("max_steps must be non-negative")
        if self.max_seconds < 0:
            raise ValueError("max_seconds must be non-negative")
        if self.timeout_ms < 0:
            raise ValueError("timeout_ms must be non-negative")


@dataclass(frozen=True)
class ReusePremise:
    """A local context entry with an alpha-renaming-insensitive spelling."""

    name: str
    type: Expr
    value: Optional[Expr] = None
    canonical_type: str = ""
    canonical_value: Optional[str] = None
    index: int = -1

    def __str__(self) -> str:
        if self.value is None:
            return f"{self.name} : {self.type}"
        return f"{self.name} : {self.type} := {self.value}"

    @property
    def signature(self) -> Tuple[str, Optional[str]]:
        return (self.canonical_type, self.canonical_value)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "value": self.value,
        }


@dataclass(frozen=True)
class ReuseCandidate:
    """A goal and, optionally, a short proof that should close it."""

    state: GoalState
    goal: Goal
    proof: Optional[Tactic] = None
    label: Optional[str] = None

    def __post_init__(self) -> None:
        if self.label is None:
            object.__setattr__(
                self,
                "label",
                f"{self.goal.id}@state{self.state.state_id}",
            )


@dataclass(frozen=True)
class ReuseResult:
    """The answer for one direction: ``candidate`` reused in ``target``."""

    status: ReuseStatus
    direction: ReuseDirection
    candidate_label: str
    target_label: str
    method: Optional[str] = None

    # Local assumptions in the target that the candidate does not have.  They
    # are allowed and are already part of the target's statement.
    extra_premises: Tuple[ReusePremise, ...] = ()
    # Local assumptions in the candidate that the target does not have.
    missing_premises: Tuple[ReusePremise, ...] = ()
    # Missing candidate premises that the candidate proof actually uses.  These
    # would have to be added to the target's declaration for reuse to work.
    premises_that_would_be_added: Tuple[ReusePremise, ...] = ()
    # For a successful run, the target-only assumptions that remain visible in
    # the target's declaration.
    premises_in_declaration: Tuple[ReusePremise, ...] = ()

    target_closed: bool = False
    whole_state_closed: bool = False
    pending: bool = False
    closed_state: Optional[GoalState] = None
    root: Optional[Expr] = None
    messages: Tuple[Message, ...] = ()
    reason: str = ""
    steps_used: int = 0
    budget: Optional[ComparisonBudget] = None
    # Server-side states owned by this result.  ``dispose`` removes them.
    transient_state_ids: Tuple[int, ...] = ()

    @property
    def reusable(self) -> bool:
        return self.status.is_reusable

    @property
    def closed(self) -> bool:
        return self.status.is_closed and self.target_closed

    @property
    def undecided(self) -> bool:
        return self.status is ReuseStatus.UNDECIDED

    @property
    def declaration_unchanged(self) -> bool:
        """Successful reuse never adds a candidate premise to the target."""
        return self.status.is_reusable and not self.premises_that_would_be_added

    @property
    def extra_premise_names(self) -> Tuple[str, ...]:
        return tuple(p.name for p in self.extra_premises)

    @property
    def missing_premise_names(self) -> Tuple[str, ...]:
        return tuple(p.name for p in self.missing_premises)

    @property
    def added_premise_names(self) -> Tuple[str, ...]:
        return tuple(p.name for p in self.premises_that_would_be_added)

    @property
    def declaration_premise_names(self) -> Tuple[str, ...]:
        return tuple(p.name for p in self.premises_in_declaration)

    @property
    def proof_to_fill(self) -> Optional[Expr]:
        """The kernel-checked proof term for the target, when one was built."""
        return self.root

    @property
    def verdict(self) -> ReuseStatus:
        return self.status

    @property
    def ok(self) -> bool:
        return self.reusable

    @property
    def kernel_checked(self) -> bool:
        """True when Lean checked the target assignment."""
        return self.status.is_closed and self.target_closed

    @property
    def adds_premises(self) -> bool:
        """True when reuse would require extending the target declaration."""
        return bool(self.premises_that_would_be_added)

    @property
    def declaration_has_extra_premises(self) -> bool:
        """True when target-only premises remain visible in the declaration."""
        return bool(self.premises_in_declaration)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "direction": self.direction.value,
            "candidate": self.candidate_label,
            "target": self.target_label,
            "method": self.method,
            "extra_premises": [p.as_dict() for p in self.extra_premises],
            "missing_premises": [p.as_dict() for p in self.missing_premises],
            "premises_that_would_be_added": [
                p.name for p in self.premises_that_would_be_added
            ],
            "premises_in_declaration": [
                p.name for p in self.premises_in_declaration
            ],
            "target_closed": self.target_closed,
            "whole_state_closed": self.whole_state_closed,
            "pending": self.pending,
            "root": self.root,
            "reason": self.reason,
            "steps_used": self.steps_used,
        }


@dataclass(frozen=True)
class DirectionalReuseReport:
    """Both directions of a comparison.

    ``forward`` is ``left -> right`` and ``reverse`` is ``right -> left``.
    """

    left: ReuseCandidate
    right: ReuseCandidate
    forward: ReuseResult
    reverse: ReuseResult

    @property
    def reusable_direction(self) -> Optional[ReuseDirection]:
        if self.forward.closed:
            return ReuseDirection.FORWARD
        if self.reverse.closed:
            return ReuseDirection.REVERSE
        return None

    @property
    def best(self) -> Optional[ReuseResult]:
        if self.forward.closed:
            return self.forward
        if self.reverse.closed:
            return self.reverse
        return None

    @property
    def forward_reusable(self) -> bool:
        return self.forward.reusable

    @property
    def reverse_reusable(self) -> bool:
        return self.reverse.reusable

    @property
    def left_to_right(self) -> ReuseResult:
        return self.forward

    @property
    def right_to_left(self) -> ReuseResult:
        return self.reverse

    @property
    def recommended(self) -> Optional[ReuseResult]:
        return self.best

    def as_dict(self) -> dict[str, Any]:
        return {
            "left": self.left.label,
            "right": self.right.label,
            "forward": self.forward.as_dict(),
            "reverse": self.reverse.as_dict(),
            "reusable_direction": (
                self.reusable_direction.value
                if self.reusable_direction is not None
                else None
            ),
        }

    def __str__(self) -> str:
        direction = (
            str(self.reusable_direction)
            if self.reusable_direction is not None
            else "none"
        )
        return (
            f"{self.left.label} -> {self.right.label}: {self.forward.status}; "
            f"{self.right.label} -> {self.left.label}: {self.reverse.status}; "
            f"reusable direction: {direction}"
        )


_IDENT_CHARS = r"\w'✝"
_IDENT_BOUNDARY = r"(?<![" + _IDENT_CHARS + r"]){}(?![" + _IDENT_CHARS + r"])"
_INDEX_TOKEN_RE = re.compile(r"@(\d+)")
_MVAR_RE = re.compile(r"\?(?:[\w'.]+)")


def _identifier_pattern(name: str) -> re.Pattern[str]:
    return re.compile(_IDENT_BOUNDARY.format(re.escape(name), re.UNICODE))


def _contains_unknown(text: Optional[Expr]) -> bool:
    """Whether a pretty-printed expression still contains an unassigned mvar."""
    return bool(text) and bool(_MVAR_RE.search(text))


def _goal_has_unknown(goal: Goal) -> bool:
    if _contains_unknown(goal.target):
        return True
    for variable in goal.variables:
        if _contains_unknown(variable.t):
            return True
        if variable.v is not None and _contains_unknown(variable.v):
            return True
    return False


def _goal_index_names(goal: Goal) -> list[Tuple[str, str]]:
    names: list[Tuple[str, str]] = []
    seen: set[str] = set()
    for index, variable in enumerate(goal.variables):
        name = variable.name
        if not name or name in seen:
            continue
        seen.add(name)
        names.append((name, f"@local{index}"))
    # Long names first so a prefix cannot consume a longer identifier.
    names.sort(key=lambda pair: len(pair[0]), reverse=True)
    return names


def _canonicalize_text(text: Expr, names: Sequence[Tuple[str, str]]) -> Expr:
    result = text
    for name, token in names:
        result = _identifier_pattern(name).sub(token, result)
    return result


def _rewrite_indices(text: Expr, mapping: dict[int, int]) -> Expr:
    """Rewrite ``@localN`` tokens according to a source-to-target map."""

    def replace(match: re.Match[str]) -> str:
        source_index = int(match.group(1))
        if source_index not in mapping:
            return match.group(0)
        return f"@local{mapping[source_index]}"

    return _INDEX_TOKEN_RE.sub(replace, text)


def _premise_from_variable(
    variable: Any,
    index: int,
    names: Sequence[Tuple[str, str]],
) -> ReusePremise:
    canonical_type = _canonicalize_text(variable.t, names)
    canonical_value = (
        None if variable.v is None else _canonicalize_text(variable.v, names)
    )
    return ReusePremise(
        name=variable.name if variable.name else f"_local{index}",
        type=variable.t,
        value=variable.v,
        canonical_type=canonical_type,
        canonical_value=canonical_value,
        index=index,
    )


def _canonical_goal_variables(goal: Goal) -> list[ReusePremise]:
    names = _goal_index_names(goal)
    return [
        _premise_from_variable(variable, index, names)
        for index, variable in enumerate(goal.variables)
    ]


def _mentions(text: Optional[Expr], name: str) -> bool:
    if not text or not name:
        return False
    return _identifier_pattern(name).search(text) is not None


def _align_contexts(
    source_goal: Goal,
    target_goal: Goal,
) -> tuple[dict[int, int], list[int], list[int]]:
    """Align two local contexts while ignoring variable display names.

    Returns ``(mapping, target_only_indices, source_only_indices)``.  Matching
    is conservative: equal types and values are preferred so an alpha-renamed
    hypothesis is never reported as an extra premise.
    """

    source = _canonical_goal_variables(source_goal)
    target = _canonical_goal_variables(target_goal)

    best_mapping: dict[int, int] = {}
    best_source_only: list[int] = []
    best_target_only: list[int] = []
    best_score = -1

    def visit(
        source_index: int,
        target_index: int,
        mapping: dict[int, int],
        source_only: list[int],
    ) -> None:
        nonlocal best_mapping, best_source_only, best_target_only, best_score
        if source_index >= len(source):
            score = len(mapping)
            if score > best_score:
                best_score = score
                best_mapping = dict(mapping)
                best_source_only = list(source_only)
                matched_targets = set(mapping.values())
                best_target_only = [
                    index
                    for index in range(len(target))
                    if index not in matched_targets
                ]
            return

        if target_index >= len(target):
            visit(
                len(source),
                target_index,
                mapping,
                source_only + list(range(source_index, len(source))),
            )
            return

        source_type = _rewrite_indices(source[source_index].canonical_type, mapping)
        source_value = source[source_index].canonical_value
        if source_value is not None:
            source_value = _rewrite_indices(source_value, mapping)

        for candidate_index in range(target_index, len(target)):
            target_entry = target[candidate_index]
            if (
                source_type == target_entry.canonical_type
                and source_value == target_entry.canonical_value
            ):
                mapping[source_index] = candidate_index
                visit(source_index + 1, candidate_index + 1, mapping, source_only)
                del mapping[source_index]

            if candidate_index == target_index:
                visit(
                    source_index + 1,
                    target_index,
                    mapping,
                    source_only + [source_index],
                )

        if target_index < len(target):
            visit(source_index, target_index + 1, mapping, source_only)

    visit(0, 0, {}, [])
    return best_mapping, best_target_only, best_source_only


def _premise_summary(
    source_goal: Goal,
    target_goal: Goal,
    proof_text: Optional[Expr],
) -> tuple[
    Tuple[ReusePremise, ...],
    Tuple[ReusePremise, ...],
    Tuple[ReusePremise, ...],
    Tuple[ReusePremise, ...],
]:
    mapping, target_only, source_only = _align_contexts(source_goal, target_goal)
    target_premises = _canonical_goal_variables(target_goal)
    source_premises = _canonical_goal_variables(source_goal)

    extra = tuple(target_premises[index] for index in target_only)
    missing = tuple(source_premises[index] for index in source_only)
    used_missing = tuple(
        premise for premise in missing if _mentions(proof_text, premise.name)
    )
    return extra, missing, extra, used_missing


def _messages_from_payload(payload: Any) -> Tuple[Message, ...]:
    if isinstance(payload, dict):
        raw = payload.get("messages", [])
        if isinstance(raw, list):
            return tuple(
                Message.parse(item) for item in raw if isinstance(item, dict)
            )
    if isinstance(payload, list):
        return tuple(item for item in payload if isinstance(item, Message))
    return ()


class _BudgetExceeded(Exception):
    pass


class _Consumption:
    def __init__(self, budget: ComparisonBudget):
        self.budget = budget
        self.steps = 0
        self.started = time.monotonic()
        self.cleanup_ids: list[int] = []

    def tick(self) -> None:
        if self.steps >= self.budget.max_steps:
            raise _BudgetExceeded(
                f"step budget of {self.budget.max_steps} exhausted"
            )
        if (
            self.budget.max_seconds
            and time.monotonic() - self.started >= self.budget.max_seconds
        ):
            raise _BudgetExceeded(
                f"time budget of {self.budget.max_seconds}s exhausted"
            )
        self.steps += 1


def _coerce_candidate(
    value: ReuseCandidate | GoalState | Sequence[Any],
    *,
    goal: Optional[Goal] = None,
    proof: Optional[Tactic] = None,
    label: Optional[str] = None,
) -> ReuseCandidate:
    if isinstance(value, ReuseCandidate):
        return value
    if isinstance(value, GoalState):
        if goal is None:
            if len(value.goals) != 1:
                raise TypeError(
                    "a Goal is required when the candidate state has "
                    f"{len(value.goals)} goals"
                )
            goal = value.goals[0]
        return ReuseCandidate(value, goal, proof=proof, label=label)
    if isinstance(value, (tuple, list)):
        if len(value) == 2:
            first, second = value
            item_proof = None
        elif len(value) == 3:
            first, second, item_proof = value
        else:
            raise TypeError(
                "candidate tuple must be (state, goal[, proof])"
            )
        if isinstance(first, GoalState) and isinstance(second, Goal):
            state, item = first, second
        elif isinstance(first, Goal) and isinstance(second, GoalState):
            state, item = second, first
        else:
            raise TypeError(
                "candidate tuple must contain a GoalState and a Goal"
            )
        if proof is None:
            proof = item_proof
        return ReuseCandidate(state, item, proof=proof, label=label)
    raise TypeError(f"unsupported candidate value: {type(value)!r}")


class GoalReuseAnalyzer:
    """Directed, budgeted, non-destructive proof reuse for one Server."""

    def __init__(
        self,
        server: Any,
        default_budget: Optional[ComparisonBudget] = None,
    ):
        self.server = server
        self.default_budget = default_budget or ComparisonBudget()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def reuse_async(
        self,
        candidate: ReuseCandidate | GoalState | Sequence[Any],
        target: ReuseCandidate | GoalState | Sequence[Any],
        budget: Optional[ComparisonBudget] = None,
    ) -> ReuseResult:
        """Test ``candidate -> target`` once.

        The original states are never modified.  Temporary states are deleted
        on failure.  On success the returned ``closed_state`` is a new state
        owned by the caller.
        """

        left = _coerce_candidate(candidate)
        right = _coerce_candidate(target)
        selected_budget = budget or self.default_budget
        consumption = _Consumption(selected_budget)
        async with self._budget_scope(selected_budget):
            return await self._reuse_locked(
                left, right, consumption, ReuseDirection.FORWARD
            )

    reuse = None  # assigned below

    async def compare_async(
        self,
        left: ReuseCandidate | GoalState | Sequence[Any],
        right: ReuseCandidate | GoalState | Sequence[Any],
        budget: Optional[ComparisonBudget] = None,
    ) -> DirectionalReuseReport:
        """Run both directions of a comparison with one shared budget."""

        left_candidate = _coerce_candidate(left)
        right_candidate = _coerce_candidate(right)
        selected_budget = budget or self.default_budget
        consumption = _Consumption(selected_budget)
        async with self._budget_scope(selected_budget):
            forward = await self._reuse_locked(
                left_candidate,
                right_candidate,
                consumption,
                ReuseDirection.FORWARD,
            )
            if consumption.steps >= selected_budget.max_steps:
                reverse = self._budget_result(
                    right_candidate,
                    left_candidate,
                    ReuseDirection.REVERSE,
                    consumption,
                    selected_budget,
                )
            else:
                reverse = await self._reuse_locked(
                    right_candidate,
                    left_candidate,
                    consumption,
                    ReuseDirection.REVERSE,
                )
        return DirectionalReuseReport(
            left_candidate, right_candidate, forward, reverse
        )

    compare = None  # assigned below

    async def reuse_goals_async(
        self,
        candidate_state: GoalState,
        candidate_goal: Goal,
        target_state: GoalState,
        target_goal: Goal,
        candidate_proof: Optional[Tactic] = None,
        budget: Optional[ComparisonBudget] = None,
    ) -> ReuseResult:
        """Convenience form taking states and goals separately."""
        return await self.reuse_async(
            ReuseCandidate(
                candidate_state, candidate_goal, proof=candidate_proof
            ),
            ReuseCandidate(target_state, target_goal),
            budget=budget,
        )

    reuse_goals = None  # assigned below

    async def compare_goals_async(
        self,
        left_state: GoalState,
        left_goal: Goal,
        right_state: GoalState,
        right_goal: Goal,
        left_proof: Optional[Tactic] = None,
        right_proof: Optional[Tactic] = None,
        budget: Optional[ComparisonBudget] = None,
    ) -> DirectionalReuseReport:
        """Convenience form for two goals, each with its own short proof."""
        return await self.compare_async(
            ReuseCandidate(left_state, left_goal, proof=left_proof),
            ReuseCandidate(right_state, right_goal, proof=right_proof),
            budget=budget,
        )

    compare_goals = None  # assigned below

    async def batch_compare_async(
        self,
        pairs: Iterable[
            tuple[
                ReuseCandidate | GoalState | Sequence[Any],
                ReuseCandidate | GoalState | Sequence[Any],
            ]
        ],
        budget: Optional[ComparisonBudget] = None,
        *,
        keep_closed: bool = False,
    ) -> list[DirectionalReuseReport]:
        """Compare a batch, releasing transient states as it goes.

        By default successful closed states are released immediately after the
        report is produced, so processing many small goals does not accumulate
        half-finished server objects.
        """

        reports: list[DirectionalReuseReport] = []
        for left, right in pairs:
            report = await self.compare_async(left, right, budget=budget)
            reports.append(report)
            if not keep_closed:
                await self.dispose_async(report.forward)
                await self.dispose_async(report.reverse)
            await self._gc()
        return reports

    batch_compare = None  # assigned below

    # ------------------------------------------------------------------
    # Result ownership
    # ------------------------------------------------------------------
    def dispose(self, result: ReuseResult) -> None:
        """Queue the server states owned by a result for deletion."""
        for state_id in result.transient_state_ids:
            self.server.to_remove_goal_states.append(state_id)
        try:
            self.server.gc()
        except Exception:
            # Housekeeping must not invalidate an ongoing proof session.
            pass

    async def dispose_async(self, result: ReuseResult) -> None:
        """Async form of :meth:`dispose`."""
        for state_id in result.transient_state_ids:
            self.server.to_remove_goal_states.append(state_id)
        await self._gc()

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------
    async def _reuse_locked(
        self,
        candidate: ReuseCandidate,
        target: ReuseCandidate,
        consumption: _Consumption,
        direction: ReuseDirection,
    ) -> ReuseResult:
        result: Optional[ReuseResult] = None
        try:
            result = await self._reuse_inner(
                candidate, target, consumption, direction
            )
        except _BudgetExceeded as error:
            result = self._budget_result(
                candidate,
                target,
                direction,
                consumption,
                consumption.budget,
                str(error),
            )
        except (ServerError, ParseError, ExprError, TacticFailure) as error:
            result = ReuseResult(
                ReuseStatus.ERROR,
                direction,
                candidate.label or "?",
                target.label or "?",
                reason=str(error),
                steps_used=consumption.steps,
                budget=consumption.budget,
            )
        finally:
            for state_id in consumption.cleanup_ids:
                await self._delete_state(state_id)
        assert result is not None
        return result

    async def _reuse_inner(
        self,
        candidate: ReuseCandidate,
        target: ReuseCandidate,
        consumption: _Consumption,
        direction: ReuseDirection,
    ) -> ReuseResult:
        candidate_closed, candidate_state, proof_text, messages = (
            await self._resolve_candidate(candidate, consumption)
        )
        candidate_unknown = _goal_has_unknown(candidate.goal)
        target_unknown = _goal_has_unknown(target.goal)

        if candidate_closed is None:
            status = (
                ReuseStatus.UNDECIDED
                if candidate_unknown or target_unknown
                else ReuseStatus.NOT_REUSABLE
            )
            return self._result_with_premises(
                status,
                direction,
                candidate,
                target,
                proof_text,
                reason="the supplied candidate proof did not close the candidate goal",
                messages=messages,
                consumption=consumption,
            )

        if not candidate_closed:
            # Without a checked candidate proof there is no reuse claim.  A
            # structural check is still useful to an interactive tool.
            if candidate_unknown or target_unknown:
                status = ReuseStatus.UNDECIDED
                reason = "unknown metavariables prevent a reuse decision"
                pending = False
            elif self._structurally_reusable(candidate.goal, target.goal):
                status = ReuseStatus.REUSABLE_PENDING
                reason = (
                    "the candidate context fits the target, but the candidate "
                    "is not closed yet"
                )
                pending = True
            else:
                status = ReuseStatus.NOT_REUSABLE
                reason = "the candidate context does not fit the target"
                pending = False
            return self._result_with_premises(
                status,
                direction,
                candidate,
                target,
                proof_text if proof_text is not None else (
                    candidate.proof if isinstance(candidate.proof, str) else None
                ),
                pending=pending,
                messages=messages,
                reason=reason,
                consumption=consumption,
            )

        # Cross-state subsumption is Lean's own directed check.  It maps only
        # the source free variables that the proof actually depends on, checks
        # them for definitional equality in the target context, and performs a
        # kernel-checked assignment.
        subsumption_result = await self._try_subsume(
            target, candidate, candidate_state, consumption
        )
        if subsumption_result is not None:
            sub, next_state, next_messages = subsumption_result
            messages = messages + next_messages
            if sub is Subsumption.SUBSUMED and next_state is not None:
                target_closed = self._target_is_gone(next_state, target.goal)
                if target_closed:
                    root, whole_solved = await self._proof_result(
                        next_state, target.goal, consumption
                    )
                    return self._result_with_premises(
                        ReuseStatus.REUSABLE,
                        direction,
                        candidate,
                        target,
                        proof_text,
                        method="subsumption",
                        target_closed=True,
                        whole_state_closed=whole_solved,
                        closed_state=next_state,
                        root=root,
                        messages=messages,
                        reason="Lean assigned the target goal to the candidate proof",
                        consumption=consumption,
                        transient_state_ids=(next_state.state_id,),
                    )
                await self._delete_state(next_state.state_id)
            if sub is Subsumption.CYCLE:
                return self._result_with_premises(
                    ReuseStatus.CYCLE,
                    direction,
                    candidate,
                    target,
                    proof_text,
                    messages=messages,
                    reason="reuse would create a circular proof",
                    consumption=consumption,
                )

        # A closed proof term may still apply directly even when cross-state
        # subsumption is unavailable (for example after a local display-name
        # change).  This is a real Lean check, not a textual guess.
        if proof_text is not None or candidate.proof is not None:
            attempts: list[Tactic] = []
            if proof_text is not None:
                attempts.append(TacticExpr(proof_text))
            elif candidate.proof is not None:
                attempts.extend(self._proof_attempts(candidate.proof))
            for attempt in attempts:
                closed, next_state, next_messages = await self._apply_to_goal(
                    target.state, target.goal, attempt, consumption
                )
                messages = messages + next_messages
                if closed and next_state is not None:
                    root, whole_solved = await self._proof_result(
                        next_state, target.goal, consumption
                    )
                    if whole_solved and _contains_unknown(root):
                        await self._delete_state(next_state.state_id)
                        continue
                    return self._result_with_premises(
                        ReuseStatus.REUSABLE,
                        direction,
                        candidate,
                        target,
                        proof_text,
                        method="proof",
                        target_closed=True,
                        whole_state_closed=whole_solved,
                        closed_state=next_state,
                        root=root,
                        messages=messages,
                        reason="the candidate proof closed the target goal",
                        consumption=consumption,
                        transient_state_ids=(next_state.state_id,),
                    )

        status = (
            ReuseStatus.UNDECIDED
            if candidate_unknown or target_unknown
            else ReuseStatus.NOT_REUSABLE
        )
        reason = (
            "unknown metavariables prevent a reuse decision"
            if status is ReuseStatus.UNDECIDED
            else "the candidate proof did not close the target goal"
        )
        return self._result_with_premises(
            status,
            direction,
            candidate,
            target,
            proof_text,
            messages=messages,
            reason=reason,
            consumption=consumption,
        )

    # ------------------------------------------------------------------
    # Candidate and target manipulation
    # ------------------------------------------------------------------
    async def _resolve_candidate(
        self,
        candidate: ReuseCandidate,
        consumption: _Consumption,
    ) -> tuple[
        Optional[bool],
        Optional[GoalState],
        Optional[Expr],
        Tuple[Message, ...],
    ]:
        """Return ``(closed?, state, proof term, messages)``.

        ``closed is None`` means a proof was supplied but rejected.  ``closed
        is False`` means the candidate is still open and no proof was supplied.
        """

        if not self._goal_is_present(candidate.state, candidate.goal):
            proof_text = await self._proof_term(
                candidate.state, candidate.goal, consumption
            )
            return True, candidate.state, proof_text, ()

        if candidate.proof is None:
            return False, candidate.state, None, ()

        messages: list[Message] = []
        for attempt in self._proof_attempts(candidate.proof):
            closed, next_state, attempt_messages = await self._apply_to_goal(
                candidate.state, candidate.goal, attempt, consumption
            )
            messages.extend(attempt_messages)
            if closed and next_state is not None:
                proof_text = await self._proof_term(
                    next_state, candidate.goal, consumption
                )
                # Keep the candidate state until this query finishes because
                # cross-state subsumption still needs its metavariable context.
                consumption.cleanup_ids.append(next_state.state_id)
                return True, next_state, proof_text, tuple(messages)
        return None, None, None, tuple(messages)

    def _proof_attempts(self, proof: Tactic) -> Iterator[Tactic]:
        if isinstance(proof, str):
            # A term is the common case for a short proof.  If the string is a
            # tactic script (``exact h``, ``by ...``), the raw form succeeds
            # after the term form is rejected.
            yield TacticExpr(proof)
            yield proof
        else:
            yield proof

    async def _apply_to_goal(
        self,
        state: GoalState,
        goal: Goal,
        tactic: Tactic,
        consumption: _Consumption,
    ) -> tuple[bool, Optional[GoalState], Tuple[Message, ...]]:
        consumption.tick()
        if not self._goal_is_present(state, goal):
            return False, None, ()
        goal_index = next(
            index
            for index, item in enumerate(state.goals)
            if item.id == goal.id
        )
        original_ids = {item.id for item in state.goals}
        messages: Tuple[Message, ...] = ()
        try:
            closed, next_state, messages = await self._send_tactic(
                state, tactic, Site(goal_id=goal_index, auto_resume=True)
            )
        except TacticFailure as error:
            payload = error.args[0] if error.args else None
            return False, None, _messages_from_payload(payload)
        if not closed or next_state is None:
            return False, None, messages

        remaining_ids = {item.id for item in next_state.goals}
        closed = (
            goal.id not in remaining_ids
            and remaining_ids <= original_ids - {goal.id}
        )
        if not closed:
            await self._delete_state(next_state.state_id)
            return False, None, messages
        return True, next_state, messages

    async def _send_tactic(
        self,
        state: GoalState,
        tactic: Tactic,
        site: Site,
    ) -> tuple[bool, Optional[GoalState], Tuple[Message, ...]]:
        """Send one tactic without leaving a failed state behind."""

        args: dict[str, Any] = {"stateId": state.state_id, **site.serial()}
        if isinstance(tactic, str):
            args["tactic"] = tactic
        elif isinstance(tactic, TacticHave):
            args["have"] = tactic.branch
            if tactic.binder_name:
                args["binderName"] = tactic.binder_name
        elif isinstance(tactic, TacticLet):
            args["let"] = tactic.branch
            if tactic.binder_name:
                args["binderName"] = tactic.binder_name
        elif isinstance(tactic, TacticExpr):
            args["expr"] = tactic.expr
        elif isinstance(tactic, TacticDraft):
            args["draft"] = tactic.expr
        elif isinstance(tactic, TacticMode):
            args["mode"] = tactic.serial()
        else:
            raise TypeError(f"invalid tactic type: {type(tactic)!r}")

        result = await self.server.run_async("goal.tactic", args)
        next_state_id = result.get("nextStateId")
        messages = _messages_from_payload(result)

        if "error" in result:
            if isinstance(next_state_id, int):
                await self._delete_state(next_state_id)
            raise ServerError(result)
        if "parseError" in result:
            if isinstance(next_state_id, int):
                await self._delete_state(next_state_id)
            raise TacticFailure(result)
        if "goals" not in result:
            if isinstance(next_state_id, int):
                await self._delete_state(next_state_id)
            raise TacticFailure(result)
        if result.get("hasSorry"):
            if isinstance(next_state_id, int):
                await self._delete_state(next_state_id)
            raise TacticFailure(
                [Message.parse(item) for item in result.get("messages", [])]
            )
        if result.get("hasUnsafe"):
            if isinstance(next_state_id, int):
                await self._delete_state(next_state_id)
            raise TacticFailure(
                [Message.parse(item) for item in result.get("messages", [])]
            )
        next_state = GoalState.parse(
            result,
            result.get("messages", []),
            self.server.to_remove_goal_states,
        )
        return True, next_state, messages

    async def _try_subsume(
        self,
        target: ReuseCandidate,
        candidate: ReuseCandidate,
        candidate_state: Optional[GoalState],
        consumption: _Consumption,
    ) -> Optional[
        tuple[Subsumption, Optional[GoalState], Tuple[Message, ...]]
    ]:
        consumption.tick()
        if candidate_state is None:
            return None
        same_state = target.state.state_id == candidate_state.state_id
        try:
            sub, next_state, _ = await self.server.goal_subsume_async(
                target.state,
                target.goal,
                [candidate.goal],
                src_state=None if same_state else candidate_state,
            )
        except (ServerError, ParseError, ExprError, TacticFailure):
            return None
        return sub, next_state, ()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _result_with_premises(
        self,
        status: ReuseStatus,
        direction: ReuseDirection,
        candidate: ReuseCandidate,
        target: ReuseCandidate,
        proof_text: Optional[Expr],
        *,
        method: Optional[str] = None,
        target_closed: bool = False,
        whole_state_closed: bool = False,
        pending: bool = False,
        closed_state: Optional[GoalState] = None,
        root: Optional[Expr] = None,
        messages: Tuple[Message, ...] = (),
        reason: str = "",
        consumption: Optional[_Consumption] = None,
        transient_state_ids: Tuple[int, ...] = (),
    ) -> ReuseResult:
        extra, missing, in_declaration, used_missing = _premise_summary(
            candidate.goal, target.goal, proof_text
        )
        if status.is_reusable and status is not ReuseStatus.REUSABLE_PENDING:
            # A successful reuse does not add a candidate-only premise.  Any
            # target-only premise was already part of the target's statement.
            would_be_added: Tuple[ReusePremise, ...] = ()
        else:
            would_be_added = used_missing

        return ReuseResult(
            status=status,
            direction=direction,
            candidate_label=candidate.label or "?",
            target_label=target.label or "?",
            method=method,
            extra_premises=extra,
            missing_premises=missing,
            premises_that_would_be_added=would_be_added,
            premises_in_declaration=in_declaration if target_closed else (),
            target_closed=target_closed,
            whole_state_closed=whole_state_closed,
            pending=pending,
            closed_state=closed_state,
            root=root,
            messages=messages,
            reason=reason,
            steps_used=consumption.steps if consumption else 0,
            budget=consumption.budget if consumption else None,
            transient_state_ids=transient_state_ids,
        )

    def _budget_result(
        self,
        candidate: ReuseCandidate,
        target: ReuseCandidate,
        direction: ReuseDirection,
        consumption: _Consumption,
        budget: ComparisonBudget,
        reason: Optional[str] = None,
    ) -> ReuseResult:
        return ReuseResult(
            status=ReuseStatus.BUDGET_EXHAUSTED,
            direction=direction,
            candidate_label=candidate.label or "?",
            target_label=target.label or "?",
            reason=reason or "comparison budget exhausted",
            steps_used=consumption.steps,
            budget=budget,
        )

    async def _proof_term(
        self,
        state: GoalState,
        goal: Goal,
        consumption: _Consumption,
    ) -> Optional[Expr]:
        if consumption.steps < consumption.budget.max_steps:
            consumption.tick()
            try:
                payload = await self.server.goal_print_async(
                    state, extra_mvars=[goal.id]
                )
            except (ServerError, ParseError, ExprError, TacticFailure):
                payload = {}
            extra = payload.get("extraMVars", [])
            if isinstance(extra, list) and extra:
                first = extra[0]
                if isinstance(first, dict) and "pp" in first:
                    return first["pp"]
        if state.is_solved:
            try:
                return await self.server.goal_root_async(state)
            except (ServerError, ParseError, ExprError, TacticFailure):
                return None
        return None

    async def _proof_result(
        self,
        state: GoalState,
        goal: Goal,
        consumption: _Consumption,
    ) -> tuple[Optional[Expr], bool]:
        """Return ``(proof term, whole_state_closed)``.

        When the whole state is solved, ``goal_root`` is the kernel's final
        check (it rejects ``sorry``, ``unsafe`` and residual metavariables).
        """

        whole_solved = state.is_solved
        root: Optional[Expr] = None
        if whole_solved:
            try:
                root = await self.server.goal_root_async(state)
            except (ServerError, ParseError, ExprError, TacticFailure):
                # The goal was removed, but a residual metavariable remains.
                whole_solved = False
                root = await self._proof_term(state, goal, consumption)
        else:
            root = await self._proof_term(state, goal, consumption)
        if _contains_unknown(root):
            whole_solved = False
        return root, whole_solved

    def _structurally_reusable(self, candidate: Goal, target: Goal) -> bool:
        if _goal_has_unknown(candidate) or _goal_has_unknown(target):
            return False
        mapping, _, source_only = _align_contexts(candidate, target)
        if source_only:
            return False
        candidate_names = _goal_index_names(candidate)
        target_names = _goal_index_names(target)
        candidate_target = _canonicalize_text(candidate.target, candidate_names)
        candidate_target = _rewrite_indices(candidate_target, mapping)
        target_target = _canonicalize_text(target.target, target_names)
        return candidate_target == target_target

    def _target_is_gone(self, state: GoalState, goal: Goal) -> bool:
        return not self._goal_is_present(state, goal)

    def _goal_is_present(self, state: GoalState, goal: Goal) -> bool:
        return any(item.id == goal.id for item in state.goals)

    async def _delete_state(self, state_id: int) -> None:
        try:
            await self.server.run_async(
                "goal.delete", {"stateIds": [state_id]}
            )
        except Exception:
            pass

    async def _gc(self) -> None:
        try:
            await self.server.gc_async()
        except Exception:
            pass

    @asynccontextmanager
    async def _budget_scope(self, budget: ComparisonBudget):
        """Guard the REPL option used for the per-comparison timeout.

        Pantograph's timeout is a server option.  The lock prevents two
        interactive comparisons from observing each other's temporary value;
        the previous value is always restored, including on failure.
        """

        if budget.timeout_ms <= 0:
            yield
            return

        locks = getattr(self.server, "_goal_reuse_option_locks", None)
        if locks is None:
            locks = {}
            setattr(self.server, "_goal_reuse_option_locks", locks)
        loop_key = id(asyncio.get_running_loop())
        lock = locks.get(loop_key)
        if lock is None:
            lock = asyncio.Lock()
            locks[loop_key] = lock

        async with lock:
            previous_timeout: Optional[int] = None
            try:
                payload = await self.server.run_async("options.print", {})
                if isinstance(payload, dict) and isinstance(
                    payload.get("timeout"), int
                ):
                    previous_timeout = payload["timeout"]
                await self.server.run_async(
                    "options.set", {"timeout": int(budget.timeout_ms)}
                )
            except Exception:
                previous_timeout = None
            try:
                yield
            finally:
                if previous_timeout is not None:
                    try:
                        await self.server.run_async(
                            "options.set", {"timeout": previous_timeout}
                        )
                    except Exception:
                        pass


async def reuse_async(
    server: Any,
    candidate: ReuseCandidate | GoalState | Sequence[Any],
    target: ReuseCandidate | GoalState | Sequence[Any],
    budget: Optional[ComparisonBudget] = None,
) -> ReuseResult:
    """Module-level helper for :meth:`GoalReuseAnalyzer.reuse_async`."""
    return await GoalReuseAnalyzer(server).reuse_async(
        candidate, target, budget=budget
    )


async def compare_async(
    server: Any,
    left: ReuseCandidate | GoalState | Sequence[Any],
    right: ReuseCandidate | GoalState | Sequence[Any],
    budget: Optional[ComparisonBudget] = None,
) -> DirectionalReuseReport:
    """Module-level helper for :meth:`GoalReuseAnalyzer.compare_async`."""
    return await GoalReuseAnalyzer(server).compare_async(
        left, right, budget=budget
    )


async def reuse_goals_async(
    server: Any,
    candidate_state: GoalState,
    candidate_goal: Goal,
    target_state: GoalState,
    target_goal: Goal,
    candidate_proof: Optional[Tactic] = None,
    budget: Optional[ComparisonBudget] = None,
) -> ReuseResult:
    """Module-level helper for goals supplied as separate state/goal pairs."""
    return await GoalReuseAnalyzer(server).reuse_goals_async(
        candidate_state,
        candidate_goal,
        target_state,
        target_goal,
        candidate_proof=candidate_proof,
        budget=budget,
    )


async def compare_goals_async(
    server: Any,
    left_state: GoalState,
    left_goal: Goal,
    right_state: GoalState,
    right_goal: Goal,
    left_proof: Optional[Tactic] = None,
    right_proof: Optional[Tactic] = None,
    budget: Optional[ComparisonBudget] = None,
) -> DirectionalReuseReport:
    """Module-level helper for two goals given as separate state/goal pairs."""
    return await GoalReuseAnalyzer(server).compare_goals_async(
        left_state,
        left_goal,
        right_state,
        right_goal,
        left_proof=left_proof,
        right_proof=right_proof,
        budget=budget,
    )


def _install_sync_wrappers() -> None:
    from .utils import to_sync

    GoalReuseAnalyzer.reuse = to_sync(GoalReuseAnalyzer.reuse_async)
    GoalReuseAnalyzer.compare = to_sync(GoalReuseAnalyzer.compare_async)
    GoalReuseAnalyzer.reuse_goals = to_sync(
        GoalReuseAnalyzer.reuse_goals_async
    )
    GoalReuseAnalyzer.compare_goals = to_sync(
        GoalReuseAnalyzer.compare_goals_async
    )
    GoalReuseAnalyzer.batch_compare = to_sync(
        GoalReuseAnalyzer.batch_compare_async
    )


_install_sync_wrappers()

reuse = None  # assigned below
compare = None  # assigned below
reuse_goals = None  # assigned below
compare_goals = None  # assigned below


def _install_module_wrappers() -> None:
    global reuse, compare, reuse_goals, compare_goals
    from .utils import to_sync

    reuse = to_sync(reuse_async)
    compare = to_sync(compare_async)
    reuse_goals = to_sync(reuse_goals_async)
    compare_goals = to_sync(compare_goals_async)


_install_module_wrappers()

__all__ = [
    "ComparisonBudget",
    "DirectionalReuseReport",
    "GoalReuseAnalyzer",
    "ReuseCandidate",
    "ReuseDirection",
    "ReusePremise",
    "ReuseResult",
    "ReuseStatus",
    "compare",
    "compare_async",
    "compare_goals",
    "compare_goals_async",
    "reuse",
    "reuse_async",
    "reuse_goals",
    "reuse_goals_async",
]
