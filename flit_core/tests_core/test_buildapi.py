from contextlib import contextmanager
from configparser import ConfigParser
from email.parser import BytesParser
import os
import os.path as osp
from pathlib import Path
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

def test_prepare_metadata_for_build_editable():
    with TemporaryDirectory() as td, cwd(osp.join(samples_dir,'pep517')):
        dirname = buildapi.prepare_metadata_for_build_editable(td)
        assert dirname.endswith('.dist-info'), dirname
        assert_isdir(osp.join(td, dirname))
        assert_isfile(osp.join(td, dirname, 'METADATA'))


def _write_license_project(proj: Path, name='licmod', license_files=None):
    """Write a small project with two same-named license files."""
    proj.mkdir(parents=True, exist_ok=True)
    (proj / f'{name}.py').write_text(
        f'"""{name}."""\n__version__ = "0.1"\n', encoding='utf-8'
    )
    (proj / 'legal' / 'core').mkdir(parents=True)
    (proj / 'legal' / 'extra').mkdir(parents=True)
    (proj / 'legal' / 'core' / 'LICENSE').write_text('CORE LICENSE', encoding='utf-8')
    (proj / 'legal' / 'extra' / 'LICENSE').write_text('EXTRA LICENSE', encoding='utf-8')

    if license_files is None:
        license_files = ['legal/*/LICENSE', 'legal/core/LICENSE']
    lf_toml = ', '.join(f'"{p}"' for p in license_files)
    (proj / 'pyproject.toml').write_text(
        '[build-system]\n'
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        '[project]\n'
        f'name = "{name}"\n'
        'version = "0.1"\n'
        'description = "x"\n'
        f'license-files = [{lf_toml}]\n\n'
        '[project.scripts]\n'
        f'{name} = "{name}:main"\n',
        encoding='utf-8',
    )


def _license_entries(dist_info_dir: Path):
    """Map each License-File header value to the file's bytes in licenses/."""
    md = BytesParser().parsebytes((dist_info_dir / 'METADATA').read_bytes())
    result = {}
    for rel_path in md.get_all('License-File'):
        # The path is POSIX-style in the header; look it up component by
        # component below licenses/, confirming it is not flattened.
        path = dist_info_dir / 'licenses'
        for part in rel_path.split('/'):
            path = path / part
        assert_isfile(str(path))
        result[rel_path] = path.read_bytes()
    return result


def _wheel_license_entries(wheel_path: Path):
    dist_info = _wheel_dist_info(wheel_path)
    with zipfile.ZipFile(wheel_path) as zf:
        md = BytesParser().parsebytes(zf.read(dist_info + '/METADATA'))
        return {
            rel_path: zf.read(f'{dist_info}/licenses/{rel_path}')
            for rel_path in md.get_all('License-File')
        }


def _wheel_dist_info(wheel_path: Path):
    with zipfile.ZipFile(wheel_path) as zf:
        (dist_info,) = {
            n.split('/')[0] for n in zf.namelist() if n.endswith('.dist-info/METADATA')
        }
    return dist_info


EXPECTED_LICENSES = {
    'legal/core/LICENSE': b'CORE LICENSE',
    'legal/extra/LICENSE': b'EXTRA LICENSE',
}


def test_prepare_metadata_copies_license_files(tmp_path, monkeypatch):
    proj = tmp_path / 'proj'
    _write_license_project(proj)
    out = tmp_path / 'meta'  # prepared metadata lives away from the project
    out.mkdir()
    monkeypatch.chdir(proj)

    dirname = buildapi.prepare_metadata_for_build_wheel(str(out))
    dist_info = out / dirname

    # The second pattern matches one of the already-selected files; it must not
    # be duplicated, and only the two real files appear.
    assert _license_entries(dist_info) == EXPECTED_LICENSES

    # Other dist-info files are still intact and usable.
    assert_isfile(str(dist_info / 'WHEEL'))
    assert_isfile(str(dist_info / 'entry_points.txt'))
    cp = ConfigParser()
    cp.read(str(dist_info / 'entry_points.txt'))
    assert cp['console_scripts']['licmod'] == 'licmod:main'


def test_prepare_metadata_for_build_editable_copies_license_files(tmp_path, monkeypatch):
    proj = tmp_path / 'proj'
    _write_license_project(proj)
    out = tmp_path / 'meta'
    out.mkdir()
    monkeypatch.chdir(proj)

    dirname = buildapi.prepare_metadata_for_build_editable(str(out))
    assert _license_entries(out / dirname) == EXPECTED_LICENSES


