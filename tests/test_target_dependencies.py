# SPDX-License-Identifier: MIT

from __future__ import annotations

import importlib.metadata
import sys

from types import SimpleNamespace
from pathlib import Path
from typing import Any

import pytest

import build
from build import (
    DependencyTarget,
    check_dependencies,
    check_dependency,
    describe_unmet_dependency,
    format_unmet_dependencies,
)
from build._builder import ProjectBuilder


WIN_ENV = {
    'python_version': '3.12',
    'python_full_version': '3.12.14',
    'sys_platform': 'win32',
    'os_name': 'nt',
    'platform_system': 'Windows',
}

FLIT_PACKAGE = str(Path(__file__).resolve().parent / 'packages' / 'test-flit')


def _distribution(version: str = '1.0.0', requires: list[str] | tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(version=version, requires=list(requires))


def _target(
    catalog: dict[str, Any],
    *,
    environment: dict[str, str] | None = None,
    label: str = 'target',
) -> DependencyTarget:
    return DependencyTarget(catalog, marker_environment=environment or dict(WIN_ENV), label=label)


def test_acceptance_scenario_target_missing_helper_along_root() -> None:
    # The host (current process view) happens to have helper 2; the target only has root 1.
    host_catalog = {
        'root': _distribution('1', ['helper>=2']),
        'helper': _distribution('2'),
    }
    target_catalog = {'root': _distribution('1', ['helper>=2'])}

    host = _target(host_catalog, label='host')
    target = _target(target_catalog, label='other-interpreter')

    assert check_dependencies({'root>=1'}, target=host) == set()

    unmet = check_dependencies({'root>=1'}, target=target)
    assert unmet == {('root>=1', 'helper>=2')}
    assert list(check_dependency('root>=1', target=target)) == [('root>=1', 'helper>=2')]
    assert target.check(['root>=1']) == {('root>=1', 'helper>=2')}

    report = format_unmet_dependencies(unmet, target=target)
    assert 'checked against other-interpreter' in report
    assert 'root>=1 -> helper>=2' in report
    assert 'wanted: >=2' in report
    found_line = next(line for line in report.splitlines() if 'found:' in line)
    assert found_line.strip() == 'found: not installed'

    diagnosis = describe_unmet_dependency(('root>=1', 'helper>=2'), target=target)
    assert diagnosis.package == 'helper'
    assert diagnosis.reason == 'missing'
    assert diagnosis.found_version is None


def test_version_mismatch_reports_target_version_not_host_version() -> None:
    target = _target(
        {'root': _distribution('1', ['helper>=2']), 'helper': _distribution('1')},
        label='target-with-old-helper',
    )
    host = _target(
        {'root': _distribution('1', ['helper>=2']), 'helper': _distribution('2')},
        label='host',
    )

    unmet = check_dependencies({'root>=1'}, target=target)
    assert unmet == {('root>=1', 'helper>=2')}

    target_report = format_unmet_dependencies(unmet, target=target)
    target_found = next(line for line in target_report.splitlines() if 'found:' in line).strip()
    assert target_found == 'found: 1'

    host_report = format_unmet_dependencies({('root>=1', 'helper>=2')}, target=host)
    host_found = next(line for line in host_report.splitlines() if 'found:' in line).strip()
    assert host_found == 'found: 2'

    diagnosis = describe_unmet_dependency(('root>=1', 'helper>=2'), target=target)
    assert diagnosis.reason == 'version'
    assert diagnosis.found_version == '1'
    assert diagnosis.wanted == '>=2'


def test_target_passes_after_package_is_added() -> None:
    target = _target({'root': _distribution('1', ['helper>=2'])})
    assert check_dependencies({'root>=1'}, target=target) == {('root>=1', 'helper>=2')}

    installed = _target(
        {'root': _distribution('1', ['helper>=2']), 'helper': _distribution('2')},
        label='target-after-install',
    )
    assert check_dependencies({'root>=1'}, target=installed) == set()
    assert format_unmet_dependencies(set(), target=installed) == (
        'Unmet dependencies (checked against target-after-install):'
    )


def test_shared_dependency_reached_by_two_roots_keeps_both_sources() -> None:
    target = _target(
        {
            'root_a': _distribution('1', ['shared>=1']),
            'root_b': _distribution('1', ['shared>=1']),
        }
    )
    assert check_dependencies({'root_a>=1', 'root_b>=1'}, target=target) == {
        ('root_a>=1', 'shared>=1'),
        ('root_b>=1', 'shared>=1'),
    }

    deep = _target(
        {
            'root_a': _distribution('1', ['shared>=1']),
            'root_b': _distribution('1', ['shared>=1']),
            'shared': _distribution('1', ['shared_child']),
        }
    )
    assert check_dependencies({'root_a>=1', 'root_b>=1'}, target=deep) == {
        ('root_a>=1', 'shared>=1', 'shared_child'),
        ('root_b>=1', 'shared>=1', 'shared_child'),
    }


def test_marker_environment_is_isolated_per_target() -> None:
    def marker_target(sys_platform: str, python_version: str) -> DependencyTarget:
        return _target(
            {'root': _distribution('1', ['platform_dep; sys_platform == "win32"'])},
            environment={'sys_platform': sys_platform, 'python_version': python_version},
            label=sys_platform,
        )

    windows = marker_target('win32', '3.12')
    linux = marker_target('linux', '3.12')

    expected_chain = ('root>=1', 'platform_dep; sys_platform == "win32"')
    assert check_dependencies({'root>=1'}, target=windows) == {expected_chain}
    assert check_dependencies({'root>=1'}, target=linux) == set()
    # A correct result from one target must not be reused for another target,
    # and re-checking the first target still reports its own gap.
    assert check_dependencies({'root>=1'}, target=windows) == {expected_chain}

    old_python = _target(
        {'root': _distribution('1', ['python_dep; python_version >= "3.12"'])},
        environment={'sys_platform': 'win32', 'python_version': '3.11'},
        label='py311',
    )
    new_python = _target(
        {'root': _distribution('1', ['python_dep; python_version >= "3.12"'])},
        environment={'sys_platform': 'win32', 'python_version': '3.13'},
        label='py313',
    )
    assert check_dependencies({'root>=1'}, target=old_python) == set()
    assert check_dependencies({'root>=1'}, target=new_python) == {
        ('root>=1', 'python_dep; python_version >= "3.12"')
    }


def test_extra_selection_is_scoped_per_check() -> None:
    target = _target({'root': _distribution('1', ['helper; extra == "dev"'])})

    assert check_dependencies({'root[dev]'}, target=target) == {('root[dev]', 'helper; extra == "dev"')}
    assert check_dependencies({'root'}, target=target) == set()
    # One shared walk over both roots keeps only the extra-active source.
    assert check_dependencies({'root', 'root[dev]'}, target=target) == {
        ('root[dev]', 'helper; extra == "dev"')
    }


def test_callable_provider_and_canonical_name_lookup() -> None:
    catalog = {'Demo_Core': _distribution('2.0.0', ['helper>=2']), 'helper': _distribution('2')}

    def provider(name: str) -> SimpleNamespace:
        canonical = name.lower().replace('_', '-')
        for key, value in catalog.items():
            if key.lower().replace('_', '-') == canonical:
                return value
        raise importlib.metadata.PackageNotFoundError(name)

    target = DependencyTarget(provider, marker_environment=WIN_ENV, label='provider')
    assert check_dependencies({'demo-core>=1'}, target=target) == set()

    def missing_provider(name: str) -> SimpleNamespace:
        raise importlib.metadata.PackageNotFoundError(name)

    missing_target = DependencyTarget(missing_provider)
    assert check_dependencies({'anything>=1'}, target=missing_target) == {('anything>=1',)}


def test_legacy_call_without_target_checks_current_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> SimpleNamespace:
        if name == 'gsb_fake_bar':
            return _distribution('1.0.0')
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, 'distribution', missing)

    assert list(check_dependency('gsb-definitely-missing-56738')) == [('gsb-definitely-missing-56738',)]
    assert list(check_dependency('gsb_fake_bar>=2')) == [('gsb_fake_bar>=2',)]

    report = format_unmet_dependencies({('gsb_fake_bar>=2',)})
    assert f'Unmet dependencies (checked against {sys.executable}):' in report
    assert 'wanted: >=2' in report
    assert 'found: 1.0.0' in report

    missing_report = format_unmet_dependencies({('gsb-definitely-missing-56738',)})
    assert 'found: not installed' in missing_report


