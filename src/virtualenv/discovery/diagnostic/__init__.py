"""Read-only diagnostics for the interpreter discovery used by ``virtualenv``.

The diagnostic re-runs the exact discovery pipeline a creation would use -- same spec parsing, same candidate order and
same matching rules -- but instead of building an environment it records what happened to every candidate. Candidates
that the lazy pipeline never reaches are still reported, from static sources only, and are marked as not probed, so no
interpreter is launched just to complete the report.
"""

from __future__ import annotations

__lazy_modules__ = [
    "os",
    "python_discovery",
]

import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Final

from python_discovery import PythonSpec
from python_discovery._compat import fs_path_id
from python_discovery._discovery import propose_interpreters

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from python_discovery import PyInfoCache, PythonInfo


class ProbeStatus(str, Enum):
    """What happened when discovery considered a candidate.

    :cvar PROBE_FAILED: the candidate was launched but could not be interrogated
    :cvar MISMATCH: the candidate was probed but its architecture or version did not satisfy the spec
    :cvar SELECTED: the candidate was probed, matched and was chosen by discovery
    :cvar NOT_PROBED: discovery stopped before reaching this candidate, so only static evidence was collected

    """

    PROBE_FAILED = "probe-failed"
    MISMATCH = "mismatch"
    SELECTED = "selected"
    NOT_PROBED = "not-probed"


@dataclass(frozen=True)
class CandidateReport:
    """One candidate interpreter and everything discovery knows about it.

    :param executable: the path discovery used to launch (or would launch) the interpreter
    :param resolved_executable: the real file after links and junctions are followed, the de-duplication identity
    :param sources: every static source that listed this candidate, in discovery order
    :param status: whether it was probed, rejected, selected or never reached
    :param reason: human-readable detail for :attr:`status`, such as the rejected architecture or version
    :param info: the interrogated interpreter information, ``None`` when probing failed or never ran

    """

    executable: str
    resolved_executable: str
    sources: tuple[str, ...]
    status: ProbeStatus
    reason: str | None = None
    info: PythonInfo | None = None


@dataclass(frozen=True)
class DiscoveryReport:
    """The full diagnostic outcome for one interpreter spec.

    :param spec: the raw spec string the report was built for
    :param try_first_with: the explicit try-first paths handed to discovery
    :param candidates: every candidate, in discovery order, including never-probed ones
    :param selected: the chosen candidate, or ``None`` when nothing matched

    """

    spec: str
    try_first_with: tuple[str, ...]
    candidates: tuple[CandidateReport, ...]
    selected: CandidateReport | None

    def candidates_with_status(self, status: ProbeStatus) -> tuple[CandidateReport, ...]:
        """Return the candidates currently reported with *status*.

        :param status: the status to filter by
        :returns: the matching candidates, in report order

        """
        return tuple(candidate for candidate in self.candidates if candidate.status is status)


@dataclass
class _CandidateBuilder:
    # Mutable accumulation state for one candidate, keyed by its resolved interpreter identity.
    executable: str
    resolved_executable: str
    sources: list[str] = field(default_factory=list)
    status: ProbeStatus = ProbeStatus.NOT_PROBED
    reason: str | None = None
    info: PythonInfo | None = None

    def build(self) -> CandidateReport:
        return CandidateReport(
            executable=self.executable,
            resolved_executable=self.resolved_executable,
            sources=tuple(self.sources),
            status=self.status,
            reason=self.reason,
            info=self.info,
        )


