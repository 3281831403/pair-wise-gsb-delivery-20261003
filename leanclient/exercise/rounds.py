"""Drive one exercise round across several indexed goals of one constructor.

A round groups the three exercise steps that share a type constructor but use
different indices.  Each step reports the conclusion *its own* parameterised
goal reached, so a cycle on index four never taints an index-seven step and an
unrelated same-name visit is never counted as a cycle.
"""

from __future__ import annotations

from dataclasses import dataclass

from .engine import (
    GoalKey,
    InstanceCandidate,
    ResolutionBudget,
    ResolutionStatus,
    ResolvedEvidence,
    Resolver,
)


@dataclass(frozen=True)
class StepResult:
    """The conclusion of one exercise step and the goal it actually reached."""

    label: str
    requested: GoalKey
    evidence: ResolvedEvidence

    @property
    def status(self) -> ResolutionStatus:
        return self.evidence.status

    @property
    def revisited_goal(self) -> GoalKey | None:
        return self.evidence.revisited_goal


class ExerciseRound:
    """Resolve a sequence of indexed goals and keep every conclusion separate."""

    def __init__(
        self,
        *,
        budget: ResolutionBudget | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        self._resolver = resolver or Resolver(budget)
        self._results: list[StepResult] = []

    @property
    def resolver(self) -> Resolver:
        return self._resolver

    def add_global(self, candidate: InstanceCandidate) -> None:
        self._resolver.add_global(candidate)

    def run_step(self, label: str, goal: GoalKey) -> StepResult:
        evidence = self._resolver.resolve(goal)
        step = StepResult(label=label, requested=goal, evidence=evidence)
        self._results.append(step)
        return step

    def results(self) -> tuple[StepResult, ...]:
        return tuple(self._results)

    def statuses(self) -> dict[str, ResolutionStatus]:
        return {step.label: step.status for step in self._results}

    def by_status(self, status: ResolutionStatus) -> tuple[StepResult, ...]:
        return tuple(
            step for step in self._results if step.status is status
        )
