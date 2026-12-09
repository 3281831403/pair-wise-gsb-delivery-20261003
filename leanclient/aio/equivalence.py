"""Observation-scoped equivalence for short Lean trials.

Two short executions can agree on their final state while disagreeing on the
events that led there.  A proof search has the same shape: two tactic scripts
may both finish with ``no goals`` but pass through different intermediate
goals.  This module keeps the three useful conclusions separate:

* terminal-state agreement --- only the final snapshot is equal;
* full-observation agreement --- every snapshot in the trace is equal;
* scoped agreement --- the snapshots selected by an explicit
  :class:`ObservationScope` are equal.

The result never upgrades one conclusion into another.  When a narrower
observation is equivalent but the full trace is not, the report carries a
first-difference :class:`Counterexample`.  Every applicable equality also
carries a small :class:`KernelCertificate` written as a Lean ``example``
(``by decide``), so it can be replayed by the Lean kernel under exactly the
same observation scope.

The module is deliberately independent of the LSP layer: a trace is any
sequence of hashable/JSON-like snapshots.  :class:`ScratchPool` adapts Lean
``GoalResult`` observations to this representation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional, Sequence


class _Stutter:
    """Sentinel for a step that is permitted to produce no event."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "STUTTER"


STUTTER = _Stutter()
"""Trace entry that may be removed when ``allow_stutter=True``."""


class EquivalenceKind(str, Enum):
    """The strongest equality actually established for a comparison."""

    TERMINAL = "terminal"
    TERMINAL_STATE = "terminal"
    FULL = "full"
    FULL_OBSERVATION = "full"
    SCOPED = "scoped"
    OBSERVATION_SCOPE = "scoped"
    DIFFERENT = "different"
    COUNTEREXAMPLE = "different"
    NOT_EQUIVALENT = "different"


EquivalenceStatus = EquivalenceKind
"""Alias of :class:`EquivalenceKind` for callers that prefer ``status``."""


@dataclass(frozen=True)
class ObservationScope:
    """Which moments of a trace a consumer is allowed to observe.

    ``indices=None`` means the full trace.  Negative indices count from the
    end, so ``-1`` is the final moment.  Trace length is supplied when the
    scope is resolved because ``final`` must remain meaningful for traces of
    different lengths.
    """

    indices: Optional[tuple[int, ...]] = None

    @classmethod
    def full(cls) -> "ObservationScope":
        return cls(None)

    @classmethod
    def final(cls) -> "ObservationScope":
        return cls((-1,))

    final_only = final

    @classmethod
    def terminal(cls) -> "ObservationScope":
        return cls.final()

    @classmethod
    def initial(cls) -> "ObservationScope":
        return cls((0,))

    initial_only = initial

    @classmethod
    def initial_and_final(cls) -> "ObservationScope":
        return cls((0, -1))

    first_and_last = initial_and_final

    @classmethod
    def at(cls, *indices: int) -> "ObservationScope":
        if not indices:
            raise ValueError("an explicit observation scope needs at least one index")
        return cls(tuple(int(i) for i in indices))

    @classmethod
    def explicit(cls, indices: Sequence[int]) -> "ObservationScope":
        return cls.at(*indices)

    @classmethod
    def from_name(cls, name: str) -> "ObservationScope":
        normalized = name.strip().lower().replace("-", "_")
        if normalized in {"full", "trace", "all"}:
            return cls.full()
        if normalized in {"final", "terminal", "last", "final_only"}:
            return cls.final()
        if normalized in {"initial", "first", "initial_only"}:
            return cls.initial()
        if normalized in {
            "initial_and_final",
            "first_and_last",
            "first_and_final",
            "endpoints",
        }:
            return cls.initial_and_final()
        raise ValueError(f"unknown observation scope: {name!r}")

    @property
    def point_indices(self) -> Optional[tuple[int, ...]]:
        return self.indices

    def resolve(self, length: int) -> tuple[int, ...]:
        """Return non-negative trace indices selected by this scope."""
        if self.indices is None:
            return tuple(range(length))
        resolved: list[int] = []
        for index in self.indices:
            index = index + length if index < 0 else index
            if 0 <= index < length:
                resolved.append(index)
        return tuple(resolved)

    def observe(self, trace: Sequence[Any]) -> tuple[Any, ...]:
        return tuple(trace[i] for i in self.resolve(len(trace)))

    project = observe

    def is_full(self, length: int) -> bool:
        return self.indices is None or self.resolve(length) == tuple(range(length))

    def is_terminal_only(self, length: int) -> bool:
        expected = (length - 1,) if length else ()
        return self.resolve(length) == expected

    def narrow(self, *indices: int, length: Optional[int] = None) -> "ObservationScope":
        """Restrict the observation window; an empty explicit window is invalid."""
        if not indices:
            raise ValueError("narrow needs at least one index")
        requested = ObservationScope.at(*indices)
        if self.indices is None:
            return requested
        if length is None:
            allowed = set(requested.indices or ())
            kept = tuple(i for i in self.indices if i in allowed)
            if not kept:
                raise ValueError("narrowed observation scope is empty")
            return ObservationScope.explicit(kept)
        requested_set = set(requested.resolve(length))
        current = set(self.resolve(length))
        return ObservationScope.explicit(sorted(current & requested_set))

    def widen(self, *indices: int, length: Optional[int] = None) -> "ObservationScope":
        """Expand the observation window.  Widening a full scope stays full."""
        if not indices:
            return self
        if self.indices is None:
            return self
        requested = ObservationScope.at(*indices)
        if length is None:
            values = dict.fromkeys((*self.indices, *requested.indices))
            return ObservationScope.explicit(
                sorted(values, key=lambda i: (i < 0, i))
            )
        return ObservationScope.explicit(
            sorted(set(self.resolve(length)) | set(requested.resolve(length)))
        )

    # Names used by the "refine the local observation convention" workflow.
    refine = narrow
    expand = widen

    def describe(self, length: Optional[int] = None) -> str:
        if self.indices is None:
            return "full"
        if length is not None and self.is_terminal_only(length):
            return "terminal"
        return "explicit(" + ",".join(str(i) for i in self.indices) + ")"