def diagnose(
    spec: str,
    try_first_with: Iterable[str] | None = None,
    cache: PyInfoCache | None = None,
    env: Mapping[str, str] | None = None,
) -> DiscoveryReport:
    """Run discovery for *spec* read-only and report every candidate without creating an environment.

    A static phase first records every candidate and all its origins in discovery order, without launching anything. A
    probing phase then drives the same :func:`python_discovery` generator a creation uses, annotating only the
    candidates discovery reaches. The selected interpreter is therefore identical to what
    :func:`virtualenv.discovery.builtin.get_interpreter` returns, while late candidates stay unprobed.

    :param spec: the interpreter spec, a path or a name, parsed exactly as for creation
    :param try_first_with: the interpreter paths to check before the rest, as ``--try-first-with`` provides
    :param cache: interpreter metadata cache, the same cache a creation would use; ``None`` disables caching
    :param env: environment mapping for ``PATH`` and registry lookups, defaults to :data:`os.environ`
    :returns: the report describing each candidate and the selection

    """
    env = os.environ if env is None else env
    first_with: Final[tuple[str, ...]] = tuple(try_first_with or ())
    parsed_spec: Final[PythonSpec] = PythonSpec.from_string_spec(spec)
    builders: Final[dict[str, _CandidateBuilder]] = {}
    order: Final[list[str]] = []

    def builder_for(exe_path: str, source: str) -> _CandidateBuilder:
        resolved = _resolved_id(exe_path)
        if resolved not in builders:
            builders[resolved] = _CandidateBuilder(executable=exe_path, resolved_executable=resolved)
            order.append(resolved)
        builder = builders[resolved]
        if source not in builder.sources:
            builder.sources.append(source)
        return builder

    _collect_static(parsed_spec, first_with, env, builder_for)
    selected_key = _run_probes(parsed_spec, first_with, cache, env, builders)
    candidates = tuple(builders[key].build() for key in order)
    return DiscoveryReport(
        spec=spec,
        try_first_with=first_with,
        candidates=candidates,
        selected=builders[selected_key].build() if selected_key is not None else None,
    )


def _run_probes(
    spec: PythonSpec,
    try_first_with: Sequence[str],
    cache: PyInfoCache | None,
    env: Mapping[str, str],
    builders: dict[str, _CandidateBuilder],
) -> str | None:
    if spec.is_abs and spec.path is not None:
        return _probe_explicit(spec, cache, env, builders)
    selected_key: str | None = None
    for probed in _propose_with_failures(spec, try_first_with, cache, env):
        if isinstance(probed, _ProbeFailure):
            key = _resolved_id(probed.executable)
            builder = builders.get(key)
            if builder is not None:
                builder.status = ProbeStatus.PROBE_FAILED
                builder.reason = f"could not interrogate the interpreter: {probed.error}"
            continue
        interpreter, impl_must_match = probed
        key = _resolved_id(str(interpreter.executable))
        builder = builders.get(key)
        if builder is None:  # pragma: no cover - static enumeration lists every candidate the generator can yield
            builder = _CandidateBuilder(executable=str(interpreter.executable), resolved_executable=key)
            builders[key] = builder
        builder.info = interpreter
        if interpreter.satisfies(spec, impl_must_match=impl_must_match):
            builder.status = ProbeStatus.SELECTED
            builder.reason = "matched the spec and was selected by discovery"
            selected_key = key
            break
        builder.status = ProbeStatus.MISMATCH
        builder.reason = _mismatch_reason(interpreter, spec)
    return selected_key


@dataclass(frozen=True)
class _ProbeFailure:
    # A failed interrogation kept out-of-band so the diagnostic loop can attribute it by executable path.
    executable: str
    error: Exception


def _propose_with_failures(
    spec: PythonSpec,
    try_first_with: Sequence[str],
    cache: PyInfoCache | None,
    env: Mapping[str, str],
) -> Iterator[_ProbeFailure | tuple[PythonInfo, bool]]:
    # Drive the real generator, but turn interrogation errors into _ProbeFailure records instead of aborting the run.
    from python_discovery import PythonInfo  # ruff:ignore[import-outside-top-level]

    original_from_exe = PythonInfo.from_exe

    def guarded_from_exe(exe: str, *args, **kwargs):
        try:
            return original_from_exe(exe, *args, **kwargs)
        except Exception as exception:  # noqa: BLE001 - the report, not the caller, owns the failure
            return _ProbeFailure(os.path.abspath(os.fspath(exe)), exception)

    PythonInfo.from_exe = staticmethod(guarded_from_exe)  # type: ignore[method-assign]
    try:
        for interpreter, impl_must_match in propose_interpreters(spec, try_first_with, cache, env):
            if isinstance(interpreter, _ProbeFailure):
                yield interpreter
            else:
                yield interpreter, impl_must_match
    finally:
        PythonInfo.from_exe = original_from_exe  # type: ignore[method-assign]


