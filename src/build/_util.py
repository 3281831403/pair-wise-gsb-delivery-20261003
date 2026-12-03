from __future__ import annotations


__lazy_modules__ = {'importlib.metadata', 'packaging.requirements'}

import importlib.metadata
import json
import os
import sys

from collections.abc import Mapping
from dataclasses import dataclass

import packaging.requirements

from packaging.markers import default_environment as _default_marker_environment
from packaging.utils import canonicalize_name

from ._exceptions import BuildException


TYPE_CHECKING = False

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator, Set as AbstractSet
    from typing import Any, Literal

    from ._types import StrPath


_TARGET_SNAPSHOT_SCRIPT = """
import importlib.metadata
import os
import platform
import sys

implementation_version = '{}.{}.{}'.format(
    sys.implementation.version[0],
    sys.implementation.version[1],
    sys.implementation.version[2],
)
if sys.implementation.version[3] != 'final':
    implementation_version += str(sys.implementation.version[3]) + str(sys.implementation.version[4] or 0)

environment = {
    'implementation_name': sys.implementation.name,
    'implementation_version': implementation_version,
    'os_name': os.name,
    'platform_machine': platform.machine(),
    'platform_release': platform.release(),
    'platform_system': platform.system(),
    'platform_version': platform.version(),
    'platform_python_implementation': platform.python_implementation(),
    'python_full_version': platform.python_version(),
    'python_version': '.'.join(platform.python_version_tuple()[:2]),
    'sys_platform': sys.platform,
}

distributions = []
for distribution in importlib.metadata.distributions():
    try:
        requires = list(distribution.requires or ())
    except Exception:
        requires = []
    try:
        name = distribution.metadata.get('Name') or distribution.name
    except Exception:
        name = distribution.name
    distributions.append({'name': name, 'version': distribution.version, 'requires': requires})

import json

print(json.dumps({'environment': environment, 'distributions': distributions, 'executable': sys.executable}))
"""


@dataclass(frozen=True)
class TargetDistribution:
    """A distribution record as visible in a target environment."""

    name: str
    version: str
    requires: tuple[str, ...] = ()


@dataclass(frozen=True)
class UnmetDependency:
    """One unmet dependency chain with the target-side diagnosis."""

    chain: tuple[str, ...]
    package: str
    wanted: str
    found_version: str | None
    reason: Literal['missing', 'version']


class DependencyTarget:
    """
    A fixed view of the Python environment a dependency check is run against.

    A target is a snapshot: the installed distributions (including their
    ``Requires-Dist`` metadata) and the marker environment (Python version and
    platform) are captured together and shared by every selected root and every
    transitive step of the dependency walk.  Metadata from the interpreter
    running ``build`` is never consulted for a target view, so a package that
    happens to be installed in the host cannot satisfy a target requirement.

    Build one with :meth:`from_interpreter` to snapshot another Python
    interpreter, or pass an explicit ``distributions`` mapping/callable and
    ``marker_environment`` for programmatic and test targets.  Passing
    ``target=None`` to the check entry points keeps the historical behaviour
    of checking the current process environment.
    """

    def __init__(
        self,
        distributions: Mapping[str, Any] | Iterable[Any] | Callable[[str], Any] | None = None,
        *,
        marker_environment: Mapping[str, str] | None = None,
        environment: Mapping[str, str] | None = None,
        python_executable: StrPath | None = None,
        label: str | None = None,
    ) -> None:
        self._marker_environment: Mapping[str, str] = dict(marker_environment or environment or {})
        self.python_executable: str | None = (
            os.fspath(python_executable) if python_executable is not None else None
        )
        self.label: str = label or self.python_executable or 'target environment'

        self._catalog: dict[str, Any] = {}
        if distributions is None:
            self._lookup: Callable[[str], Any] = self._lookup_missing
        elif callable(distributions):
            # A caller-provided resolver (for example a test double) owns lookup semantics.
            self._lookup = distributions
        elif isinstance(distributions, Mapping):
            for name, distribution in distributions.items():
                self._store(name, distribution)
            self._lookup = self._catalog_find
        else:
            for distribution in distributions:
                name = getattr(distribution, 'name', None)
                if name is None:
                    name = distribution.metadata['Name']
                self._store(name, distribution)
            self._lookup = self._catalog_find

    @classmethod
    def from_interpreter(
        cls,
        python_executable: StrPath,
        *,
        label: str | None = None,
        timeout: float = 60.0,
    ) -> DependencyTarget:
        """
        Snapshot the marker environment and installed distributions of another
        Python interpreter.

        The snapshot is produced by the target interpreter itself using only the
        standard library, so the target does not need ``packaging`` or ``build``
        installed.  The interpreter is run in isolated mode (``-I``) so host
        ``PYTHONPATH`` and user site-packages cannot leak into the target view.
        """
        import subprocess

        executable = os.fspath(python_executable)
        try:
            result = subprocess.run(  # noqa: S603
                [executable, '-I', '-c', _TARGET_SNAPSHOT_SCRIPT],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=timeout,
                check=True,
            )
        except subprocess.TimeoutExpired as exception:
            msg = f'Timed out while reading dependency metadata from Python interpreter {executable}'
            raise BuildException(msg) from exception
        except (OSError, subprocess.CalledProcessError) as exception:
            detail = getattr(exception, 'stderr', '') or exception
            msg = f'Could not read dependency metadata from Python interpreter {executable}: {detail}'
            raise BuildException(msg) from exception

        try:
            snapshot = json.loads(result.stdout)
        except ValueError as exception:
            msg = f'Invalid dependency metadata snapshot returned by Python interpreter {executable}'
            raise BuildException(msg) from exception

        distributions = [
            TargetDistribution(
                name=item['name'],
                version=item['version'],
                requires=tuple(item.get('requires') or ()),
            )
            for item in snapshot.get('distributions', ())
        ]
        return cls(
            distributions,
            marker_environment=snapshot.get('environment') or {},
            python_executable=executable,
            label=label,
        )

    def _store(self, name: str, distribution: Any) -> None:
        # Keep both the original key and the PEP 503 canonical key so lookups
        # by requirement name and by metadata name resolve to the same record.
        self._catalog[name] = distribution
        self._catalog[canonicalize_name(name)] = distribution

    def _catalog_find(self, name: str) -> Any:
        try:
            return self._catalog[name]
        except KeyError:
            try:
                return self._catalog[canonicalize_name(name)]
            except KeyError:
                raise importlib.metadata.PackageNotFoundError(name) from None

    @staticmethod
    def _lookup_missing(name: str) -> Any:
        raise importlib.metadata.PackageNotFoundError(name)

    def find(self, name: str) -> Any | None:
        """Return the target distribution for ``name`` or ``None`` if absent."""
        try:
            distribution = self._lookup(name)
        except importlib.metadata.PackageNotFoundError:
            return None
        return distribution if distribution is not None else None

    @property
    def marker_environment(self) -> Mapping[str, str]:
        """Base PEP 508 marker environment of the target (``extra`` is added per check)."""
        return self._marker_environment

    def check(self, requirements: Iterable[str]) -> set[tuple[str, ...]]:
        """Check all root requirements against this single target snapshot."""
        return check_dependencies(requirements, target=self)

    def check_one(
        self,
        req_string: str,
        ancestral_req_strings: tuple[str, ...] = (),
        parent_extras: AbstractSet[str] = frozenset(),
    ) -> Iterator[tuple[str, ...]]:
        """Check one root requirement (and its transitive graph) against this target."""
        return check_dependency(
            req_string,
            ancestral_req_strings=ancestral_req_strings,
            parent_extras=parent_extras,
            target=self,
        )