@dataclass(frozen=True)
class KernelCertificate:
    """A Lean-checkable certificate for one established equality."""

    kind: EquivalenceKind
    scope: ObservationScope
    statement: str
    lean: str
    name: str
    checked: bool = False


@dataclass(frozen=True)
class Counterexample:
    """First trace position at which two candidates actually differ."""

    index: int
    left: Any
    right: Any
    scope: ObservationScope
    statement: str
    lean: str
    name: str = "counterexample"


@dataclass
class EquivalenceReport:
    """Outcome of comparing two traces or two Lean trial observations."""

    left: tuple[Any, ...]
    right: tuple[Any, ...]
    scope: ObservationScope
    kind: EquivalenceKind
    terminal_equal: bool
    full_equal: bool
    scope_equal: bool
    left_observed: tuple[Any, ...]
    right_observed: tuple[Any, ...]
    counterexample: Optional[Counterexample] = None
    certificates: list[KernelCertificate] = field(default_factory=list)

    @property
    def status(self) -> str:
        return self.kind.value

    @property
    def equivalent(self) -> bool:
        """True when equality holds in the explicitly requested scope."""
        return self.scope_equal

    @property
    def passed(self) -> bool:
        return self.equivalent

    @property
    def is_equivalent(self) -> bool:
        return self.equivalent

    @property
    def terminal_equivalent(self) -> bool:
        return self.terminal_equal

    @property
    def full_equivalent(self) -> bool:
        return self.full_equal

    @property
    def scoped_equivalent(self) -> bool:
        return self.scope_equal

    @property
    def certificate(self) -> Optional[KernelCertificate]:
        if not self.certificates:
            return None
        full = self.certificate_for(EquivalenceKind.FULL)
        if full is not None:
            return full
        terminal_only = self.scope.is_terminal_only(len(self.left)) and (
            self.scope.is_terminal_only(len(self.right))
        )
        if terminal_only:
            terminal = self.certificate_for(EquivalenceKind.TERMINAL)
            if terminal is not None:
                return terminal
        scoped = self.certificate_for(EquivalenceKind.SCOPED)
        if scoped is not None:
            return scoped
        terminal = self.certificate_for(EquivalenceKind.TERMINAL)
        if terminal is not None:
            return terminal
        return self.certificates[0]

    @property
    def lean(self) -> Optional[str]:
        certificate = self.certificate
        return certificate.lean if certificate is not None else None

    @property
    def certified(self) -> bool:
        return bool(self.certificates)

    @property
    def unproven(self) -> bool:
        """True when the full trace is not yet established."""
        return not self.full_equal

    @property
    def full_unproven(self) -> bool:
        return self.unproven

    def certificate_for(
        self, kind: EquivalenceKind | str
    ) -> Optional[KernelCertificate]:
        wanted = EquivalenceKind(kind)
        for certificate in self.certificates:
            if certificate.kind == wanted:
                return certificate
        return None

    def with_scope(self, scope: ObservationScope) -> "EquivalenceReport":
        """Re-evaluate the same traces after refining the observation contract."""
        return compare_traces(self.left, self.right, scope)

    def refine(
        self,
        *indices: int,
        length: Optional[int] = None,
    ) -> "EquivalenceReport":
        return self.with_scope(self.scope.narrow(*indices, length=length))

    def expand(
        self,
        *indices: int,
        length: Optional[int] = None,
    ) -> "EquivalenceReport":
        return self.with_scope(self.scope.widen(*indices, length=length))


