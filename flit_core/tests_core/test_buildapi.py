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

def test_prepare_metadata_license_files(tmp_path, monkeypatch):
    # License files found via a glob, including same-named files in different
    # directories, are copied into the prepared dist-info alongside METADATA,
    # with their project-relative paths preserved.
    (tmp_path / 'module1.py').write_text(
        '"""Test module."""\n__version__ = "0.1"\n', encoding='utf-8'
    )
    core_license = b"CORE LICENSE TEXT\n"
    extra_license = b"EXTRA LICENSE TEXT\n"
    (tmp_path / 'legal' / 'core').mkdir(parents=True)
    (tmp_path / 'legal' / 'extra').mkdir(parents=True)
    (tmp_path / 'legal' / 'core' / 'LICENSE').write_bytes(core_license)
    (tmp_path / 'legal' / 'extra' / 'LICENSE').write_bytes(extra_license)
    (tmp_path / 'pyproject.toml').write_text(
        "[build-system]\n"
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        "[project]\n"
        "name = 'module1'\n"
        "license-files = ['legal/*/LICENSE']\n"
        "dynamic = ['version', 'description']\n",
        encoding='utf-8',
    )
    out = tmp_path / 'out'
    out.mkdir()
    monkeypatch.chdir(tmp_path)
    dirname = buildapi.prepare_metadata_for_build_wheel(str(out))
    dist_info = out / dirname

    metadata = BytesParser().parsebytes((dist_info / 'METADATA').read_bytes())
    # Each license file is named exactly once in a License-File header
    assert metadata.get_all('License-File') == [
        'legal/core/LICENSE', 'legal/extra/LICENSE',
    ]

    # The files themselves are in the dist-info, at their relative paths,
    # with their original contents
    core_path = dist_info / 'licenses' / 'legal' / 'core' / 'LICENSE'
    extra_path = dist_info / 'licenses' / 'legal' / 'extra' / 'LICENSE'
    assert core_path.read_bytes() == core_license
    assert extra_path.read_bytes() == extra_license

def test_prepare_metadata_for_build_editable():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        dirname = buildapi.prepare_metadata_for_build_editable(td)
        assert dirname.endswith('.dist-info'), dirname
        assert_isdir(osp.join(td, dirname))
        assert_isfile(osp.join(td, dirname, 'METADATA'))
