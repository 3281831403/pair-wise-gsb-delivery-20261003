from contextlib import contextmanager
from base64 import urlsafe_b64encode
import csv
from email.parser import BytesParser
import hashlib
import io
import os
import os.path as osp
import tarfile
from testpath import assert_isfile, assert_isdir
from testpath.tempdir import TemporaryDirectory
import zipfile

import pytest

from flit_core import buildapi

samples_dir = osp.join(osp.dirname(__file__), 'samples')


def _write_project(directory, version):
    """Create a minimal flit-backed project reporting the given version."""
    (directory / 'example.py').write_text(
        '"""An example module."""\n', encoding='utf-8'
    )
    (directory / 'pyproject.toml').write_text(
        "[build-system]\n"
        "requires = ['flit_core']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        "[project]\n"
        f'name = "example"\nversion = "{version}"\n'
        'description = "Example"\n',
        encoding='utf-8',
    )


def _record_matches_wheel(wheel_path, dist_info):
    """Check that RECORD lists exactly the wheel contents with valid hashes."""
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
        with zf.open(f'{dist_info}/RECORD') as f:
            rows = list(csv.reader(io.TextIOWrapper(f, encoding='utf-8')))

    record_paths = {row[0] for row in rows if row}
    # Every file in the wheel must be recorded, and nothing extra recorded.
    assert record_paths == names

    with zipfile.ZipFile(wheel_path) as zf:
        for path, hash_field, size in rows:
            if path == f'{dist_info}/RECORD':
                # RECORD itself is recorded with an empty hash and size
                assert hash_field == '' and size == ''
                continue
            data = zf.read(path)
            digest = urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=')
            assert hash_field == f'sha256={digest.decode("ascii")}'
            assert int(size) == len(data)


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

def test_prepare_metadata_for_build_editable():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        dirname = buildapi.prepare_metadata_for_build_editable(td)
        assert dirname.endswith('.dist-info'), dirname
        assert_isdir(osp.join(td, dirname))
        assert_isfile(osp.join(td, dirname, 'METADATA'))


def test_build_wheel_uses_frozen_metadata_directory(tmp_path, monkeypatch):
    # 1. Start with a project at version 1.0 and prepare its dist-info.
    project = tmp_path / 'project'
    project.mkdir()
    _write_project(project, '1.0')
    monkeypatch.chdir(project)

    prep_dir = tmp_path / 'prep'
    prep_dir.mkdir()
    dist_info_name = buildapi.prepare_metadata_for_build_wheel(str(prep_dir))
    assert dist_info_name == 'example-1.0.dist-info'
    dist_info = prep_dir / dist_info_name

    # The frontend keeps an extra file alongside the generated metadata.
    (dist_info / 'marker.txt').write_bytes(b'frozen\n')

    # 2. The source tree then moves on to version 2.0.
    _write_project(project, '2.0')

    # 3. Build the wheel while handing back the 1.0 dist-info directory.
    wheel_dir = tmp_path / 'wheel'
    wheel_dir.mkdir()
    wheel_name = buildapi.build_wheel(
        str(wheel_dir), metadata_directory=str(prep_dir)
    )

    # The finished wheel keeps the prepared 1.0 name and headers.
    assert wheel_name == 'example-1.0-py2.py3-none-any.whl'
    wheel_path = wheel_dir / wheel_name
    with zipfile.ZipFile(wheel_path) as zf:
        names = zf.namelist()
        assert 'example-1.0.dist-info/METADATA' in names
        assert 'example-1.0.dist-info/WHEEL' in names
        # The frontend's extra file is carried into the wheel.
        assert 'example-1.0.dist-info/marker.txt' in names
        assert zf.read('example-1.0.dist-info/marker.txt') == b'frozen\n'
        # The module itself is still built from the current source tree.
        assert 'example.py' in names
        metadata = BytesParser().parsebytes(
            zf.read('example-1.0.dist-info/METADATA')
        )
        assert metadata.get('Version') == '1.0'
        assert metadata.get('Name') == 'example'

    # RECORD is regenerated and verifies every file in the wheel.
    _record_matches_wheel(wheel_path, 'example-1.0.dist-info')


def test_build_wheel_without_metadata_directory_uses_current_source(
        tmp_path, monkeypatch):
    project = tmp_path / 'project'
    project.mkdir()
    _write_project(project, '2.0')
    monkeypatch.chdir(project)

    wheel_dir = tmp_path / 'wheel'
    wheel_dir.mkdir()
    wheel_name = buildapi.build_wheel(str(wheel_dir))

    # With no frozen metadata directory, the wheel reflects the current source.
    assert wheel_name == 'example-2.0-py2.py3-none-any.whl'
    wheel_path = wheel_dir / wheel_name
    with zipfile.ZipFile(wheel_path) as zf:
        metadata = BytesParser().parsebytes(
            zf.read('example-2.0.dist-info/METADATA')
        )
        assert metadata.get('Version') == '2.0'
        assert 'example-2.0.dist-info/marker.txt' not in zf.namelist()
    _record_matches_wheel(wheel_path, 'example-2.0.dist-info')


def test_build_wheel_accepts_dist_info_directory_directly(tmp_path, monkeypatch):
    # The frontend may hand back the .dist-info folder itself rather than its
    # parent directory.
    project = tmp_path / 'project'
    project.mkdir()
    _write_project(project, '1.0')
    monkeypatch.chdir(project)

    prep_dir = tmp_path / 'prep'
    prep_dir.mkdir()
    dist_info_name = buildapi.prepare_metadata_for_build_wheel(str(prep_dir))
    dist_info = prep_dir / dist_info_name
    (dist_info / 'marker.txt').write_bytes(b'x')

    _write_project(project, '2.0')

    wheel_dir = tmp_path / 'wheel'
    wheel_dir.mkdir()
    wheel_name = buildapi.build_wheel(
        str(wheel_dir), metadata_directory=str(dist_info)
    )
    assert wheel_name == 'example-1.0-py2.py3-none-any.whl'
    with zipfile.ZipFile(wheel_dir / wheel_name) as zf:
        assert 'example-1.0.dist-info/marker.txt' in zf.namelist()
    _record_matches_wheel(wheel_dir / wheel_name, 'example-1.0.dist-info')


def test_build_editable_uses_frozen_metadata_directory(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    project.mkdir()
    _write_project(project, '1.0')
    monkeypatch.chdir(project)

    prep_dir = tmp_path / 'prep'
    prep_dir.mkdir()
    dist_info_name = buildapi.prepare_metadata_for_build_editable(str(prep_dir))
    dist_info = prep_dir / dist_info_name
    (dist_info / 'marker.txt').write_bytes(b'editable\n')

    _write_project(project, '2.0')

    wheel_dir = tmp_path / 'wheel'
    wheel_dir.mkdir()
    wheel_name = buildapi.build_editable(
        str(wheel_dir), metadata_directory=str(prep_dir)
    )
    assert wheel_name == 'example-1.0-py2.py3-none-any.whl'
    wheel_path = wheel_dir / wheel_name
    with zipfile.ZipFile(wheel_path) as zf:
        # Editable wheels ship a .pth rather than the module source.
        assert 'example.pth' in zf.namelist()
        assert 'example.py' not in zf.namelist()
        assert 'example-1.0.dist-info/marker.txt' in zf.namelist()
    _record_matches_wheel(wheel_path, 'example-1.0.dist-info')