# Friendly aliases for downstream callers.
ComparisonResult = EquivalenceReport
Comparison = EquivalenceReport
Verdict = EquivalenceKind
EquivalenceVerdict = EquivalenceKind


class BudgetExceeded(ValueError):
    """An observation request would exceed the caller's explicit budget."""


def _normalise(trace: Sequence[Any], allow_stutter: bool) -> tuple[Any, ...]:
    values = tuple(trace)
    if not allow_stutter:
        return values
    return tuple(v for v in values if v is not STUTTER and v is not None)


def _first_difference(left: Sequence[Any], right: Sequence[Any]) -> Optional[int]:
    for index, (a, b) in enumerate(zip(left, right)):
        if a != b:
            return index
    if len(left) != len(right):
        return min(len(left), len(right))
    return None


def _jsonable(value: Any) -> Any:
    if value is STUTTER:
        return "<stutter>"
    if hasattr(value, "status") and hasattr(value, "goals"):
        return {
            "status": getattr(value, "status"),
            "goals": list(getattr(value, "goals", [])),
            "rendered": getattr(value, "rendered", None),
        }
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


_LEAN_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


def _lean_string(value: Any) -> str:
    text = json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True)
    escaped = "".join(_LEAN_ESCAPES.get(ch, ch) for ch in text)
    return f'"' + escaped + '"'


def _lean_list(values: Sequence[Any]) -> str:
    return "[" + ", ".join(_lean_string(v) for v in values) + "]"


def _lean_certificate(
    kind: EquivalenceKind,
    scope: ObservationScope,
    left: Sequence[Any],
    right: Sequence[Any],
    *,
    name: Optional[str] = None,
) -> KernelCertificate:
    name = name or f"certificate_{kind.value}"
    statement = (
        f"{kind.value} observations agree under scope {scope.describe()} "
        f"({len(left)} vs {len(right)} snapshots)"
    )
    lean = (
        f"-- kernel certificate: {statement}\n"
        f"theorem {name} :\n"
        f"    {_lean_list(left)} = {_lean_list(right)} := by\n"
        f"  decide\n"
        f"#print axioms {name}\n"
    )
    return KernelCertificate(
        kind=kind,
        scope=scope,
        statement=statement,
        lean=lean,
        name=name,
    )


def _lean_counterexample(
    index: int,
    left: Sequence[Any],
    right: Sequence[Any],
    scope: ObservationScope,
    *,
    name: str = "counterexample",
) -> Counterexample:
    statement = (
        f"observations differ at index {index}: "
        f"{_jsonable(left)} ≠ {_jsonable(right)}"
    )
    lean = (
        f"-- counterexample under the original observation: {statement}\n"
        f"theorem {name} :\n"
        f"    {_lean_list(left)} ≠ {_lean_list(right)} := by\n"
        f"  decide\n"
        f"#print axioms {name}\n"
    )
    return Counterexample(
        index=index,
        left=left,
        right=right,
        scope=scope,
        statement=statement,
        lean=lean,
        name=name,
    )


