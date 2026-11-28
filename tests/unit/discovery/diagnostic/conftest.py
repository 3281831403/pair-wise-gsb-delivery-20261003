from __future__ import annotations

import copy
import os
import subprocess
import sys
import _winapi  # ruff:ignore[import-private-name] junction creation has no public API
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from python_discovery import PythonInfo

from virtualenv.info import IS_WIN

if TYPE_CHECKING:
    from collections.abc import MutableMapping

pytestmark = pytest.mark.skipif(not IS_WIN, reason="registry and junction discovery is Windows-only")

_SPEC_VERSION: Final = {"major": 3, "minor": 11, "micro": 9}
_CURRENT_VERSION: Final = {"major": 3, "minor": 12, "micro": 14}


@pytest.fixture
def discovery_landscape(tmp_path: Path, mocker) -> dict[str, Path]:
    """Build a hermetic four-candidate Windows discovery landscape without launching any interpreter.

    Layout, in discovery order:

    * a **try-first** venv launcher whose probe reports a runnable-but-32-bit interpreter (architecture mismatch)
    * the **current** interpreter (a version mismatch against the 3.11 spec)
    * a **matching** interpreter reachable both through a PEP 514 registry entry and a PATH junction (two sources)
    * a **late** PATH venv that is never reached, and whose launch would trip the process guard

    All interrogation is served from in-process data and ``subprocess.Popen`` is guarded, so the diagnostic cannot
    spawn a single interpreter; the only subprocesses are the two ``venv`` setups that build the landscape.
    """
    base_exe = Path(
        PythonInfo.current_system(None).system_executable
        or PythonInfo.current_system(None).executable
    )
    base_dir = base_exe.parent

    match_dir = tmp_path / "match-root"
    _winapi.CreateJunction(str(base_dir), str(match_dir))
    match_exe = match_dir / "python.exe"

    try_dir = tmp_path / "try-first-venv"
    subprocess.check_call([sys.executable, "-m", "venv", str(try_dir)])
    try_exe = try_dir / "Scripts" / "python.exe"

    late_dir = tmp_path / "late-venv"
    subprocess.check_call([sys.executable, "-m", "venv", str(late_dir)])
    late_exe = late_dir / "Scripts" / "python.exe"

    # A probe guard at the process boundary: every interpreter the diagnostic might launch would go through Popen.
    popen_calls: list[list[str]] = []

    def guarded_popen(cmd, *args, **kwargs):
        popen_calls.append(list(cmd) if isinstance(cmd, list) else [cmd])
        msg = f"diagnostic must not launch an interpreter, got {cmd!r}"
        raise AssertionError(msg)

    mocker.patch("subprocess.Popen", guarded_popen)

    def _make(exe: str, architecture: int, version: dict[str, int]) -> PythonInfo:
        info = copy.copy(PythonInfo())  # in-process template, never spawns a subprocess
        absolute = os.path.abspath(exe)
        info.executable = absolute
        info.original_executable = absolute
        info.system_executable = absolute
        info.architecture = architecture
        info.version_info = info.version_info._replace(**version)
        return info

    def _fake_from_exe(exe: str, cache=None, **kwargs) -> PythonInfo:  # noqa: ANN001 cache protocol is structural
        normalized = os.path.normcase(os.path.abspath(exe))
        if normalized == os.path.normcase(str(try_exe)):
            return _make(exe, 32, _SPEC_VERSION)
        if normalized == os.path.normcase(str(match_exe)):
            return _make(exe, 64, _SPEC_VERSION)
        if normalized == os.path.normcase(str(late_exe)):
            msg = "the late PATH candidate must never be probed"
            raise AssertionError(msg)
        return _make(exe, 64, _CURRENT_VERSION)

    mocker.patch("python_discovery.PythonInfo.from_exe", staticmethod(_fake_from_exe))

    return {
        "base_exe": base_exe,
        "match_dir": match_dir,
        "match_exe": match_exe,
        "try_dir": try_dir,
        "try_exe": try_exe,
        "late_dir": late_dir,
        "late_exe": late_exe,
        "popen_calls": popen_calls,
    }


@pytest.fixture
def registry_match(mocker, discovery_landscape: dict[str, Path]):
    """Point PEP 514 registry discovery at the matching junction interpreter."""
    from python_discovery._windows import _propose as win_propose
    from python_discovery._windows._pep514 import _RegistrySpec

    match_exe = discovery_landscape["match_exe"]
    entry = _RegistrySpec("PythonCore", 3, 11, 64, False, str(match_exe), None)
    # side_effect with a callable yields a fresh list per call, so repeated diagnose runs keep seeing the entry
    mocker.patch.object(win_propose, "discover_pythons", side_effect=lambda: [entry])
    return entry


@pytest.fixture
def landscape_env(discovery_landscape: dict[str, Path]) -> MutableMapping[str, str]:
    """An environment whose PATH lists the matching junction before the late venv."""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(
        [str(discovery_landscape["match_dir"]), str(discovery_landscape["late_dir"] / "Scripts")]
    )
    return env