def test_wheel_and_editable_license_files_match_prepared_metadata(tmp_path, monkeypatch):
    proj = tmp_path / 'proj'
    _write_license_project(proj)
    meta_out = tmp_path / 'meta'
    meta_out.mkdir()
    wheel_out = tmp_path / 'dist'
    wheel_out.mkdir()
    monkeypatch.chdir(proj)

    prepared = meta_out / buildapi.prepare_metadata_for_build_wheel(str(meta_out))
    prepared_entries = _license_entries(prepared)

    wheel = wheel_out / buildapi.build_wheel(str(wheel_out))
    assert _wheel_license_entries(wheel) == prepared_entries == EXPECTED_LICENSES

    editable = wheel_out / buildapi.build_editable(str(wheel_out))
    assert _wheel_license_entries(editable) == prepared_entries == EXPECTED_LICENSES

    # Sanity-check the wheel is otherwise usable.
    with zipfile.ZipFile(wheel) as zf:
        assert _wheel_dist_info(wheel) + '/WHEEL' in zf.namelist()
        assert _wheel_dist_info(wheel) + '/entry_points.txt' in zf.namelist()


def test_license_files_do_not_leak_between_projects(tmp_path, monkeypatch):
    first = tmp_path / 'first'
    _write_license_project(first)

    # Second project in the same process, with a single differently-named doc.
    second = tmp_path / 'second'
    second.mkdir()
    (second / 'othermod.py').write_text(
        '"""other."""\n__version__ = "0.2"\n', encoding='utf-8'
    )
    (second / 'COPYING.txt').write_text('SECOND COPYING', encoding='utf-8')
    (second / 'pyproject.toml').write_text(
        '[build-system]\n'
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        '[project]\n'
        'name = "othermod"\n'
        'version = "0.2"\n'
        'description = "y"\n'
        'license-files = ["COPYING.txt"]\n',
        encoding='utf-8',
    )

    monkeypatch.chdir(first)
    out1 = tmp_path / 'meta1'
    out1.mkdir()
    assert _license_entries(out1 / buildapi.prepare_metadata_for_build_wheel(str(out1))) == EXPECTED_LICENSES

    monkeypatch.chdir(second)
    out2 = tmp_path / 'meta2'
    out2.mkdir()
    dist_info2 = out2 / buildapi.prepare_metadata_for_build_wheel(str(out2))
    assert _license_entries(dist_info2) == {'COPYING.txt': b'SECOND COPYING'}
    assert sorted(p.name for p in (dist_info2 / 'licenses').iterdir()) == ['COPYING.txt']

    wheel2 = tmp_path / 'dist2'
    wheel2.mkdir()
    built2 = wheel2 / buildapi.build_wheel(str(wheel2))
    assert _wheel_license_entries(built2) == {'COPYING.txt': b'SECOND COPYING'}

def test_prepare_metadata_no_license_files(tmp_path, monkeypatch):
    # A project without any licence declaration must keep its current metadata
    # (no License-File headers, no licenses/ folder).
    proj = tmp_path / 'proj'
    proj.mkdir()
    (proj / 'plain.py').write_text('"""plain."""\n__version__ = "0.1"\n', encoding='utf-8')
    (proj / 'pyproject.toml').write_text(
        '[build-system]\n'
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        '[project]\n'
        'name = "plain"\n'
        'version = "0.1"\n'
        'description = "z"\n',
        encoding='utf-8',
    )
    out = tmp_path / 'meta'
    out.mkdir()
    monkeypatch.chdir(proj)

    dist_info = out / buildapi.prepare_metadata_for_build_wheel(str(out))
    md = BytesParser().parsebytes((dist_info / 'METADATA').read_bytes())
    assert md.get_all('License-File') is None
    assert not (dist_info / 'licenses').exists()


def test_prepare_metadata_default_license_glob(tmp_path, monkeypatch):
    # Projects relying on the default globs (no license-files key) still get
    # the matched file copied next to the metadata, as in the wheel.
    proj = tmp_path / 'proj'
    proj.mkdir()
    (proj / 'mod.py').write_text('"""mod."""\n__version__ = "0.1"\n', encoding='utf-8')
    (proj / 'LICENSE').write_text('DEFAULT LICENSE', encoding='utf-8')
    (proj / 'pyproject.toml').write_text(
        '[build-system]\n'
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        '[project]\n'
        'name = "mod"\n'
        'version = "0.1"\n'
        'description = "z"\n',
        encoding='utf-8',
    )
    out = tmp_path / 'meta'
    out.mkdir()
    monkeypatch.chdir(proj)

    dist_info = out / buildapi.prepare_metadata_for_build_wheel(str(out))
    assert _license_entries(dist_info) == {'LICENSE': b'DEFAULT LICENSE'}
