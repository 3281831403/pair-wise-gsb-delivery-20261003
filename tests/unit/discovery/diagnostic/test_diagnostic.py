from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from python_discovery import PythonInfo

from virtualenv.discovery.builtin import get_interpreter
from virtualenv.discovery.diagnostic import ProbeStatus, diagnose, format_report

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def test_explicit_path_matches_real_selection(tmp_path: Path, session_app_data) -> None:
    # An explicit absolute path is probed directly and selected, exactly as the creation-side lookup would do.
    exe = Path(sys.executable)
    report = diagnose(str(exe), cache=session_app_data)

    assert len(report.candidates) == 1
    candidate = report.candidates[0]
    assert candidate.status is ProbeStatus.SELECTED
    assert candidate.sources == ("explicit",)
    assert report.selected == candidate
    assert report.selected is not None

    chosen = get_interpreter(str(exe), [], session_app_data)
    assert chosen is not None
    assert Path(chosen.executable) == exe
    assert Path(report.selected.executable) == exe


def test_explicit_missing_path_is_reported_not_raised(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-python.exe"
    report = diagnose(str(missing))

    assert report.selected is None
    candidate = report.candidates[0]
    assert candidate.status is ProbeStatus.PROBE_FAILED
    assert candidate.sources == ("explicit",)
    assert "could not interrogate" in (candidate.reason or "")
    # the report stays renderable even on failure
    assert str(missing) in format_report(report)


def test_explicit_path_arch_mismatch(tmp_path: Path, mocker: MockerFixture) -> None:
    exe = Path(sys.executable)
    fake = mocker.Mock()
    fake.executable = str(exe)
    fake.architecture = 32
    fake.version_str = "3.99.1"
    fake.version_info = PythonInfo().version_info
    fake.satisfies.return_value = False
    mocker.patch("python_discovery.PythonInfo.from_exe", return_value=fake)

    report = diagnose(f"{exe}")
    candidate = report.candidates[0]
    assert candidate.status is ProbeStatus.MISMATCH
    assert report.selected is None


def test_no_match_marks_everything_not_probed_or_mismatched(session_app_data, tmp_path: Path) -> None:
    # A name that cannot match anything leaves only never-probed / mismatched records, never a selection.
    report = diagnose("magic-interpreter-that-does-not-exist", cache=session_app_data)

    assert report.selected is None
    assert report.candidates_with_status(ProbeStatus.SELECTED) == ()
    assert all(candidate.status is not ProbeStatus.SELECTED for candidate in report.candidates)
    rendered = format_report(report)
    assert "no interpreter matched" in rendered


def test_report_statuses_are_distinct_strings() -> None:
    values = {status.value for status in ProbeStatus}
    assert values == {"probe-failed", "mismatch", "selected", "not-probed"}


def test_path_probe_failure_is_classified_and_discovery_continues(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    broken = tmp_path / "python.exe"
    broken.write_bytes(b"not an interpreter")
    original_from_exe = PythonInfo.from_exe

    def from_exe(exe, cache=None, **kwargs):
        if os.path.normcase(os.path.abspath(exe)) == os.path.normcase(str(broken)):
            msg = f"failed to query {exe}"
            raise RuntimeError(msg)
        return original_from_exe(exe, cache, **kwargs)

    mocker.patch("python_discovery.PythonInfo.from_exe", side_effect=from_exe)
    env = {"PATH": str(tmp_path)}

    report = diagnose("3.99", env=env)

    failed = next(c for c in report.candidates if c.executable == str(broken.resolve()))
    assert failed.status is ProbeStatus.PROBE_FAILED
    assert failed.sources == ("path",)
    assert failed.info is None
    assert report.selected is None