def compare_traces(
    left: Sequence[Any],
    right: Sequence[Any],
    scope: Optional[ObservationScope] = None,
    *,
    allow_stutter: bool = False,
    certificates: bool = True,
    request_budget: Optional[int] = None,
) -> EquivalenceReport:
    """Compare two traces without promoting equalities between scopes.

    ``scope=None`` means full observation.  ``allow_stutter=True`` permits a
    step to produce no event: :data:`STUTTER` entries (and ``None`` snapshots)
    are removed consistently before comparison.

    ``request_budget`` bounds the number of observed moments (two snapshots
    per comparison) that a caller is willing to inspect.  It is a guard rail
    for short exercises; exceeding it raises :class:`BudgetExceeded`.
    """
    scope = scope or ObservationScope.full()
    left_n = _normalise(left, allow_stutter)
    right_n = _normalise(right, allow_stutter)
    left_obs = scope.observe(left_n)
    right_obs = scope.observe(right_n)

    if request_budget is not None:
        needed = len(left_obs) + len(right_obs)
        if needed > request_budget:
            raise BudgetExceeded(
                f"observation needs {needed} snapshot reads, budget is {request_budget}"
            )

    terminal_equal = _terminal_equal(left_n, right_n)
    full_equal = left_n == right_n
    scope_equal = left_obs == right_obs

    if full_equal:
        kind = EquivalenceKind.FULL
    elif (
        scope_equal
        and scope.is_terminal_only(len(left_n))
        and scope.is_terminal_only(len(right_n))
    ):
        kind = EquivalenceKind.TERMINAL
    elif scope_equal:
        kind = EquivalenceKind.SCOPED
    elif terminal_equal:
        kind = EquivalenceKind.TERMINAL
    else:
        kind = EquivalenceKind.DIFFERENT

    report = EquivalenceReport(
        left=left_n,
        right=right_n,
        scope=scope,
        kind=kind,
        terminal_equal=terminal_equal,
        full_equal=full_equal,
        scope_equal=scope_equal,
        left_observed=left_obs,
        right_observed=right_obs,
    )

    if certificates:
        if full_equal:
            report.certificates.append(
                _lean_certificate(
                    EquivalenceKind.FULL,
                    ObservationScope.full(),
                    left_n,
                    right_n,
                    name="certificate_full",
                )
            )
        if terminal_equal:
            report.certificates.append(
                _lean_certificate(
                    EquivalenceKind.TERMINAL,
                    ObservationScope.final(),
                    left_n[-1:] if left_n else (),
                    right_n[-1:] if right_n else (),
                    name="certificate_terminal",
                )
            )
        if scope_equal:
            report.certificates.append(
                _lean_certificate(
                    EquivalenceKind.SCOPED,
                    scope,
                    left_obs,
                    right_obs,
                    name="certificate_scoped",
                )
            )

    if not full_equal:
        index = _first_difference(left_n, right_n)
        assert index is not None
        report.counterexample = _lean_counterexample(
            index,
            left_n,
            right_n,
            ObservationScope.full(),
        )
    return report


def _terminal_equal(left: Sequence[Any], right: Sequence[Any]) -> bool:
    if not left or not right:
        return not left and not right
    return left[-1] == right[-1]


def compare_observations(
    left: Sequence[Any],
    right: Sequence[Any],
    scope: Optional[ObservationScope] = None,
    **kwargs: Any,
) -> EquivalenceReport:
    """Alias of :func:`compare_traces` for goal/observation sequences."""
    return compare_traces(left, right, scope, **kwargs)


def compare_trial_results(
    left: Any,
    right: Any,
    scope: Optional[ObservationScope] = None,
    *,
    allow_stutter: bool = False,
    certificates: bool = True,
    request_budget: Optional[int] = None,
) -> EquivalenceReport:
    """Compare two :class:`~leanclient.aio.scratch.TrialResult` objects.

    Trials produced with several goal observation points compare those
    observations.  Trials with a single ``goal`` fall back to it; trials with
    neither fall back to the diagnostics item order.
    """
    left_trace = _trial_observations(left)
    right_trace = _trial_observations(right)
    return compare_traces(
        left_trace,
        right_trace,
        scope,
        allow_stutter=allow_stutter,
        certificates=certificates,
        request_budget=request_budget,
    )


def _trial_observations(trial: Any) -> list[Any]:
    observations = getattr(trial, "observations", None)
    if observations:
        return list(observations)
    goal = getattr(trial, "goal", None)
    if goal is not None:
        return [goal]
    fallback = getattr(trial, "body_diagnostics", []) or getattr(
        trial, "diagnostics", []
    )
    return list(fallback)


check_equivalence = compare_traces
observational_equivalence = compare_traces
compare_proofs = compare_traces
proof_equivalence = compare_traces


def traces_equivalent(
    left: Sequence[Any],
    right: Sequence[Any],
    scope: Optional[ObservationScope] = None,
    *,
    allow_stutter: bool = False,
) -> bool:
    """Boolean convenience wrapper around :func:`compare_traces`."""
    return compare_traces(left, right, scope, allow_stutter=allow_stutter).equivalent


def observations_equivalent(
    left: Sequence[Any],
    right: Sequence[Any],
    scope: Optional[ObservationScope] = None,
    *,
    allow_stutter: bool = False,
) -> bool:
    return traces_equivalent(left, right, scope, allow_stutter=allow_stutter)


__all__ = [
    "BudgetExceeded",
    "Comparison",
    "ComparisonResult",
    "Counterexample",
    "EquivalenceKind",
    "EquivalenceReport",
    "EquivalenceStatus",
    "EquivalenceVerdict",
    "KernelCertificate",
    "ObservationScope",
    "STUTTER",
    "Verdict",
    "check_equivalence",
    "compare_observations",
    "compare_proofs",
    "compare_traces",
    "compare_trial_results",
    "observational_equivalence",
    "observations_equivalent",
    "proof_equivalence",
    "traces_equivalent",
]