# Descriptive aliases for callers that think in terms of the environment view.
TargetView = DependencyTarget
TargetEnvironment = DependencyTarget


class _CurrentEnvironment:
    """The running interpreter: live ``importlib.metadata`` and process markers."""

    label: str = sys.executable

    @property
    def marker_environment(self) -> Mapping[str, str] | None:
        # ``None`` keeps the historical marker evaluation, which overlays only
        # the selected ``extra`` onto the current process marker environment.
        return None

    def find(self, name: str) -> Any | None:
        try:
            return importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            return None


_CURRENT_ENVIRONMENT = _CurrentEnvironment()


def _resolve_view(target: DependencyTarget | None) -> Any:
    return target if target is not None else _CURRENT_ENVIRONMENT


def interpreter_is_different(
    python_executable: StrPath,
    other: StrPath = sys.executable,
) -> bool:
    """Return whether ``python_executable`` resolves to a different interpreter than ``other``."""
    try:
        return os.path.normcase(os.path.realpath(os.fspath(python_executable))) != os.path.normcase(
            os.path.realpath(os.fspath(other))
        )
    except OSError:
        return os.path.normcase(os.fspath(python_executable)) != os.path.normcase(os.fspath(other))


def check_dependency(
    req_string: str,
    ancestral_req_strings: tuple[str, ...] = (),
    parent_extras: AbstractSet[str] = frozenset(),
    *,
    target: DependencyTarget | None = None,
) -> Iterator[tuple[str, ...]]:
    """
    Verify that a dependency and all of its dependencies are met.

    :param req_string: Requirement string
    :param parent_extras: Extras (eg. "test" in myproject[test])
    :param target: Target view to check against. When omitted, the current
        process environment is checked, preserving the historical behaviour.
    :yields: Unmet dependencies as chains of normalized requirement strings
    """
    yield from _check_dependency(
        req_string,
        ancestral_req_strings,
        parent_extras,
        set(),
        _resolve_view(target),
    )