def test_duck_typed_builder_legacy_path_and_target_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Mirrors the author acceptance probe: an unbound check call on a minimal
    # stand-in, with the host metadata patched in.
    local = {
        'root': _distribution('1', ['helper>=2']),
        'helper': _distribution('2'),
    }

    def simulated(name: str) -> SimpleNamespace:
        if name not in local:
            raise importlib.metadata.PackageNotFoundError(name)
        return local[name]

    monkeypatch.setattr(importlib.metadata, 'distribution', simulated)

    legacy_src = SimpleNamespace(
        build_system_requires={'root>=1'},
        get_requires_for_build=lambda *args: set(),
    )
    assert ProjectBuilder.check_dependencies(legacy_src, 'wheel') == set()

    target = _target({'root': _distribution('1', ['helper>=2'])}, label='injected')
    target_src = SimpleNamespace(
        build_system_requires={'root>=1'},
        get_requires_for_build=lambda *args: set(),
        _dependency_target_override=target,
    )
    assert ProjectBuilder.check_dependencies(target_src, 'wheel') == {('root>=1', 'helper>=2')}


def test_project_builder_uses_explicit_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ProjectBuilder,
        'get_requires_for_build',
        lambda self, distribution, config_settings=None: {'root>=1'},
    )

    builder = ProjectBuilder(FLIT_PACKAGE)

    target = _target({'root': _distribution('1', ['helper>=2'])}, label='explicit')
    missing = builder.check_dependencies('wheel', target=target)
    assert ('root>=1', 'helper>=2') in missing
    assert ('flit_core<4,>=2',) in missing
    assert builder.dependency_target is target


