"""Static candidate collection for the discovery diagnostic.

Static enumeration mirrors the candidate order :func:`python_discovery.propose_interpreters` uses -- explicit spec path
and try-first paths, the running interpreter, Windows registry entries on Windows, then ``PATH`` -- but only reads
filesystem and registry metadata. It never launches an interpreter, so candidates discovery did not reach can be
reported without side effects.
"""

from __future__ import annotations

__lazy_modules__ = [
    "os",
    "sys",
]

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from python_discovery import PythonSpec
from python_discovery._discovery import get_paths, path_exe_finder

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

_SOURCE_TRY_FIRST: Final[str] = "try-first"
_SOURCE_EXPLICIT: Final[str] = "explicit"
_SOURCE_CURRENT: Final[str] = "current"
_SOURCE_REGISTRY: Final[str] = "registry"
_SOURCE_PATH: Final[str] = "path"


@dataclass(frozen=True)
class StaticCandidate:
    """A candidate found without launching it.

    :param executable: the path the interpreter would be launched from
    :param source: the static source that listed it (``try-first``, ``registry``, ``path`` ...)
    :param reason: why no probe evidence exists, ``None`` when the candidate could still be probed later

    """

    executable: str
    source: str
    reason: str | None = None


def static_candidates(
    spec: PythonSpec,
    try_first_with: Sequence[str],
    env: Mapping[str, str],
) -> Iterator[StaticCandidate]:
    """Yield every static candidate in the same order discovery probes them.

    The same interpreter can be listed by several sources -- a registry entry and a PATH alias, for instance -- so each
    occurrence is yielded separately with its own source; the diagnostic merges them afterwards by resolved identity.

    :param spec: the parsed spec being diagnosed
    :param try_first_with: the try-first paths discovery probes first
    :param env: environment mapping used to resolve ``PATH``
    :yields: each static candidate occurrence with its source

    """

    def emit(exe_path: str | os.PathLike[str], source: str, reason: str | None = None) -> Iterator[StaticCandidate]:
        yield StaticCandidate(os.path.abspath(os.fspath(exe_path)), source, reason)

    # An absolute spec path short-circuits the whole pipeline to that single executable.
    if spec.is_abs and spec.path is not None:
        reason = None if Path(spec.path).exists() else "path does not exist, so no probe could run"
        yield from emit(spec.path, _SOURCE_EXPLICIT, reason)
        return

    if spec.path is not None and os.path.dirname(spec.path):
        yield from emit(spec.path, _SOURCE_EXPLICIT)
    for py_exe in try_first_with:
        reason = None if Path(py_exe).exists() else "path does not exist, so no probe could run"
        yield from emit(py_exe, _SOURCE_TRY_FIRST, reason)

    if spec.path is None:
        yield from _current_candidates(emit)
        if sys.platform == "win32":  # pragma: win32 cover
            yield from _registry_candidates(spec, emit)
        yield from _path_candidates(spec, env, emit)


def _current_candidates(emit) -> Iterator[StaticCandidate]:
    import python_discovery  # ruff:ignore[import-outside-top-level] deferred so the import stays lazy on non-Windows

    current = python_discovery.PythonInfo.current_system(None)
    yield from emit(str(current.executable), _SOURCE_CURRENT)


def _path_candidates(spec: PythonSpec, env: Mapping[str, str], emit) -> Iterator[StaticCandidate]:
    find_candidates = path_exe_finder(spec)
    for directory in get_paths(env):
        for exe, _impl_must_match in find_candidates(directory):
            yield from emit(str(exe), _SOURCE_PATH)


if sys.platform == "win32":  # pragma: win32 cover

    def _registry_candidates(spec: PythonSpec, emit) -> Iterator[StaticCandidate]:
        # Local import keeps winreg out of the module on non-Windows hosts.
        # Import through the same name the registry proposer resolves, so a patched discovery stays in sync with the
        # probing pipeline instead of bypassing it.
        from python_discovery._windows._propose import discover_pythons  # ruff:ignore[import-private-name]

        implementation_by_org: Final[dict[str, str]] = {
            "ContinuumAnalytics": "CPython",
            "PythonCore": "CPython",
        }
        for company, major, minor, arch, threaded, exe, _args in discover_pythons():
            implementation = implementation_by_org.get(company, company)
            # Keyword arguments keep the registry spec aligned with the proposer's own construction in _windows.
            registry_spec = PythonSpec(
                "",
                implementation,
                major,
                minor,
                None,
                arch,
                exe,
                free_threaded=threaded,
            )
            # The registry proposer probes CPython entries that pre-match; others are skipped before any probe.
            skip_pre_filter = implementation.lower() != "cpython"
            if skip_pre_filter or registry_spec.satisfies(spec):
                reason = None if Path(exe).exists() else "registry path does not exist, so no probe could run"
                yield from emit(exe, _SOURCE_REGISTRY, reason)

else:

    def _registry_candidates(spec: PythonSpec, emit) -> Iterator[StaticCandidate]:  # noqa: ARG001
        yield from ()


__all__ = [
    "StaticCandidate",
    "static_candidates",
]
