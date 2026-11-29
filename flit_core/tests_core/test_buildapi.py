from contextlib import contextmanager
from email.parser import BytesParser
import os
import os.path as osp
import tarfile
from testpath import assert_isfile, assert_isdir
from testpath.tempdir import TemporaryDirectory
import zipfile

import pytest

from flit_core import buildapi

samples_dir = osp.join(osp.dirname(__file__), 'samples')

@contextmanager
def cwd(directory):
    prev = os.getcwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(prev)

def test_get_build_requires():
    # This module can be inspected (for docstring & __version__) without
    # importing it, so there are no build dependencies.
    with cwd(osp.join(samples_dir,'pep517')):
        assert buildapi.get_requires_for_build_wheel() == []
        assert buildapi.get_requires_for_build_editable() == []
        assert buildapi.get_requires_for_build_sdist() == []

def test_get_build_requires_pep621_nodynamic():
    # This module isn't inspected because version & description are specified
    # as static metadata in pyproject.toml, so there are no build dependencies
    with cwd(osp.join(samples_dir, 'pep621_nodynamic')):
        assert buildapi.get_requires_for_build_wheel() == []
        assert buildapi.get_requires_for_build_editable() == []
        assert buildapi.get_requires_for_build_sdist() == []

def test_get_build_requires_import():
    # This one has to be imported, so its runtime dependencies are also
    # build dependencies.
    expected = ["numpy >=1.16.0"]
    with cwd(osp.join(samples_dir, 'constructed_version')):
        assert buildapi.get_requires_for_build_wheel() == expected
        assert buildapi.get_requires_for_build_editable() == expected
        assert buildapi.get_requires_for_build_sdist() == expected

def test_get_build_requires_import_excludes_extras(tmp_path, monkeypatch):
    # The version must be found by importing the module, so the main runtime
    # dependencies become build requirements - but optional dependencies
    # (extras) are not needed to import the module.
    (tmp_path / 'module1.py').write_text(
        '"""Test module"""\n'
        '__version__ = ".".join(["1", "0"])\n',
        encoding='utf-8',
    )
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nname = "module1"\ndescription = "Test"\n'
        'dependencies = ["corelib; python_version >= \'3.10\'"]\n'
        'dynamic = ["version"]\n'
        '[project.optional-dependencies]\nfast = ["fastlib"]\n',
        encoding='utf-8',
    )
    monkeypatch.chdir(tmp_path)
    expected = ["corelib; python_version >= '3.10'"]
    assert buildapi.get_requires_for_build_wheel() == expected
    assert buildapi.get_requires_for_build_editable() == expected
    assert buildapi.get_requires_for_build_sdist() == expected

    # The full runtime metadata, including the extra's dependencies, is
    # still recorded in the generated METADATA.
    out = tmp_path / 'out'
    out.mkdir()
    result_dir = out / buildapi.prepare_metadata_for_build_wheel(str(out))
    metadata = (result_dir / 'METADATA').read_bytes()
    parsed = BytesParser().parsebytes(metadata)
    assert parsed.get_all('Requires-Dist') == [
        "corelib; python_version >= '3.10'",
        'fastlib ; extra == "fast"',
    ]
    assert parsed.get_all('Provides-Extra') == ['fast']

    # With the version as an AST-readable literal, no build requirements.
    (tmp_path / 'module1.py').write_text(
        '"""Test module"""\n__version__ = "1.0"\n',
        encoding='utf-8',
    )
    assert buildapi.get_requires_for_build_wheel() == []

def test_build_wheel():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        filename = buildapi.build_wheel(td)
        assert filename.endswith('.whl'), filename
        assert_isfile(osp.join(td, filename))
        assert zipfile.is_zipfile(osp.join(td, filename))
        with zipfile.ZipFile(osp.join(td, filename)) as zip:
            assert "module1.py" in zip.namelist()
            assert "module1.pth" not in zip.namelist()

def test_build_wheel_pep621():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir, 'pep621')):
        filename = buildapi.build_wheel(td)
        assert filename.endswith('.whl'), filename
        assert_isfile(osp.join(td, filename))
        assert zipfile.is_zipfile(osp.join(td, filename))


@pytest.mark.parametrize(('dependency', 'expected'), [
    ('dep[Feature_A] @ http://[::1]/dep-1.0-py3-none-any.whl',
     'dep[feature-a] @ http://[::1]/dep-1.0-py3-none-any.whl'),
    ('dep @ http://[::ffff:192.0.2.1]/dep-1.0-py3-none-any.whl',
     'dep @ http://[::ffff:192.0.2.1]/dep-1.0-py3-none-any.whl'),
    ('dep[Feature_A]; platform_version == "[Custom_Build]"',
     'dep[feature-a]; platform_version == "[Custom_Build]"'),
])
def test_dependency_extras_preserve_url_and_marker(
    tmp_path, monkeypatch, dependency, expected
):
    (tmp_path / 'example.py').write_text('', encoding='utf-8')
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nname = "example"\nversion = "1.0"\n'
        'description = "Example"\n'
        f"dependencies = ['{dependency}']\n",
        encoding='utf-8',
    )
    out = tmp_path / 'out'
    out.mkdir()
    monkeypatch.chdir(tmp_path)
    result_dir = out / buildapi.prepare_metadata_for_build_wheel(str(out))

    metadata = (result_dir / 'METADATA').read_bytes()
    assert BytesParser().parsebytes(metadata).get_all('Requires-Dist') == [expected]

def test_build_editable():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        filename = buildapi.build_editable(td)
        assert filename.endswith('.whl'), filename
        assert_isfile(osp.join(td, filename))
        assert zipfile.is_zipfile(osp.join(td, filename))
        with zipfile.ZipFile(osp.join(td, filename)) as zip:
            assert "module1.py" not in zip.namelist()
            assert "module1.pth" in zip.namelist()

def test_build_sdist():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        filename = buildapi.build_sdist(td)
        assert filename.endswith('.tar.gz'), filename
        assert_isfile(osp.join(td, filename))
        assert tarfile.is_tarfile(osp.join(td, filename))

def test_prepare_metadata_for_build_wheel():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        dirname = buildapi.prepare_metadata_for_build_wheel(td)
        assert dirname.endswith('.dist-info'), dirname
        assert_isdir(osp.join(td, dirname))
        assert_isfile(osp.join(td, dirname, 'METADATA'))

def test_prepare_metadata_for_build_editable():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        dirname = buildapi.prepare_metadata_for_build_editable(td)
        assert dirname.endswith('.dist-info'), dirname
        assert_isdir(osp.join(td, dirname))
        assert_isfile(osp.join(td, dirname, 'METADATA'))
