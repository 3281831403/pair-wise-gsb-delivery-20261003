from email.parser import Parser
import sys
import zipfile
from pathlib import Path

import pytest

from flit_core import buildapi

# All three PEP 517 entry points must make the same decision about build
# requirements.
GET_REQUIRES_HOOKS = [
    buildapi.get_requires_for_build_wheel,
    buildapi.get_requires_for_build_editable,
    buildapi.get_requires_for_build_sdist,
]

# The base dependency carries an environment marker; the optional 'fast' extra
# has one plain requirement and one with its own marker. Build requirements
# must include the former verbatim and none of the latter.
BASE_REQUIRES = ["corelib >= 1.0; python_version >= '3.8'"]
EXPECTED_REQUIRES_DIST = BASE_REQUIRES + [
    'fastlib ; extra == "fast"',
    'fastextra >= 2.0 ; extra == "fast" and ( python_version < \'3.13\')',
]

PYPROJECT_TEMPLATE = """\
[build-system]
requires = ["flit_core >=3.2,<4"]
build-backend = "flit_core.buildapi"

[project]
name = "dynmod"
authors = [{{name = "A. Author", email = "author@example.com"}}]
{static_fields}dependencies = [
    "corelib >= 1.0; python_version >= '3.8'",
]
dynamic = [{dynamic}]

[project.optional-dependencies]
fast = [
    "fastlib",
    "fastextra >= 2.0; python_version < '3.13'",
]
"""

# Version can only be found by executing the module, which imports corelib.
# The sentinel file records that the module top level really ran.
MODULE_VERSION_FROM_CORELIB = '''\
"""Module with a version computed by corelib"""
from pathlib import Path

import corelib

__version__ = corelib.make_version()

(Path(__file__).parent / "module-executed").touch()
'''

# Version & docstring are both readable from the AST, but importing the module
# would fail: unimportable_lib is not installed anywhere.
MODULE_AST_READABLE = '''\
"""Module with statically readable metadata"""
import unimportable_lib

__version__ = "0.1"
'''

CORELIB = '''\
def make_version():
    return "1.2.3"
'''


def make_project(tmp_path, module_source, dynamic, static_fields=""):
    """Create a temporary project and chdir into it (buildapi uses the CWD)."""
    (tmp_path / "pyproject.toml").write_text(
        PYPROJECT_TEMPLATE.format(dynamic=dynamic, static_fields=static_fields),
        encoding="utf-8",
    )
    (tmp_path / "dynmod.py").write_text(module_source, encoding="utf-8")
    return tmp_path


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Project whose version is computed by corelib at import time.

    corelib is deliberately not importable yet: the get_requires hooks run
    before the isolated build environment installs anything.
    """
    proj = make_project(
        tmp_path, MODULE_VERSION_FROM_CORELIB, dynamic='"version", "description"'
    )
    monkeypatch.chdir(proj)
    monkeypatch.delitem(sys.modules, "corelib", raising=False)
    return proj


@pytest.fixture
def corelib_installed(tmp_path, monkeypatch):
    """Simulate the build dependency being installed in the environment."""
    deps_dir = tmp_path / "build-deps"
    deps_dir.mkdir()
    (deps_dir / "corelib.py").write_text(CORELIB, encoding="utf-8")
    monkeypatch.syspath_prepend(str(deps_dir))


def read_metadata(path):
    return Parser().parsestr(Path(path).read_text(encoding="utf-8"))


def check_full_metadata(msg):
    """Published metadata must keep all base & optional requirements."""
    assert msg.get_all("Requires-Dist") == EXPECTED_REQUIRES_DIST
    assert msg.get_all("Provides-Extra") == ["fast"]
    assert msg["Version"] == "1.2.3"
    assert msg["Summary"] == "Module with a version computed by corelib"


def unpack_wheel_metadata(whl_path):
    with zipfile.ZipFile(str(whl_path)) as zf:
        [metadata_name] = [
            n for n in zf.namelist()
            if n.endswith(".dist-info/METADATA")
        ]
        return Parser().parsestr(zf.read(metadata_name).decode("utf-8"))


def test_get_requires_returns_base_deps_without_importing(project):
    for hook in GET_REQUIRES_HOOKS:
        assert hook() == BASE_REQUIRES

    # The hooks decided by parsing config & AST only: the project module was
    # never executed, and corelib was never imported.
    assert not (project / "module-executed").exists()
    assert "corelib" not in sys.modules


def test_get_requires_same_for_all_hooks(project):
    results = [hook() for hook in GET_REQUIRES_HOOKS]
    assert results[0] == results[1] == results[2]


def test_prepare_metadata_with_build_deps(project, corelib_installed, tmp_path):
    metadata_dir = tmp_path / "metadata"
    metadata_dir.mkdir()
    dist_info = buildapi.prepare_metadata_for_build_wheel(str(metadata_dir))
    assert dist_info == "dynmod-1.2.3.dist-info"
    check_full_metadata(read_metadata(metadata_dir / dist_info / "METADATA"))


def test_build_wheel_with_build_deps(project, corelib_installed, tmp_path):
    wheel_dir = tmp_path / "wheel"
    wheel_dir.mkdir()
    whl_name = buildapi.build_wheel(str(wheel_dir))
    assert whl_name == "dynmod-1.2.3-py2.py3-none-any.whl"
    check_full_metadata(unpack_wheel_metadata(wheel_dir / whl_name))


def test_build_editable_with_build_deps(project, corelib_installed, tmp_path):
    wheel_dir = tmp_path / "editable"
    wheel_dir.mkdir()
    whl_name = buildapi.build_editable(str(wheel_dir))
    assert whl_name == "dynmod-1.2.3-py2.py3-none-any.whl"
    check_full_metadata(unpack_wheel_metadata(wheel_dir / whl_name))
    with zipfile.ZipFile(str(wheel_dir / whl_name)) as zf:
        assert "dynmod.pth" in zf.namelist()
        assert zf.read("dynmod.pth").decode().strip() == str(project.resolve())


# --- Control cases: nothing must be imported, so no build requirements ---

def test_get_requires_dynamic_description_only(tmp_path, monkeypatch):
    # Only the description is dynamic, and the docstring is AST-readable, so
    # the unimportable top-level import must not trigger any requirement.
    proj = make_project(
        tmp_path, MODULE_AST_READABLE,
        dynamic='"description"',
        static_fields='version = "0.1"\n',
    )
    monkeypatch.chdir(proj)
    for hook in GET_REQUIRES_HOOKS:
        assert hook() == []


def test_get_requires_dynamic_version_only(tmp_path, monkeypatch):
    # Only the version is dynamic, and __version__ is an AST-readable constant.
    proj = make_project(
        tmp_path, MODULE_AST_READABLE,
        dynamic='"version"',
        static_fields='description = "Statically described module"\n',
    )
    monkeypatch.chdir(proj)
    for hook in GET_REQUIRES_HOOKS:
        assert hook() == []


def test_get_requires_both_dynamic_ast_readable(tmp_path, monkeypatch):
    # Both fields dynamic but both readable from the AST: still no imports.
    proj = make_project(
        tmp_path, MODULE_AST_READABLE,
        dynamic='"version", "description"',
    )
    monkeypatch.chdir(proj)
    for hook in GET_REQUIRES_HOOKS:
        assert hook() == []
