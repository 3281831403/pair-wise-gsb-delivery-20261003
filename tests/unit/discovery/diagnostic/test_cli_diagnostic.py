from __future__ import annotations

import sys
from pathlib import Path

import pytest

from virtualenv.info import IS_WIN
from virtualenv.run import session_via_cli

pytestmark = pytest.mark.skipif(not IS_WIN, reason="the exercised discovery surface is Windows-specific")


def test_cli_diagnostic_exits_without_creating_environment(tmp_path: Path, capsys) -> None:
    destination = tmp_path / "env"
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    with pytest.raises(SystemExit) as caught:
        session_via_cli(["--discovery-diagnostic", "-p", version, str(destination)])

    assert caught.value.code == 0
    assert not destination.exists()
    rendered = capsys.readouterr().out
    assert "interpreter discovery diagnostic" in rendered
    assert "[selected]" in rendered


def test_cli_diagnostic_reports_failed_lookup_without_creating(tmp_path: Path, capsys) -> None:
    destination = tmp_path / "env"
    with pytest.raises(SystemExit) as caught:
        session_via_cli(["--discovery-diagnostic", "-p", "magic-interpreter-absent", str(destination)])

    assert caught.value.code == 0
    assert not destination.exists()
    rendered = capsys.readouterr().out
    assert "no interpreter matched" in rendered
