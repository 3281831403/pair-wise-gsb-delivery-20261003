import os

from collections.abc import Callable
from pathlib import Path

import pytest

from tomlkit.api import parse
from tomlkit.exceptions import TOMLMergeConflict
from tomlkit.toml_document import TOMLDocument
from tomlkit.toml_file import TOMLFile


def test_toml_file(example: Callable[[str], str]) -> None:
    original_content = example("example")

    toml_file = os.path.join(os.path.dirname(__file__), "examples", "example.toml")
    toml = TOMLFile(toml_file)

    content = toml.read()
    assert isinstance(content, TOMLDocument)
    assert content["owner"]["organization"] == "GitHub"

    toml.write(content)

    try:
        with open(toml_file, encoding="utf-8") as f:
            assert original_content == f.read()
    finally:
        with open(toml_file, "w", encoding="utf-8", newline="") as f:
            assert f.write(original_content)


def test_keep_old_eol(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    with open(toml_path, "wb+") as fh:
        fh.write(b"a = 1\r\nb = 2\r\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["b"] = 3
    toml_f.write(content)

    with open(toml_path, "rb") as fh:
        assert fh.read() == b"a = 1\r\nb = 3\r\n"


def test_keep_old_eol_2(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    with open(toml_path, "wb+") as fh:
        fh.write(b"a = 1\nb = 2\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["b"] = 3
    toml_f.write(content)

    with open(toml_path, "rb") as fh:
        assert fh.read() == b"a = 1\nb = 3\n"


def test_mixed_eol(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    with open(toml_path, "wb+") as fh:
        fh.write(b"a = 1\r\nrb = 2\n")

    toml_f = TOMLFile(toml_path)
    toml_f.write(toml_f.read())

    with open(toml_path, "rb") as fh:
        assert fh.read() == b"a = 1\r\nrb = 2\n"


def test_consistent_eol(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    with open(toml_path, "wb+") as fh:
        fh.write(b"a = 1\r\nb = 2\r\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["c"] = 3
    toml_f.write(content)

    with open(toml_path, "rb") as fh:
        assert fh.read() == b"a = 1\r\nb = 2\r\nc = 3\r\n"


def test_consistent_eol_2(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    with open(toml_path, "wb+") as fh:
        fh.write(b"a = 1\nb = 2\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["c"] = 3
    content["c"].trivia.trail = "\r\n"
    toml_f.write(content)

    with open(toml_path, "rb") as fh:
        assert fh.read() == b"a = 1\nb = 2\nc = 3\n"


def test_default_eol_is_os_linesep(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    toml_f = TOMLFile(toml_path)
    content = TOMLDocument()
    content.append("a", 1)
    content["a"].trivia.trail = "\n"
    content.append("b", 2)
    content["b"].trivia.trail = "\r\n"
    toml_f.write(content)
    linesep = os.linesep.encode()
    with open(toml_path, "rb") as fh:
        assert fh.read() == b"a = 1" + linesep + b"b = 2" + linesep


def test_readwrite_eol_windows(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    doc = TOMLDocument()
    doc.add("a", 1)
    toml_f = TOMLFile(toml_path)
    toml_f.write(doc)
    readback = toml_f.read()
    assert doc.as_string() == readback.as_string()


def test_write_merged_preserves_concurrent_adjacent_changes(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = (
        "[tool.poetry]\n"
        "jobs = 2\n"
        "# old name\n"
        "name = 'old'  # old inline\n"
    )
    toml_path.write_text(original, encoding="utf-8")

    toml_f = TOMLFile(toml_path)
    planned = toml_f.read()
    planned["tool"]["poetry"]["jobs"] = 3

    current = (
        "[tool.poetry]\n"
        "jobs = 2\n"
        "# updated name\n"
        "name = 'new'  # updated inline\n"
    )
    toml_path.write_text(current, encoding="utf-8")

    toml_f.write_merged(planned)

    assert toml_path.read_text(encoding="utf-8") == (
        "[tool.poetry]\n"
        "jobs = 3\n"
        "# updated name\n"
        "name = 'new'  # updated inline\n"
    )


def test_write_merged_reports_conflicting_value(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = (
        "[tool.poetry]\n"
        "jobs = 2\n"
        "name = 'old'  # old name\n"
    )
    toml_path.write_text(original, encoding="utf-8")

    toml_f = TOMLFile(toml_path)
    planned = toml_f.read()
    planned["tool"]["poetry"]["jobs"] = 3

    current = (
        "[tool.poetry]\n"
        "jobs = 4\n"
        "name = 'new'  # updated name\n"
    )
    toml_path.write_text(current, encoding="utf-8")

    with pytest.raises(TOMLMergeConflict) as exc_info:
        toml_f.write_merged(planned)

    conflict = exc_info.value
    assert conflict.path == ("tool", "poetry", "jobs")
    assert conflict.original == 2
    assert conflict.current == 4
    assert conflict.planned == 3
    assert "original value 2" in str(conflict)
    assert "current value 4" in str(conflict)
    assert "planned value 3" in str(conflict)
    assert toml_path.read_text(encoding="utf-8") == current


def test_write_merged_accepts_same_value_from_both_sides(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = "jobs = 2\nname = 'old'  # old name\n"
    toml_path.write_text(original, encoding="utf-8")

    toml_f = TOMLFile(toml_path)
    planned = toml_f.read()
    planned["jobs"] = 3

    current = "jobs = 3\nname = 'new'  # updated name\n"
    toml_path.write_text(current, encoding="utf-8")
    mtime = toml_path.stat().st_mtime_ns

    toml_f.write_merged(planned)

    assert toml_path.read_text(encoding="utf-8") == current
    assert toml_path.stat().st_mtime_ns == mtime


def test_write_merged_keeps_original_snapshot_for_repeated_save(
    tmp_path: Path,
) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = "jobs = 2\nname = 'old'\n"
    toml_path.write_text(original, encoding="utf-8")

    toml_f = TOMLFile(toml_path)
    planned = toml_f.read()
    planned["jobs"] = 3

    current = "jobs = 2\nname = 'new'  # updated name\n"
    toml_path.write_text(current, encoding="utf-8")

    toml_f.write_merged(planned)
    toml_f.write_merged(planned)

    assert toml_path.read_text(encoding="utf-8") == (
        "jobs = 3\nname = 'new'  # updated name\n"
    )


def test_write_merged_merges_value_and_comment_changes(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = "jobs = 2  # old jobs\nname = 'old'\n"
    toml_path.write_text(original, encoding="utf-8")

    toml_f = TOMLFile(toml_path)
    planned = toml_f.read()
    planned["jobs"] = 3

    current = "jobs = 2  # new jobs\nname = 'old'\n"
    toml_path.write_text(current, encoding="utf-8")

    toml_f.write_merged(planned)

    assert toml_path.read_text(encoding="utf-8") == (
        "jobs = 3  # new jobs\nname = 'old'\n"
    )


def test_write_merged_merges_comment_and_value_changes(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = "jobs = 2  # old jobs\nname = 'old'\n"
    toml_path.write_text(original, encoding="utf-8")

    planned = parse("jobs = 2  # planned jobs\nname = 'old'\n")
    current = "jobs = 4  # old jobs\nname = 'new'\n"
    toml_path.write_text(current, encoding="utf-8")

    TOMLFile(toml_path).write_merged(planned, original)

    assert toml_path.read_text(encoding="utf-8") == (
        "jobs = 4  # planned jobs\nname = 'new'\n"
    )


def test_write_merged_merges_standalone_comment_and_value_changes(
    tmp_path: Path,
) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = "# old jobs\njobs = 2\nname = 'old'\n"
    toml_path.write_text(original, encoding="utf-8")

    planned = parse("# planned jobs\njobs = 2\nname = 'old'\n")
    current = "# old jobs\njobs = 4\nname = 'new'\n"
    toml_path.write_text(current, encoding="utf-8")

    TOMLFile(toml_path).write_merged(planned, original)

    assert toml_path.read_text(encoding="utf-8") == (
        "# planned jobs\njobs = 4\nname = 'new'\n"
    )


def test_write_merged_preserves_current_key_reference_form(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = '"jobs" = 2\nname = \'old\'\n'
    toml_path.write_text(original, encoding="utf-8")

    planned = parse("'jobs' = 2\nname = 'old'\n")
    current = '"jobs" = 4\nname = \'new\'\n'
    toml_path.write_text(current, encoding="utf-8")

    TOMLFile(toml_path).write_merged(planned, original)

    assert toml_path.read_text(encoding="utf-8") == "'jobs' = 4\nname = 'new'\n"


def test_write_merged_retries_if_file_changes_before_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = "name = 'old'  # old name\njobs = 2\n"
    toml_path.write_text(original, encoding="utf-8")

    toml_f = TOMLFile(toml_path)
    planned = toml_f.read()
    planned["jobs"] = 3
    toml_path.write_text("name = 'first'  # first update\njobs = 2\n", encoding="utf-8")

    real_read_raw = toml_f._read_raw
    calls = 0

    def racing_read() -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            toml_path.write_text(
                "name = 'latest'  # latest update\njobs = 2\n", encoding="utf-8"
            )
        return real_read_raw()

    monkeypatch.setattr(toml_f, "_read_raw", racing_read)
    toml_f.write_merged(planned)

    assert toml_path.read_text(encoding="utf-8") == (
        "name = 'latest'  # latest update\njobs = 3\n"
    )
