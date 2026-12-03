import os
import sys
import textwrap
import zipfile

import pytest

from installer import install
from installer.__main__ import _get_scheme_dict as get_scheme_dict
from installer.__main__ import _main as main
from installer.destinations import SchemeDictionaryDestination
from installer.exceptions import WheelInternalCollision
from installer.sources import WheelFile


def test_get_scheme_dict():
    d = get_scheme_dict(distribution_name="foo")
    assert set(d.keys()) >= {"purelib", "platlib", "headers", "scripts", "data"}


def test_get_scheme_dict_prefix():
    d = get_scheme_dict(distribution_name="foo", prefix="/foo")
    for key in ("purelib", "platlib", "headers", "scripts", "data"):
        assert d[key].startswith(f"{os.sep}foo"), (
            f"{key} does not start with /foo: {d[key]}"
        )


def test_main(fancy_wheel, tmp_path):
    destdir = tmp_path / "dest"

    main([str(fancy_wheel), "-d", str(destdir)], "python -m installer")

    installed_py_files = destdir.rglob("*.py")

    assert {f.stem for f in installed_py_files} == {"__init__", "__main__", "data"}

    installed_pyc_files = destdir.rglob("*.pyc")
    assert {f.name.split(".")[0] for f in installed_pyc_files} == {
        "__init__",
        "__main__",
    }


def _write_colliding_wheel(path):
    files = {
        "a.py": b"# root member -> purelib\n",
        "fancy-1.0.0.data/platlib/a.py": b"# platlib member\n",
        "fancy-1.0.0.dist-info/WHEEL": textwrap.dedent(
            """\
            Wheel-Version: 1.0
            Generator: magic (1.0.0)
            Root-Is-Purelib: true
            Tag: py3-none-any
            """
        ).encode(),
        "fancy-1.0.0.dist-info/METADATA": textwrap.dedent(
            """\
            Metadata-Version: 2.1
            Name: fancy
            Version: 1.0.0
            """
        ).encode(),
        "fancy-1.0.0.dist-info/RECORD": (
            "a.py,,\n"
            "fancy-1.0.0.data/platlib/a.py,,\n"
            "fancy-1.0.0.dist-info/WHEEL,,\n"
            "fancy-1.0.0.dist-info/METADATA,,\n"
            "fancy-1.0.0.dist-info/RECORD,,\n"
        ).encode(),
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)


def test_real_wheel_collision_detected_before_writes(tmp_path):
    wheel_path = tmp_path / "fancy-1.0.0-py3-none-any.whl"
    _write_colliding_wheel(wheel_path)

    shared = tmp_path / "shared"
    shared.mkdir()
    scheme_dict = {
        "purelib": str(shared),
        "platlib": str(shared),  # intentionally identical
        "headers": str(tmp_path / "headers"),
        "scripts": str(tmp_path / "scripts"),
        "data": str(tmp_path / "data"),
    }
    destination = SchemeDictionaryDestination(
        scheme_dict, sys.executable, "posix"
    )

    with WheelFile.open(wheel_path) as source:
        with pytest.raises(WheelInternalCollision) as ctx:
            install(source, destination, {})

    collision = ctx.value.collisions[0]
    assert collision[0] == "a.py"
    assert collision[1] == "fancy-1.0.0.data/platlib/a.py"
    assert list(shared.rglob("*")) == []


def test_overwrite_existing_still_controls_preexisting_files(
    fancy_wheel, tmp_path
):
    destdir = tmp_path / "dest"

    main([str(fancy_wheel), "-d", str(destdir), "--no-compile-bytecode"])
    installed = next(destdir.rglob("fancy/__init__.py"))
    installed.write_text("pre-existing")

    # Without the flag, a pre-existing file keeps blocking the install.
    with pytest.raises(FileExistsError):
        main(
            [str(fancy_wheel), "-d", str(destdir), "--no-compile-bytecode"],
            "python -m installer",
        )
    assert installed.read_text() == "pre-existing"

    # With the flag, the pre-existing file is replaced as before.
    main(
        [
            str(fancy_wheel),
            "-d",
            str(destdir),
            "--no-compile-bytecode",
            "--overwrite-existing",
        ],
        "python -m installer",
    )
    assert installed.read_text() != "pre-existing"


def test_main_multiple_wheels(fancy_wheel, another_fancy_wheel, tmp_path):
    destdir = tmp_path / "dest"

    main(
        [str(fancy_wheel), str(another_fancy_wheel), "-d", str(destdir)],
        "python -m installer",
    )

    for wheel_name in ("fancy", "another_fancy"):
        installed_py_files = destdir.rglob(f"**/{wheel_name}/**/*.py")
        assert {f.stem for f in installed_py_files} == {"__init__", "__main__", "data"}

        installed_pyc_files = destdir.rglob(f"**/{wheel_name}/**/*.pyc")
        assert {f.name.split(".")[0] for f in installed_pyc_files} == {
            "__init__",
            "__main__",
        }


def test_main_prefix(fancy_wheel, tmp_path):
    destdir = tmp_path / "dest"

    main([str(fancy_wheel), "-d", str(destdir), "-p", "/foo"], "python -m installer")

    installed_py_files = list(destdir.rglob("*.py"))

    for f in installed_py_files:
        assert str(f.parent).startswith(str(destdir / "foo")), (
            f"path does not respect destdir+prefix: {f}"
        )
    assert {f.stem for f in installed_py_files} == {"__init__", "__main__", "data"}

    installed_pyc_files = destdir.rglob("*.pyc")
    assert {f.name.split(".")[0] for f in installed_pyc_files} == {
        "__init__",
        "__main__",
    }


def test_main_no_pyc(fancy_wheel, tmp_path):
    destdir = tmp_path / "dest"

    main(
        [str(fancy_wheel), "-d", str(destdir), "--no-compile-bytecode"],
        "python -m installer",
    )

    installed_py_files = destdir.rglob("*.py")

    assert {f.stem for f in installed_py_files} == {"__init__", "__main__", "data"}

    installed_pyc_files = destdir.rglob("*.pyc")
    assert set(installed_pyc_files) == set()


@pytest.mark.parametrize(
    "validation_part",
    ["all", "entries", "none"],
)
def test_main_validate_record_all_pass(fancy_wheel, tmp_path, validation_part):
    destdir = tmp_path / "dest"

    main(
        [str(fancy_wheel), "-d", str(destdir), "--validate-record", validation_part],
        "python -m installer",
    )

    installed_py_files = destdir.rglob("*.py")

    assert {f.stem for f in installed_py_files} == {"__init__", "__main__", "data"}

    installed_pyc_files = destdir.rglob("*.pyc")
    assert {f.name.split(".")[0] for f in installed_pyc_files} == {
        "__init__",
        "__main__",
    }
