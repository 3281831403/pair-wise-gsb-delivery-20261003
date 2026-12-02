import os

from collections.abc import Callable
from pathlib import Path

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
    # The original file bytes (CRLF on this platform) are preserved on read
    # instead of being flattened to LF; the value still round-trips and a
    # second write is byte-for-byte idempotent.
    assert readback["a"] == 1
    toml_f.write(readback)
    first = toml_path.read_bytes()
    toml_f.write(toml_f.read())
    assert first == toml_path.read_bytes()


def test_mixed_eol_new_key_inherits_crlf_region(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    toml_path.write_bytes(
        b"[build]\r\na = 1\r\n\r\n[reports]\nb = 2\n"
    )

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["build"]["jobs"] = 3
    toml_f.write(content)

    assert toml_path.read_bytes() == (
        b"[build]\r\na = 1\r\njobs = 3\r\n\r\n[reports]\nb = 2\n"
    )


def test_mixed_eol_lf_region_is_untouched(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    original = b"[build]\r\na = 1\r\n\r\n[reports]\nb = 2\n"
    toml_path.write_bytes(original)

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["reports"]["c"] = 3
    toml_f.write(content)

    assert toml_path.read_bytes() == (
        b"[build]\r\na = 1\r\n\r\n[reports]\nb = 2\nc = 3\n"
    )


def test_mixed_eol_borrowed_multiline_block_is_byte_preserved(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    block = (
        'note = """\r\n'
        "path = C:\\\\temp\r\n"
        "# not a comment\r\n"
        '"""\r\n'
    )
    original = ("[build]\r\na = 1\r\n" + block).encode()
    toml_path.write_bytes(original)

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["build"]["jobs"] = 3
    toml_f.write(content)

    raw = toml_path.read_bytes()
    assert block.encode() in raw
    assert raw == (
        ("[build]\r\na = 1\r\n" + block + "jobs = 3\r\n").encode()
    )


def test_new_multiline_value_keeps_data_newlines(tmp_path: Path) -> None:
    from tomlkit import string

    toml_path = tmp_path / "pyproject.toml"
    toml_path.write_bytes(b"[build]\r\na = 1\r\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["build"]["note"] = string(
        "back\\slash\n# hash\nend", multiline=True, literal=True
    )
    toml_f.write(content)

    raw = toml_path.read_bytes()
    # Internal value newlines stay LF (they are data); the structural trail
    # follows the CRLF region. Backslashes and hashes inside do not delimit.
    assert raw == (
        b"[build]\r\na = 1\r\n"
        b"note = '''back\\slash\n# hash\nend'''\r\n"
    )
    assert TOMLFile(toml_path).read()["build"]["note"] == (
        "back\\slash\n# hash\nend"
    )


def test_mixed_eol_without_final_newline(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    toml_path.write_bytes(b"[build]\r\na = 1\r\n[reports]\nb = 2")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["build"]["jobs"] = 3
    toml_f.write(content)

    raw = toml_path.read_bytes()
    assert raw == b"[build]\r\na = 1\r\njobs = 3\r\n[reports]\nb = 2"
    assert not raw.endswith(b"\n")


def test_two_new_keys_in_empty_section_share_region_eol(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    toml_path.write_bytes(b"[build]\r\n[reports]\nb = 1\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["build"]["x"] = 1
    content["build"]["y"] = 2
    toml_f.write(content)

    assert toml_path.read_bytes() == (
        b"[build]\r\nx = 1\r\ny = 2\r\n[reports]\nb = 1\n"
    )


def test_new_aot_element_inherits_region_eol(tmp_path: Path) -> None:
    toml_path = tmp_path / "pyproject.toml"
    toml_path.write_bytes(b"[[a]]\r\nx = 1\r\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    content["a"].append({"y": 2})
    toml_f.write(content)

    assert toml_path.read_bytes() == (
        b"[[a]]\r\nx = 1\r\n[[a]]\r\ny = 2\r\n"
    )


def test_new_nested_table_children_inherit_region_eol(tmp_path: Path) -> None:
    from tomlkit import table

    toml_path = tmp_path / "pyproject.toml"
    toml_path.write_bytes(b"a = 1\r\n")

    toml_f = TOMLFile(toml_path)
    content = toml_f.read()
    section = table()
    section["k"] = 1
    content["sec"] = section
    toml_f.write(content)

    assert toml_path.read_bytes() == (
        b"a = 1\r\n\r\n[sec]\r\nk = 1\r\n"
    )
