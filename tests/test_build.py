from pathlib import Path
import pytest
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory
from testpath import assert_isdir, MockCommand
from unittest.mock import patch
import zipfile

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


def _dist_files(td):
    return {p.name for p in (td / 'dist').iterdir()}

def _module_source_in_wheel(wheel_path, module='module1.py'):
    with zipfile.ZipFile(str(wheel_path)) as zf:
        return zf.read(module)

def _module_source_in_sdist(sdist_path, module='module1.py'):
    with tarfile.open(str(sdist_path)) as tf:
        member = next(m for m in tf.getmembers() if m.name.endswith('/' + module)
                      and m.name.count('/') == 1)
        return tf.extractfile(member).read()


def test_build_main(copy_sample):
    td = copy_sample('module1_toml')
    (td / '.git').mkdir()   # Fake a git repo

    with MockCommand('git', LIST_FILES_TEMPLATE.format(
            python=sys.executable, module='module1.py')):
        res = build.main(td / 'pyproject.toml')
    assert res.wheel.file.suffix == '.whl'
    assert res.sdist.file.name.endswith('.tar.gz')

    assert_isdir(td / 'dist')

    # The returned paths point at the artifacts that ended up in dist/
    assert {str(res.wheel.file), str(res.sdist.file)} == \
           {str(p) for p in (td / 'dist').iterdir()}


def test_build_both_is_all_or_nothing(copy_sample):
    """A failed wheel write must not disturb an existing wheel + sdist pair.

    Build a working 1.0 pair, change the source so a new pair would be built,
    then make writing the wheel fail. The two 1.0 files must remain
    byte-for-byte untouched. Once the failure is removed, both files are
    replaced together with artifacts built from the new source.
    """
    td = copy_sample('module1_toml')
    (td / '.git').mkdir()   # Fake a git repo
    git_cmd = MockCommand('git', LIST_FILES_TEMPLATE.format(
            python=sys.executable, module='module1.py'))
    ini = td / 'pyproject.toml'
    module = td / 'module1.py'

    old_source = b'"""Example module"""\n\n__version__ = "1.0"\n'
    new_source = b'"""Example module"""\n\n__version__ = "1.0"\n\nEXTRA = "changed"\n'

    with git_cmd:
        module.write_bytes(old_source)
        build.main(ini)

        old_files = _dist_files(td)
        expected_files = {'module1-1.0.tar.gz', 'module1-1.0-py2.py3-none-any.whl'}
        assert old_files == expected_files
        old_bytes = {name: (td / 'dist' / name).read_bytes() for name in old_files}
        sdist, wheel = (td / 'dist' / n for n in
                        ('module1-1.0.tar.gz', 'module1-1.0-py2.py3-none-any.whl'))
        assert _module_source_in_sdist(sdist) == old_source
        assert _module_source_in_wheel(wheel) == old_source

        # Change the source, but keep the version, so a rebuild reuses the
        # same filenames and therefore has to replace the old contents.
        module.write_bytes(new_source)

        with patch('flit.build.make_wheel_in', side_effect=OSError('disk full')):
            with pytest.raises(OSError, match='disk full'):
                build.main(ini)

        # Nothing in dist/ changed, and no stray files were left behind
        assert _dist_files(td) == old_files
        assert {name: (td / 'dist' / name).read_bytes() for name in old_files} \
               == old_bytes
        assert _module_source_in_sdist(sdist) == old_source

        # With the fault removed, both files are replaced together
        res = build.main(ini)

    assert _dist_files(td) == expected_files
    assert {str(res.wheel.file), str(res.sdist.file)} == \
           {str(p) for p in (td / 'dist').iterdir()}
    # Both artifacts now come from the new source
    assert _module_source_in_sdist(sdist) == new_source
    assert _module_source_in_wheel(wheel) == new_source
    # ...and both differ from the 1.0 files we started with
    assert {name: (td / 'dist' / name).read_bytes() for name in old_files} \
           != old_bytes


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