def _probe_explicit(
    spec: PythonSpec,
    cache: PyInfoCache | None,
    env: Mapping[str, str],
    builders: dict[str, _CandidateBuilder],
) -> str | None:
    # An absolute path bypasses the generator and probes that one executable directly, so a failed probe surfaces here.
    from python_discovery import PythonInfo  # ruff:ignore[import-outside-top-level]

    exe_path = os.path.abspath(spec.path)  # type: ignore[arg-type]
    builder = builders[_resolved_id(exe_path)]
    try:
        interpreter = PythonInfo.from_exe(exe_path, cache, raise_on_error=True, env=env)
    except Exception as exception:  # noqa: BLE001 - report every interrogation failure instead of aborting the run
        builder.status = ProbeStatus.PROBE_FAILED
        builder.reason = f"could not interrogate the interpreter: {exception}"
        return None
    builder.info = interpreter
    if interpreter.satisfies(spec, impl_must_match=True):
        builder.status = ProbeStatus.SELECTED
        builder.reason = "matched the explicit path and was selected by discovery"
        return _resolved_id(exe_path)
    builder.status = ProbeStatus.MISMATCH
    builder.reason = _mismatch_reason(interpreter, spec)
    return None


def _mismatch_reason(interpreter: PythonInfo, spec: PythonSpec) -> str:
    if spec.architecture is not None and spec.architecture != interpreter.architecture:
        return f"architecture mismatch: wanted {spec.architecture}-bit, found {interpreter.architecture}-bit"
    wanted = ".".join(str(part) for part in (spec.major, spec.minor, spec.micro) if part is not None)
    found = interpreter.version_str
    if wanted:
        return f"version mismatch: wanted {wanted}, found {found}"
    return f"did not satisfy the spec; found {interpreter.implementation} {found} {interpreter.architecture}-bit"


def _collect_static(
    spec: PythonSpec,
    try_first_with: Sequence[str],
    env: Mapping[str, str],
    builder_for: Callable[[str, str], _CandidateBuilder],
) -> None:
    from .sources import static_candidates  # ruff:ignore[import-outside-top-level] keeps platform imports local

    for static in static_candidates(spec, try_first_with, env):
        builder = builder_for(static.executable, static.source)
        if builder.status is ProbeStatus.NOT_PROBED:
            builder.reason = static.reason


def _resolved_id(exe_path: str) -> str:
    # Mirror the identity discovery de-duplicates on: case-insensitive on Windows, symlink/junction aware everywhere.
    return fs_path_id(str(Path(exe_path).resolve()))


def format_report(report: DiscoveryReport) -> str:
    """Render *report* as a human-readable, machine-stable text block.

    :param report: the report produced by :func:`diagnose`
    :returns: the formatted report text

    """
    lines = [f"interpreter discovery diagnostic for spec {report.spec!r}"]
    if report.try_first_with:
        lines.append(f"try-first-with: {', '.join(report.try_first_with)}")
    for position, candidate in enumerate(report.candidates, start=1):
        lines.append(f"{position}. {candidate.executable} [{candidate.status.value}]")
        lines.append(f"   resolved: {candidate.resolved_executable}")
        lines.append(f"   sources: {', '.join(candidate.sources)}")
        if candidate.reason is not None:
            lines.append(f"   reason: {candidate.reason}")
    if report.selected is None:
        lines.append("result: no interpreter matched the spec")
    else:
        lines.append(f"result: selected {report.selected.executable}")
    return "\n".join(lines)


__all__ = [
    "CandidateReport",
    "DiscoveryReport",
    "ProbeStatus",
    "diagnose",
    "format_report",
]
