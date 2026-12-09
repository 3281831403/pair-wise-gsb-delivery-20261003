"""ScratchPool — pre-warmed virtual documents for snippet/tactic trials.

The expensive part of checking a Lean snippet is the import header (~8s for
``import Mathlib``, ~5 GB per worker). A ScratchPool pays that once per slot:
each slot is a virtual document (never on disk) opened with the shared header;
a trial is then a full-text didChange + barrier, and slots run trials **in
parallel**.

This replaces every edit-the-user's-file-and-restore pattern: the user's
document is never touched.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Optional

from .client import AsyncLeanLSPClient, DiagnosticsReport, GoalResult
from .equivalence import (
    BudgetExceeded,
    EquivalenceReport,
    ObservationScope,
    compare_trial_results,
)


@dataclass
class TrialResult:
    body: str
    diagnostics: DiagnosticsReport
    goal: Optional[GoalResult] = None
    # Diagnostics with lines re-based so line 0 = first line of `body`.
    body_diagnostics: list[dict] = field(default_factory=list)
    # Goal states at every explicitly observed body position (in order).
    observations: list[GoalResult] = field(default_factory=list)

    @property
    def observed_goals(self) -> list[GoalResult]:
        return self.observations

    @property
    def goals(self) -> list[GoalResult]:
        return self.observations

    @property
    def initial_observation(self) -> Optional[GoalResult]:
        return self.observations[0] if self.observations else None

    @property
    def final_observation(self) -> Optional[GoalResult]:
        return self.observations[-1] if self.observations else self.goal

    def observation_trace(self) -> list[GoalResult]:
        """Trace consumed by observation-scoped comparison."""
        if self.observations:
            return list(self.observations)
        if self.goal is not None:
            return [self.goal]
        return list(self.body_diagnostics)

    def compare(
        self,
        other: "TrialResult",
        scope: Optional[ObservationScope] = None,
        *,
        allow_stutter: bool = False,
    ) -> EquivalenceReport:
        return compare_trial_results(self, other, scope, allow_stutter=allow_stutter)

    compare_with = compare


class ScratchPool:
    def __init__(
        self,
        client: AsyncLeanLSPClient,
        header: str,
        size: int = 2,
        name_prefix: str = "_lc_scratch",
        *,
        capacity: Optional[int] = None,
        max_states: Optional[int] = None,
    ):
        if capacity is not None:
            size = capacity
        if max_states is not None:
            size = max_states
        self._client = client
        self.header = header.rstrip("\n") + "\n"
        self._header_lines = self.header.count("\n")
        self._size = size
        self._paths = [f"{name_prefix}_{i}.lean" for i in range(size)]
        self._free: asyncio.Queue[str] = asyncio.Queue()
        self._warmed = False
        self._warm_lock = asyncio.Lock()

    @property
    def size(self) -> int:
        return self._size

    @property
    def state_capacity(self) -> int:
        return self._size

    @property
    def capacity(self) -> int:
        return self._size

    async def warm(self) -> None:
        """Open and elaborate all slots (parallel; ~1 header cost wall-clock)."""
        async with self._warm_lock:
            if self._warmed:
                return
            for p in self._paths:
                doc = await self._client.open(p, text=self.header, wait=False)
                doc.pinned = True
            await asyncio.gather(*(self._client.barrier(p) for p in self._paths))
            for p in self._paths:
                self._free.put_nowait(p)
            self._warmed = True

    async def run(
        self,
        body: str,
        want_goal_at: Optional[tuple[int, int]] = None,
        timeout: Optional[float] = None,
        *,
        want_goals_at: Optional[
            tuple[int, int] | list[tuple[int, int]] | tuple[tuple[int, int], ...]
        ] = None,
        request_budget: Optional[int] = None,
        max_requests: Optional[int] = None,
    ) -> TrialResult:
        """Check ``header + body``; return diagnostics (and optionally a goal).

        ``want_goal_at`` is (line, col) 0-indexed *within body*.
        Diagnostics in ``body_diagnostics`` are re-based to body coordinates
        (header diagnostics filtered out).
        """
        await self.warm()
        request_budget = _resolve_budget(request_budget, max_requests)
        points = _goal_points(want_goal_at, want_goals_at)
        _check_goal_budget(points, request_budget)
        path = await self._free.get()
        try:
            text = self.header + body if body is not None else self.header
            await self._client.update(path, text, wait=False)
            report = await self._client.diagnostics(path, fresh=True, timeout=timeout)
            observations: list[GoalResult] = []
            for line, col in points:
                observations.append(
                    await self._client.goal(
                        path,
                        line + self._header_lines,
                        col,
                        fresh=False,  # barrier already passed via diagnostics()
                    )
                )
            goal = None
            if observations:
                # Keep the historical contract: `goal` is the singular point.
                goal = (
                    observations[0]
                    if want_goal_at is not None and want_goals_at is None
                    else observations[-1]
                )
            body_diags = []
            for d in report.items:
                r = d.get("fullRange") or d.get("range")
                if r is None:
                    body_diags.append(d)
                    continue
                if r["start"]["line"] < self._header_lines:
                    continue  # header-region diagnostic
                shifted = _shift_diag(d, -self._header_lines)
                body_diags.append(shifted)
            return TrialResult(
                body=body,
                diagnostics=report,
                goal=goal,
                observations=observations,
                body_diagnostics=body_diags,
            )
        finally:
            self._free.put_nowait(path)

    async def run_observed(
        self,
        body: str,
        observations: list[tuple[int, int]],
        timeout: Optional[float] = None,
        *,
        request_budget: Optional[int] = None,
    ) -> TrialResult:
        return await self.run(
            body,
            want_goals_at=observations,
            timeout=timeout,
            request_budget=request_budget,
        )

    run_points = run_observed

    async def run_text(
        self,
        text: str,
        want_goal_at: Optional[tuple[int, int]] = None,
        timeout: Optional[float] = None,
        *,
        want_goals_at: Optional[
            tuple[int, int] | list[tuple[int, int]] | tuple[tuple[int, int], ...]
        ] = None,
        request_budget: Optional[int] = None,
        max_requests: Optional[int] = None,
    ) -> TrialResult:
        """Check a complete document (its own imports included).

        If ``text`` shares its import header with the slot's previous
        content, the server reuses the header snapshot — so repeated trials
        of same-project documents only pay body elaboration.
        ``want_goal_at`` is (line, col) 0-indexed within ``text``.
        Diagnostics in ``body_diagnostics`` are in document coordinates.
        """
        await self.warm()
        request_budget = _resolve_budget(request_budget, max_requests)
        points = _goal_points(want_goal_at, want_goals_at)
        _check_goal_budget(points, request_budget)
        path = await self._free.get()
        try:
            await self._client.update(path, text, wait=False)
            report = await self._client.diagnostics(path, fresh=True, timeout=timeout)
            observations: list[GoalResult] = []
            for line, col in points:
                observations.append(
                    await self._client.goal(path, line, col, fresh=False)
                )
            goal = observations[-1] if observations else None
            if want_goal_at is not None and observations and want_goals_at is None:
                goal = observations[0]
            return TrialResult(
                body=text,
                diagnostics=report,
                goal=goal,
                observations=observations,
                body_diagnostics=list(report.items),
            )
        finally:
            self._free.put_nowait(path)

    async def run_text_observed(
        self,
        text: str,
        observations: list[tuple[int, int]],
        timeout: Optional[float] = None,
        *,
        request_budget: Optional[int] = None,
    ) -> TrialResult:
        return await self.run_text(
            text,
            want_goals_at=observations,
            timeout=timeout,
            request_budget=request_budget,
        )

    run_text_points = run_text_observed

    async def run_steps(
        self,
        body: str,
        *,
        column: int = 0,
        timeout: Optional[float] = None,
        request_budget: Optional[int] = None,
    ) -> TrialResult:
        """Observe every body line; useful for a step-by-step proof trace."""
        lines = body.splitlines() or [""]
        points = [(line, column) for line in range(len(lines))]
        return await self.run(
            body,
            want_goals_at=points,
            timeout=timeout,
            request_budget=request_budget,
        )

    async def run_text_steps(
        self,
        text: str,
        *,
        column: int = 0,
        timeout: Optional[float] = None,
        request_budget: Optional[int] = None,
    ) -> TrialResult:
        lines = text.splitlines() or [""]
        points = [(line, column) for line in range(len(lines))]
        return await self.run_text(
            text,
            want_goals_at=points,
            timeout=timeout,
            request_budget=request_budget,
        )

    async def run_many(
        self,
        bodies: list[str],
        want_goal_at: Optional[tuple[int, int]] = None,
        timeout: Optional[float] = None,
        *,
        want_goals_at: Optional[
            tuple[int, int]
            | list[tuple[int, int]]
            | tuple[tuple[int, int], ...]
            | list[Optional[tuple[int, int] | list[tuple[int, int]]]]
        ] = None,
        request_budget: Optional[int] = None,
        max_requests: Optional[int] = None,
    ) -> list[TrialResult]:
        """Run several trials; parallelism = pool size."""
        request_budget = _resolve_budget(request_budget, max_requests)
        per_body = _per_body_goal_points(len(bodies), want_goal_at, want_goals_at)
        if request_budget is not None:
            needed = sum(len(points) for points in per_body) + len(bodies)
            if needed > request_budget:
                raise BudgetExceeded(
                    f"trial batch needs {needed} requests, budget is {request_budget}"
                )
        return list(
            await asyncio.gather(
                *(
                    self.run(
                        b,
                        want_goals_at=points,
                        timeout=timeout,
                    )
                    for b, points in zip(bodies, per_body)
                )
            )
        )

    async def run_texts(
        self,
        texts: list[str],
        want_goal_at: Optional[list[Optional[tuple[int, int]]]] = None,
        timeout: Optional[float] = None,
        *,
        want_goals_at: Optional[
            tuple[int, int]
            | list[tuple[int, int]]
            | tuple[tuple[int, int], ...]
            | list[Optional[tuple[int, int] | list[tuple[int, int]]]]
        ] = None,
        request_budget: Optional[int] = None,
        max_requests: Optional[int] = None,
    ) -> list[TrialResult]:
        """Check several complete documents; parallelism = pool size."""
        request_budget = _resolve_budget(request_budget, max_requests)
        if want_goals_at is not None:
            per_text = _per_body_goal_points(len(texts), None, want_goals_at)
        else:
            if want_goal_at is not None and all(
                _is_point(point) for point in want_goal_at
            ):
                shared = _goal_points(None, want_goal_at)
                per_text = [list(shared) for _ in range(len(texts))]
            else:
                per_text = [
                    [want_goal_at[i]] if want_goal_at and want_goal_at[i] else []
                    for i in range(len(texts))
                ]
        if request_budget is not None:
            needed = sum(len(points) for points in per_text) + len(texts)
            if needed > request_budget:
                raise BudgetExceeded(
                    f"trial batch needs {needed} requests, budget is {request_budget}"
                )
        return list(
            await asyncio.gather(
                *(
                    self.run_text(
                        t,
                        want_goals_at=points,
                        timeout=timeout,
                    )
                    for t, points in zip(texts, per_text)
                )
            )
        )

    async def compare(
        self,
        left_body: str,
        right_body: str,
        *,
        scope: Optional[ObservationScope] = None,
        want_goal_at: Optional[tuple[int, int]] = None,
        want_goals_at: Optional[
            tuple[int, int] | list[tuple[int, int]] | tuple[tuple[int, int], ...]
        ] = None,
        timeout: Optional[float] = None,
        request_budget: Optional[int] = None,
        max_requests: Optional[int] = None,
        allow_stutter: bool = False,
    ) -> EquivalenceReport:
        """Run two bodies and compare only the selected observations.

        ``request_budget`` is the total number of LSP requests (excluding the
        fixed warm/update work) allowed for both candidates.  ``self.size``
        remains the state-capacity budget: the two candidates can never use
        more slots than the pool has.
        """
        request_budget = _resolve_budget(request_budget, max_requests)
        points = _goal_points(want_goal_at, want_goals_at)
        return await self._compare_with_points(
            [left_body, right_body],
            points,
            scope=scope,
            timeout=timeout,
            request_budget=request_budget,
            allow_stutter=allow_stutter,
            complete_document=False,
        )

    async def compare_texts(
        self,
        left_text: str,
        right_text: str,
        *,
        scope: Optional[ObservationScope] = None,
        want_goal_at: Optional[tuple[int, int]] = None,
        want_goals_at: Optional[
            tuple[int, int] | list[tuple[int, int]] | tuple[tuple[int, int], ...]
        ] = None,
        timeout: Optional[float] = None,
        request_budget: Optional[int] = None,
        max_requests: Optional[int] = None,
        allow_stutter: bool = False,
    ) -> EquivalenceReport:
        request_budget = _resolve_budget(request_budget, max_requests)
        points = _goal_points(want_goal_at, want_goals_at)
        return await self._compare_with_points(
            [left_text, right_text],
            points,
            scope=scope,
            timeout=timeout,
            request_budget=request_budget,
            allow_stutter=allow_stutter,
            complete_document=True,
        )

    check_equivalence = compare_texts
    compare_trials = compare_texts
    compare_observations = compare_texts
    observational_equivalence = compare_texts

    async def compare_steps(
        self,
        left_text: str,
        right_text: str,
        *,
        column: int = 0,
        scope: Optional[ObservationScope] = None,
        timeout: Optional[float] = None,
        request_budget: Optional[int] = None,
        allow_stutter: bool = False,
    ) -> EquivalenceReport:
        """Compare two complete documents observed at every line."""
        line_count = max(
            len(left_text.splitlines()) or 1,
            len(right_text.splitlines()) or 1,
        )
        points = [(line, column) for line in range(line_count)]
        return await self.compare_texts(
            left_text,
            right_text,
            scope=scope,
            want_goals_at=points,
            timeout=timeout,
            request_budget=request_budget,
            allow_stutter=allow_stutter,
        )

    async def check_certificate(
        self,
        certificate: object,
        *,
        timeout: Optional[float] = None,
        request_budget: Optional[int] = None,
        max_requests: Optional[int] = None,
    ) -> TrialResult:
        """Replay a kernel certificate in Lean and return the trial result."""
        request_budget = _resolve_budget(request_budget, max_requests)
        source = getattr(certificate, "lean", certificate)
        if not isinstance(source, str):
            raise TypeError("certificate must be Lean source or KernelCertificate")
        return await self.run_text(
            source, timeout=timeout, request_budget=request_budget
        )

    certify = check_certificate
    verify_certificate = check_certificate

    async def _compare_with_points(
        self,
        texts: list[str],
        points: list[tuple[int, int]],
        *,
        scope: Optional[ObservationScope],
        timeout: Optional[float],
        request_budget: Optional[int],
        allow_stutter: bool,
        complete_document: bool,
    ) -> EquivalenceReport:
        if request_budget is not None:
            needed = 2 * (len(points) + 1)
            if needed > request_budget:
                raise BudgetExceeded(
                    f"comparison needs {needed} requests, budget is {request_budget}"
                )
        if complete_document:
            results = await self.run_texts(texts, want_goals_at=points, timeout=timeout)
        else:
            results = await self.run_many(texts, want_goals_at=points, timeout=timeout)
        return compare_trial_results(
            results[0],
            results[1],
            scope,
            allow_stutter=allow_stutter,
        )

    async def close(self) -> None:
        for p in self._paths:
            await self._client.close_file(p)
        self._warmed = False
        while not self._free.empty():
            self._free.get_nowait()


def _shift_diag(diag: dict, delta_lines: int) -> dict:
    out = dict(diag)
    for key in ("range", "fullRange"):
        r = out.get(key)
        if r:
            out[key] = {
                "start": {
                    "line": r["start"]["line"] + delta_lines,
                    "character": r["start"]["character"],
                },
                "end": {
                    "line": r["end"]["line"] + delta_lines,
                    "character": r["end"]["character"],
                },
            }
    return out


def _goal_points(
    single: Optional[
        tuple[int, int] | list[tuple[int, int]] | tuple[tuple[int, int], ...]
    ],
    multiple: Optional[
        tuple[int, int] | list[tuple[int, int]] | tuple[tuple[int, int], ...]
    ],
) -> list[tuple[int, int]]:
    points: list[tuple[int, int]] = []
    if single is not None:
        if _is_point(single):
            points.append((int(single[0]), int(single[1])))
        else:
            points.extend((int(point[0]), int(point[1])) for point in single)
    if multiple is not None:
        if _is_point(multiple):
            candidate = (int(multiple[0]), int(multiple[1]))
            if not points or candidate != points[0]:
                points.append(candidate)
        else:
            points.extend((int(point[0]), int(point[1])) for point in multiple)
    return points


def _is_point(value: object) -> bool:
    return (
        isinstance(value, (tuple, list))
        and len(value) == 2
        and all(isinstance(part, int) for part in value)
    )


def _per_body_goal_points(
    count: int,
    single: Optional[tuple[int, int]],
    multiple: Optional[
        tuple[int, int]
        | list[tuple[int, int]]
        | tuple[tuple[int, int], ...]
        | list[Optional[tuple[int, int] | list[tuple[int, int]]]]
    ],
) -> list[list[tuple[int, int]]]:
    if multiple is None:
        shared = _goal_points(single, None)
        return [list(shared) for _ in range(count)]
    if _is_point(multiple):
        shared = _goal_points(single, multiple)
        return [list(shared) for _ in range(count)]
    # A sequence of per-item specs.  A bare list of points (the usual
    # single-item case) is interpreted as the shared observation list.
    specs = list(multiple)
    if len(specs) == 2 and all(isinstance(part, int) for part in specs):
        shared = _goal_points(single, tuple(specs))
        return [list(shared) for _ in range(count)]
    if all(isinstance(spec, (tuple, list)) and _is_point(spec) for spec in specs):
        shared = _goal_points(single, specs)
        return [list(shared) for _ in range(count)]
    if len(specs) != count:
        raise ValueError(
            f"expected {count} per-item observation specs, got {len(specs)}"
        )
    return [
        _goal_points(None, spec)
        if spec is not None
        else _goal_points(single, None)
        for spec in specs
    ]


def _check_goal_budget(
    points: list[tuple[int, int]], request_budget: Optional[int]
) -> None:
    if request_budget is not None and len(points) > request_budget:
        raise BudgetExceeded(
            f"trial needs {len(points)} goal requests, budget is {request_budget}"
        )


def _resolve_budget(
    request_budget: Optional[int], max_requests: Optional[int]
) -> Optional[int]:
    if (
        request_budget is not None
        and max_requests is not None
        and request_budget != max_requests
    ):
        raise ValueError("request_budget and max_requests disagree")
    return request_budget if request_budget is not None else max_requests