def test_project_builder_snapshots_other_interpreter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ProjectBuilder,
        'get_requires_for_build',
        lambda self, distribution, config_settings=None: {'root>=1'},
    )

    target = _target({'root': _distribution('1', ['helper>=2'])}, label='other-python')
    calls: list[str] = []

    def fake_from_interpreter(cls: type[DependencyTarget], executable: str, **kwargs: Any) -> DependencyTarget:
        calls.append(executable)
        return target

    monkeypatch.setattr(DependencyTarget, 'from_interpreter', classmethod(fake_from_interpreter))

    other_python = str(Path(FLIT_PACKAGE).parent / 'nonexistent-other-python.exe')
    builder = ProjectBuilder(FLIT_PACKAGE, python_executable=other_python)
    assert ('root>=1', 'helper>=2') in builder.check_dependencies('wheel')
    assert calls == [other_python]
    assert builder.dependency_target is target


def test_default_builder_keeps_current_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ProjectBuilder,
        'get_requires_for_build',
        lambda self, distribution, config_settings=None: {'root>=1'},
    )

    def fail_snapshot(cls: type[DependencyTarget], executable: str, **kwargs: Any) -> DependencyTarget:
        raise AssertionError('the running interpreter must not be snapshotted as a target')

    monkeypatch.setattr(DependencyTarget, 'from_interpreter', classmethod(fail_snapshot))

    def missing_distribution(name: str) -> SimpleNamespace:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, 'distribution', missing_distribution)

    builder = ProjectBuilder(FLIT_PACKAGE)
    missing = builder.check_dependencies('wheel')
    assert ('root>=1',) in missing
    assert ('flit_core<4,>=2',) in missing
    assert builder.dependency_target is None


def test_from_interpreter_snapshots_real_environment() -> None:
    target = DependencyTarget.from_interpreter(sys.executable)
    assert target.label == sys.executable
    assert target.marker_environment['python_version'] == '.'.join(str(part) for part in sys.version_info[:2])
    assert target.marker_environment['sys_platform'] == sys.platform

    # A name absent from every real environment is reported against the snapshot.
    assert check_dependencies({'gsb-no-such-package-56738>=1'}, target=target) == {
        ('gsb-no-such-package-56738>=1',)
    }


def test_public_api_exports() -> None:
    assert build.DependencyTarget is DependencyTarget
    assert build.TargetView is DependencyTarget
    assert build.TargetEnvironment is DependencyTarget
    assert build.check_dependencies is check_dependencies
    assert build.check_dependency is check_dependency
    assert build.format_unmet_dependencies is format_unmet_dependencies
    assert build.describe_unmet_dependency is describe_unmet_dependency