def check_dependencies(
    requirements: Iterable[str],
    *,
    target: DependencyTarget | None = None,
) -> set[tuple[str, ...]]:
    """
    Check every selected root requirement against one shared target result.

    All roots and the entire transitive dependency graph use the same target
    view and walker state, so a single consistent snapshot backs the whole
    check.  Unmet requirements are still reported once per dependency chain
    that reaches them, so shared dependencies reached from multiple roots keep
    each of their missing sources.

    :param requirements: Root requirement strings (the combined
        ``build-system.requires`` and backend-provided build requirements)
    :param target: Target view; defaults to the current process environment
    :returns: Set of variable-length unmet dependency chains
    """
    view = _resolve_view(target)
    seen: set[str] = set()
    unmet: set[tuple[str, ...]] = set()
    for requirement in requirements:
        req_string = str(requirement)
        for chain in _check_dependency(req_string, (), frozenset(), seen, view):
            unmet.add(chain)
    return unmet


def _marker_is_active(
    req: packaging.requirements.Requirement,
    parent_extras: AbstractSet[str],
    view: Any,
) -> bool:
    extras = frozenset(('',)).union(parent_extras)
    base_environment = view.marker_environment
    for extra in extras:
        if base_environment is None:
            # Historical behaviour: packaging fills every other marker variable
            # from the current process environment.
            environment: dict[str, str] = {'extra': extra}
        else:
            # A target view supplies its own Python/platform values; merge them
            # over the detected defaults so partial descriptions stay complete.
            environment = {**_default_marker_environment(), **dict(base_environment), 'extra': extra}
        if req.marker.evaluate(environment=environment):
            return True
    return False


def _check_dependency(
    req_string: str,
    ancestral_req_strings: tuple[str, ...],
    parent_extras: AbstractSet[str],
    seen: set[str],
    view: Any,
) -> Generator[tuple[str, ...], None, bool]:
    req = packaging.requirements.Requirement(req_string)
    normalised_req_string = str(req)

    # ``seen`` holds requirements already verified as fully satisfied (nothing
    # yielded), so shared subtrees of a diamond dependency graph are walked once.
    # The set is scoped to one check over one target view; results are never
    # shared between different targets or marker/extra contexts.
    if normalised_req_string in seen:
        return True

    # ``Requirement`` doesn't implement ``__eq__`` so we cannot compare reqs for
    # equality directly but the string representation is stable.
    if normalised_req_string in ancestral_req_strings:
        # A cycle is skipped, but its ancestors may still have unmet dependencies.
        return False

    if req.marker and not _marker_is_active(req, parent_extras, view):
        # if the marker conditions are not met for any selected extra, we pretend
        # that the dependency is satisfied.
        return True

    distribution = view.find(req.name)
    if distribution is None:
        # dependency is not installed in the checked environment.
        yield (*ancestral_req_strings, normalised_req_string)
        return False

    if req.specifier and not req.specifier.contains(distribution.version, prereleases=True):
        # the installed version is incompatible.
        yield (*ancestral_req_strings, normalised_req_string)
        return False

    satisfied = True
    for other_req_string in distribution.requires or ():
        # yields transitive dependencies that are not satisfied.
        if not (
            yield from _check_dependency(
                other_req_string,
                (*ancestral_req_strings, normalised_req_string),
                req.extras,
                seen,
                view,
            )
        ):
            satisfied = False

    # unmet requirements are not memoised: they must be reported once per
    # dependency chain that reaches them.
    if satisfied:
        seen.add(normalised_req_string)
    return satisfied


def describe_unmet_dependency(
    dep_chain: tuple[str, ...],
    *,
    target: DependencyTarget | None = None,
) -> UnmetDependency:
    """Return the target-side diagnosis for the last requirement of an unmet chain."""
    view = _resolve_view(target)
    requirement = packaging.requirements.Requirement(dep_chain[-1])
    wanted = str(requirement.specifier) if requirement.specifier else 'any'
    distribution = view.find(requirement.name)
    if distribution is None:
        return UnmetDependency(dep_chain, requirement.name, wanted, None, 'missing')
    return UnmetDependency(dep_chain, requirement.name, wanted, distribution.version, 'version')


def format_unmet_dependencies(
    unmet: AbstractSet[tuple[str, ...]],
    *,
    target: DependencyTarget | None = None,
) -> str:
    view = _resolve_view(target)
    body = ''.join(_format_missing_dependency(chain, view) for chain in sorted(unmet))
    return f'Unmet dependencies (checked against {view.label}):{body}'


def _format_missing_dependency(dep_chain: tuple[str, ...], view: Any) -> str:
    requirement = packaging.requirements.Requirement(dep_chain[-1])
    distribution = view.find(requirement.name)
    if distribution is None:
        found = 'not installed'
    else:
        found = distribution.version
    wanted = str(requirement.specifier) if requirement.specifier else 'any'
    return f'\n\t{_format_dep_chain(dep_chain)}\n\t\twanted: {wanted}\n\t\tfound: {found}'


def _format_dep_chain(dep_chain: tuple[str, ...]) -> str:
    return ' -> '.join(dep.partition(';')[0].strip() for dep in dep_chain)


__all__ = [
    'DependencyTarget',
    'TargetDistribution',
    'TargetEnvironment',
    'TargetView',
    'UnmetDependency',
    'check_dependencies',
    'check_dependency',
    'describe_unmet_dependency',
    'format_unmet_dependencies',
    'interpreter_is_different',
]
