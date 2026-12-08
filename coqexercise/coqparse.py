"""Parse real ``Show.`` output from coqtop into structured goal states.

The parser is deliberately tolerant of Coq's pretty-printing (wrapped
conclusions, indentation, ``\\r\\n``).  It only relies on stable markers:
``N goals`` / ``1 goal`` / ``No goals``, the ``====`` separator, and
``goal N is:`` summaries.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


_GOALS_HEADER = re.compile(r"^\s*(\d+)\s+goals?\s*$")
_NO_GOALS = re.compile(r"^\s*No (?:more )?goals?\.?\s*$", re.IGNORECASE)
_GOAL_N_IS = re.compile(r"^\s*goal\s+(\d+)\s+is:\s*$", re.IGNORECASE)
_SEPARATOR = re.compile(r"^\s*=+\s*$")
_HYP_NAME = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_']*)\s*:")


@dataclass
class Goal:
    index: int
    context: list[str] = field(default_factory=list)
    conclusion: str = ""
    raw: str = ""

    def canonical(self) -> tuple[str, str]:
        ctx = tuple(re.sub(r"\s+", " ", line.strip()) for line in self.context if line.strip())
        conclusion = re.sub(r"\s+", " ", self.conclusion).strip()
        return ("CTX|" + ";;".join(ctx), "GOAL|" + conclusion)

    def hypothesis_names(self) -> list[str]:
        names: list[str] = []
        for line in self.context:
            match = _HYP_NAME.match(line)
            if match:
                names.append(match.group(1))
        return names

    def has_hypothesis(self, name: str) -> bool:
        return name in self.hypothesis_names()


@dataclass
class GoalState:
    goal_count: Optional[int]
    goals: list[Goal]
    raw: str

    @property
    def active(self) -> bool:
        return self.goal_count is not None

    @property
    def focused(self) -> Optional[Goal]:
        return self.goals[0] if self.goals else None

    def canonical(self) -> tuple:
        return (self.goal_count, tuple(goal.canonical() for goal in self.goals))

    def equals(self, other: "GoalState") -> bool:
        return self.canonical() == other.canonical()

    def contains_hypothesis(self, name: str) -> bool:
        return any(goal.has_hypothesis(name) for goal in self.goals)

    def all_hypothesis_names(self) -> set[str]:
        names: set[str] = set()
        for goal in self.goals:
            names.update(goal.hypothesis_names())
        return names


def _join_wrapped(lines: list[str]) -> str:
    return " ".join(line.strip() for line in lines if line.strip())


def parse_goals(output: str) -> GoalState:
    """Parse a ``Show.`` response (or any goal-printing output) into a state."""
    if not output or not output.strip():
        return GoalState(goal_count=None, goals=[], raw=output or "")

    lines = output.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    if any(_NO_GOALS.match(line) for line in lines):
        return GoalState(goal_count=0, goals=[], raw=output)

    header_index: Optional[int] = None
    goal_count: Optional[int] = None
    for idx, line in enumerate(lines):
        match = _GOALS_HEADER.match(line)
        if match:
            header_index = idx
            goal_count = int(match.group(1))
            break

    goals: list[Goal] = []

    if header_index is None:
        # Maybe only "goal N is:" summaries or an error/no-proof message.
        current: Optional[Goal] = None
        for line in lines:
            marker = _GOAL_N_IS.match(line)
            if marker:
                current = Goal(index=int(marker.group(1)))
                goals.append(current)
            elif current is not None and line.strip():
                current.conclusion = _join_wrapped([current.conclusion, line]) if current.conclusion else line.strip()
        return GoalState(goal_count=len(goals) if goals else None, goals=goals, raw=output)

    # First (focused) goal: context + separator + conclusion.
    sep_index: Optional[int] = None
    for idx in range(header_index + 1, len(lines)):
        if _SEPARATOR.match(lines[idx]):
            sep_index = idx
            break

    goals: list[Goal] = []
    scan_start = header_index + 1
    if sep_index is not None:
        # Focused goal: local context above the "====" separator, conclusion below.
        first = Goal(index=1)
        first.context = [
            line.strip() for line in lines[header_index + 1 : sep_index] if line.strip()
        ]
        conclusion_lines: list[str] = []
        for line in lines[sep_index + 1 :]:
            if _GOAL_N_IS.match(line):
                break
            if not line.strip():
                if conclusion_lines:
                    break
                continue
            conclusion_lines.append(line)
        first.conclusion = _join_wrapped(conclusion_lines)
        goals.append(first)
        scan_start = sep_index + 1

    # Other goals (and compact "goal N is:" summaries) carry conclusions only.
    current: Optional[Goal] = None
    for line in lines[scan_start:]:
        marker = _GOAL_N_IS.match(line)
        if marker:
            current = Goal(index=int(marker.group(1)))
            goals.append(current)
        elif current is not None and line.strip():
            current.conclusion = (
                _join_wrapped([current.conclusion, line]) if current.conclusion else line.strip()
            )

    if not goals:
        # Fallback: header followed by a plain conclusion block.
        body = [line for line in lines[header_index + 1 :] if line.strip()]
        goals.append(Goal(index=1, conclusion=_join_wrapped(body)))
    return GoalState(goal_count=goal_count, goals=goals, raw=output)


def states_equal(before: GoalState, after: GoalState) -> bool:
    return before.equals(after)


def contains_hypothesis(state: GoalState, name: str) -> bool:
    return state.contains_hypothesis(name)


def diff_hypotheses(before: GoalState, after: GoalState) -> dict[str, list[str]]:
    """Return added/removed hypothesis names across all printed goals."""
    before_names = before.all_hypothesis_names()
    after_names = after.all_hypothesis_names()
    return {
        "added": sorted(after_names - before_names),
        "removed": sorted(before_names - after_names),
    }
