from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from python_discovery import PythonInfo

from virtualenv.discovery.builtin import get_interpreter
from virtualenv.discovery.diagnostic import ProbeStatus, diagnose, format_report
from virtualenv.info import IS_WIN

if TYPE_CHECKING:
    from collections.abc import MutableMapping

pytestmark = pytest.mark.skipif(not IS_WIN, reason="registry and junction discovery is Windows-only")


def test_diagnostic_matches_real_selection_and_keeps_two_sources(
    discovery_landscape, registry_match, landscape_env: MutableMapping[str, str]
) -> None:
    spec = "3.11-64"
    report = diagnose(spec, [str(discovery_landscape["try_exe"])], env=landscape_env)

    # the diagnostic selects exactly what a same-argument creation lookup would
    chosen = get_interpreter(spec, [str(discovery_landscape["try_exe"])], env=landscape_env)
    assert chosen is not None
    selected = report.selected
    assert selected is not None
    assert os.path.normcase(selected.resolved_executable) == os.path.normcase(
        str(Path(chosen.system_executable or chosen.executable).resolve())
    )

    # the matching interpreter is one record reached through both registry and PATH
    assert selected.status is ProbeStatus.SELECTED
    assert tuple(selected.sources) == ("registry", "path")
    # the read-only run launched no interpreter of its own
    assert discovery_landscape["popen_calls"] == []


def test_try_first_architecture_mismatch_is_classified(
    discovery_landscape, registry_match, landscape_env
) -> None:
    report = diagnose("3.11-64", [str(discovery_landscape["try_exe"])], env=landscape_env)

    matches = [c for c in report.candidates if c.executable == os.path.abspath(str(discovery_landscape["try_exe"]))]
    assert len(matches) == 1
    candidate = matches[0]
    assert candidate.status is ProbeStatus.MISMATCH
    assert candidate.sources == ("try-first",)
    assert "architecture mismatch" in (candidate.reason or "")
    assert candidate.info is not None and candidate.info.architecture == 32


def test_only_necessary_probes_run_and_late_candidate_is_untouched(
    discovery_landscape, registry_match, landscape_env
) -> None:
    # from_exe raises if the late venv is reached and the Popen guard fails any real launch, so not-probed is proven
    report = diagnose("3.11-64", [str(discovery_landscape["try_exe"])], env=landscape_env)

    late = [c for c in report.candidates if c.executable == os.path.abspath(str(discovery_landscape["late_exe"]))]
    assert len(late) == 1
    late_candidate = late[0]
    assert late_candidate.status is ProbeStatus.NOT_PROBED
    assert late_candidate.sources == ("path",)
    assert late_candidate.info is None

    probed = [c for c in report.candidates if c.status is not ProbeStatus.NOT_PROBED]
    late_resolved = os.path.normcase(late_candidate.resolved_executable)
    assert all(os.path.normcase(c.resolved_executable) != late_resolved for c in probed)
    # no interpreter subprocess was started for the whole diagnostic
    assert discovery_landscape["popen_calls"] == []


def test_report_distinguishes_all_four_outcomes(
    discovery_landscape, registry_match, landscape_env, mocker
) -> None:
    # a broken try-first executable fails interrogation, adding the probe-failed outcome to the other three
    broken_exe = discovery_landscape["try_dir"] / "broken.exe"
    broken_exe.write_bytes(b"not a real interpreter")
    original_from_exe = PythonInfo.from_exe

    def from_exe(exe, cache=None, **kwargs):
        if os.path.normcase(os.path.abspath(exe)) == os.path.normcase(str(broken_exe)):
            msg = f"failed to query {exe}"
            raise RuntimeError(msg)
        return original_from_exe(exe, cache, **kwargs)

    mocker.patch("python_discovery.PythonInfo.from_exe", staticmethod(from_exe))
    report = diagnose(
        "3.11-64",
        [str(broken_exe), str(discovery_landscape["try_exe"])],
        env=landscape_env,
    )

    statuses = {candidate.status for candidate in report.candidates}
    assert {ProbeStatus.PROBE_FAILED, ProbeStatus.MISMATCH, ProbeStatus.SELECTED, ProbeStatus.NOT_PROBED} <= statuses
    rendered = format_report(report)
    for label in ("probe-failed", "mismatch", "selected", "not-probed"):
        assert f"[{label}]" in rendered

    broken = next(c for c in report.candidates if c.executable == os.path.abspath(str(broken_exe)))
    assert broken.status is ProbeStatus.PROBE_FAILED
    assert broken.sources == ("try-first",)
    assert broken.info is None
    # discovery still recovered and selected the matching interpreter
    assert report.selected is not None
    assert report.selected.status is ProbeStatus.SELECTED


def test_explicit_path_rerun_changes_reason_and_keeps_priority(
    discovery_landscape, registry_match, landscape_env
) -> None:
    match_exe = discovery_landscape["match_exe"]

    name_report = diagnose("3.11-64", [str(discovery_landscape["try_exe"])], env=landscape_env)
    assert name_report.selected is not None
    assert tuple(name_report.selected.sources) == ("registry", "path")
    assert "selected by discovery" in (name_report.selected.reason or "")

    # rerun with the same interpreter given as an explicit absolute path
    explicit_report = diagnose(str(match_exe), env=landscape_env)
    explicit = explicit_report.selected
    assert explicit is not None
    assert explicit.sources == ("explicit",)
    assert "explicit path" in (explicit.reason or "")
    # the explicit short-circuit never enumerates PATH or registry candidates
    assert len(explicit_report.candidates) == 1
    assert explicit_report.candidates[0].status is ProbeStatus.SELECTED


def test_deduplication_collapses_alias_to_single_record(
    discovery_landscape, registry_match, landscape_env
) -> None:
    report = diagnose("3.11-64", [str(discovery_landscape["try_exe"])], env=landscape_env)

    match_resolved = os.path.normcase(str(Path(discovery_landscape["match_exe"]).resolve()))
    aliases = [c for c in report.candidates if os.path.normcase(c.resolved_executable) == match_resolved]
    # registry and PATH aliases collapse into one record carrying both origins, not two records
    assert len(aliases) == 1
    assert tuple(aliases[0].sources) == ("registry", "path")


def test_cached_lookup_does_not_change_priority(
    discovery_landscape, registry_match, landscape_env, session_app_data
) -> None:
    first = diagnose("3.11-64", [str(discovery_landscape["try_exe"])], cache=session_app_data, env=landscape_env)
    # a second run reuses the populated cache; the selected identity and order must be unchanged
    second = diagnose("3.11-64", [str(discovery_landscape["try_exe"])], cache=session_app_data, env=landscape_env)

    first_order = [c.resolved_executable for c in first.candidates]
    second_order = [c.resolved_executable for c in second.candidates]
    assert first_order == second_order
    assert first.selected is not None and second.selected is not None
    assert first.selected.resolved_executable == second.selected.resolved_executable
    assert tuple(second.selected.sources) == ("registry", "path")
    assert discovery_landscape["popen_calls"] == []
