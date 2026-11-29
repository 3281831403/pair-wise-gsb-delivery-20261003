from pathlib import Path
import pytest
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory
import zipfile
from testpath import assert_isdir, MockCommand

from flit_core import common
import flit
from flit import build

samples_dir = Path(__file__).parent / 'samples'

LIST_FILES_TEMPLATE = """\
#!{python}
import sys
from os.path import join
if '--deleted' not in sys.argv:
    files = ['pyproject.toml', '{module}', 'EG_README.rst']
    print('\\0'.join(files), end='\\0')
"""

def test_build_main(copy_sample):
    td = copy_sample('module1_toml')
    (td / '.git').mkdir()   # Fake a git repo

    with MockCommand('git', LIST_FILES_TEMPLATE.format(
            python=sys.executable, module='module1.py')):
        res = build.main(td / 'pyproject.toml')
    assert res.wheel.file.suffix == '.whl'
    assert res.sdist.file.name.endswith('.tar.gz')

    assert_isdir(td / 'dist')

def test_build_sdist_only(copy_sample):
    td = copy_sample('module1_toml')
    (td / '.git').mkdir()  # Fake a git repo

    with MockCommand('git', LIST_FILES_TEMPLATE.format(
            python=sys.executable, module='module1.py')):
        res = build.main(td / 'pyproject.toml', formats={'sdist'})
    assert res.wheel is None

    # Compare str path to work around pathlib/pathlib2 mismatch on Py 3.5
    assert [str(p) for p in (td / 'dist').iterdir()] == [str(res.sdist.file)]

def test_build_wheel_only(copy_sample):
    td = copy_sample('module1_toml')
    (td / '.git').mkdir()  # Fake a git repo

    with MockCommand('git', LIST_FILES_TEMPLATE.format(
            python=sys.executable, module='module1.py')):
        res = build.main(td / 'pyproject.toml', formats={'wheel'})
    assert res.sdist is None

    # Compare str path to work around pathlib/pathlib2 mismatch on Py 3.5
    assert [str(p) for p in (td / 'dist').iterdir()] == [str(res.wheel.file)]

def test_build_ns_main(copy_sample):
    td = copy_sample('ns1-pkg')
    (td / '.git').mkdir()   # Fake a git repo

    with MockCommand('git', LIST_FILES_TEMPLATE.format(
            python=sys.executable, module='ns1/pkg/__init__.py')):
        res = build.main(td / 'pyproject.toml')
    assert res.wheel.file.suffix == '.whl'
    assert res.sdist.file.name.endswith('.tar.gz')

    assert_isdir(td / 'dist')


def _write_project_with_data(proj, exclude):
    """Package with external data, plus a test file and a runtime data file."""
    (proj / 'mypkg').mkdir(parents=True)
    (proj / 'mypkg' / '__init__.py').write_text('"""demo."""\n__version__ = "0.1"\n')
    (proj / 'data').mkdir()
    (proj / 'data' / 'runtime.json').write_text('{"runtime": true}\n')
    (proj / 'tests').mkdir()
    (proj / 'tests' / 'case.json').write_text('{"case": 1}\n')
    (proj / 'pyproject.toml').write_text(
        "[build-system]\n"
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        "[project]\n"
        "name = 'mypkg'\n"
        "version = '0.1'\n"
        "description = 'demo'\n\n"
        "[tool.flit.external-data]\n"
        "directory = 'data'\n\n"
        "[tool.flit.sdist]\n"
        f"exclude = [{', '.join(repr(p) for p in exclude)}]\n",
        encoding='utf-8',
    )


def _data_members(whl_path):
    with zipfile.ZipFile(str(whl_path)) as zf:
        return sorted(
            n for n in zf.namelist() if n.startswith('mypkg-0.1.data/')
        )


def test_sdist_excluding_wheel_data_reported(tmp_path):
    # The direct wheel includes data/runtime.json, so excluding it from the
    # sdist would make 'wheel from sdist' differ from 'wheel from source'.
    _write_project_with_data(tmp_path, exclude=['tests/**', 'data/runtime.json'])

    direct = build.main(
        tmp_path / 'pyproject.toml', formats={'wheel'}, use_vcs=False
    )
    assert _data_members(direct.wheel.file) == [
        'mypkg-0.1.data/data/runtime.json'
    ]

    with pytest.raises(Exception) as exc_info:
        build.main(tmp_path / 'pyproject.toml', formats={'sdist'}, use_vcs=False)
    assert 'data/runtime.json' in str(exc_info.value)


def test_wheel_from_sdist_keeps_wheel_data(tmp_path):
    # Once the data file is not excluded, both CI paths build the same wheel
    # data; excluding ordinary test files is still allowed.
    _write_project_with_data(tmp_path, exclude=['tests/**'])

    direct = build.main(
        tmp_path / 'pyproject.toml', formats={'wheel'}, use_vcs=False
    )
    direct_data = _data_members(direct.wheel.file)
    # Move the direct wheel aside: the second build writes to the same dist
    # dir and would otherwise overwrite it with the wheel-from-sdist.
    shutil.move(str(direct.wheel.file), str(tmp_path / 'direct.whl'))

    from_sdist = build.main(tmp_path / 'pyproject.toml', use_vcs=False)

    assert from_sdist.sdist is not None
    assert direct_data == [
        'mypkg-0.1.data/data/runtime.json'
    ]
    assert _data_members(from_sdist.wheel.file) == direct_data

    with tarfile.open(str(from_sdist.sdist.file)) as tf:
        names = tf.getnames()
    assert 'mypkg-0.1/data/runtime.json' in names
    assert not any(n.endswith('tests/case.json') for n in names)


def test_build_reports_data_excluded_from_sdist(tmp_path):
    # `flit build` should tell the user which data file would be missing, and
    # exit cleanly rather than with a traceback.
    _write_project_with_data(tmp_path, exclude=['tests/**', 'data/runtime.json'])

    with pytest.raises(SystemExit) as exc_info:
        flit.main([
            '-f', str(tmp_path / 'pyproject.toml'), 'build', '--no-use-vcs'
        ])
    assert exc_info.value.code == (
        "Files from the external data directory are left out of the sdist: "
        "data/runtime.json. A wheel built directly from the source tree "
        "includes these files, so a wheel rebuilt from this sdist would "
        "contain different data (the two build paths would silently differ). "
        "Don't exclude them in [tool.flit.sdist], and make sure they are not "
        "ignored by version control if the file list comes from there."
    )


def test_build_invalid_version_exits_without_traceback(copy_sample):
    td = copy_sample('module1_toml')
    (td / 'module1.py').write_text('"""Example module"""\n\n__version__ = "1.0 beta"\n')

    with pytest.raises(SystemExit) as exc_info:
        flit.main(['-f', str(td / 'pyproject.toml'), 'build', '--no-use-vcs'])
    assert exc_info.value.code == "Version number '1.0 beta' does not match PEP 440 rules"

def test_build_module_no_docstring():
    with TemporaryDirectory() as td:
        pyproject = Path(td, 'pyproject.toml')
        shutil.copy(str(samples_dir / 'no_docstring-pkg.toml'), str(pyproject))
        shutil.copy(str(samples_dir / 'no_docstring.py'), td)
        shutil.copy(str(samples_dir / 'EG_README.rst'), td)
        Path(td, '.git').mkdir()   # Fake a git repo


        with MockCommand('git', LIST_FILES_TEMPLATE.format(
                python=sys.executable, module='no_docstring.py')):
            with pytest.raises(common.NoDocstringError) as exc_info:
                build.main(pyproject)
            assert 'no_docstring.py' in str(exc_info.value)
