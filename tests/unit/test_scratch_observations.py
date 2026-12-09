"""ScratchPool multi-point observations and scoped comparison."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from leanclient.aio import (
    BudgetExceeded,
    DiagnosticsReport,
    EquivalenceKind,
    GoalResult,
    ObservationScope,
    ScratchPool,
)


class FakeClient:
    """Minimal AsyncLeanLSPClient surface used by ScratchPool."""

    def __init__(self):
        self.docs = {}
        self.barrier_calls = 0
        self.goal_calls = []

    async def open(self, path, text, wait=False):
        doc = SimpleNamespace(path=path, text=text, pinned=False)
        self.docs[path] = doc
        return doc

    async def barrier(self, path):
        self.barrier_calls += 1

    async def update(self, path, text, wait=False):
        self.docs[path].text = text
        return self.docs[path]

    async def diagnostics(self, path, fresh=True, timeout=None):
        return DiagnosticsReport(items=[], version=1)

    async def goal(self, path, line, col, fresh=True):
        self.goal_calls.append((path, line, col, fresh))
        text = self.docs[path].text
        if text.startswith("\n"):
            line -= 1
        if "RIGHT" in text:
            observations = ["right-step-0", "right-step-1", "final"]
        else:
            observations = ["left-step-0", "left-step-1", "final"]
        index = min(line, len(observations) - 1)
        return GoalResult(status="goals", goals=[observations[index]])

    async def close_file(self, path):
        self.docs.pop(path, None)


def test_multi_point_trial_observations_are_terminal_equivalent():
    client = FakeClient()
    pool = ScratchPool(client, header="", size=2)
    left = "LEFT\nstep0\nstep1\n"
    right = "RIGHT\nstep0\nstep1\n"
    points = [(0, 0), (1, 0), (2, 0)]

    async def run():
        left_trial, right_trial = await pool.run_many(
            [left, right], want_goals_at=points
        )
        assert [goal.goals for goal in left_trial.observations] == [
            ["left-step-0"],
            ["left-step-1"],
            ["final"],
        ]
        assert [goal.goals for goal in right_trial.observations] == [
            ["right-step-0"],
            ["right-step-1"],
            ["final"],
        ]
        assert left_trial.goal is left_trial.observations[-1]
        assert client.barrier_calls == 2  # one per pool slot during warm()
        assert len(client.goal_calls) == 6

        report = await pool.compare_texts(
            left,
            right,
            want_goals_at=points,
            scope=ObservationScope.final(),
        )
        assert report.status == EquivalenceKind.TERMINAL
        assert report.equivalent
        assert report.counterexample is not None
        assert report.counterexample.index == 0
        await pool.close()

    asyncio.run(run())


def test_scoped_comparison_and_request_budget():
    client = FakeClient()
    pool = ScratchPool(client, header="", size=2)

    async def run():
        with pytest_raises():
            await pool.compare_texts(
                "LEFT\n", "RIGHT\n", want_goals_at=(2, 0), request_budget=2
            )
        report = await pool.compare_texts(
            "LEFT\n", "RIGHT\n", want_goals_at=[(0, 0), (2, 0)]
        )
        assert report.status == EquivalenceKind.TERMINAL
        assert report.counterexample is not None
        await pool.close()

    asyncio.run(run())


class pytest_raises:
    """Tiny context manager to keep this test import-free of pytest."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        assert exc_type is BudgetExceeded, exc
        return True
