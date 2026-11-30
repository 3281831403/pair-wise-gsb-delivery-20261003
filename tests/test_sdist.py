import ast
import os
from os.path import join as pjoin
from pathlib import Path
import pytest
from shutil import which, copytree
from subprocess import run
import sys
import tarfile
from tempfile import TemporaryDirectory
from testpath import assert_isfile, MockCommand

from flit import sdist, common

samples_dir = Path(__file__).parent / 'samples'

def test_auto_packages():
    module = common.Module('package1', samples_dir / 'package1')
    packages, pkg_data = sdist.auto_packages(module)
    assert packages == ['package1', 'package1.subpkg', 'package1.subpkg2']
    assert pkg_data == {'': ['*'],
                        'package1': ['data_dir/*'],
                        'package1.subpkg': ['sp_data_dir/*'],
                       }

def test_make_sdist():
    # Smoke test of making a complete sdist
    if not which('git'):
        pytest.skip("requires git")
    builder = sdist.SdistBuilder.from_ini_path(samples_dir / 'package1' / 'pyproject.toml')
    with TemporaryDirectory() as td:
        td = Path(td)
        builder.build(td)
        sdist_file = td / 'package1-0.1.tar.gz'
        assert_isfile(sdist_file)

        with tarfile.open(str(sdist_file)) as tf:
            assert 'package1-0.1/pyproject.toml' in tf.getnames()


LIST_FILES = """\
#!{python}
import sys
from os.path import join
if '--deleted' not in sys.argv:
    files = [
        'foo',
        join('dir1', 'bar'),
        join('dir1', 'subdir', 'qux'),
        join('dir2', 'abc'),
        join('dist', 'def'),
    ]
    mode = '{vcs}'
    if mode == 'git':
        print('\\0'.join(files), end='\\0')
    elif mode == 'hg':
        for f in files:
            print(f)
"""

LIST_FILES_GIT = LIST_FILES.format(python=sys.executable, vcs='git')
LIST_FILES_HG = LIST_FILES.format(python=sys.executable, vcs='hg')


def test_get_files_list_git(copy_sample):
    td = copy_sample('module1_toml')
    (td / '.git').mkdir()

    builder = sdist.SdistBuilder.from_ini_path(td / 'pyproject.toml')
    with MockCommand('git', LIST_FILES_GIT):
        files = builder.select_files()

    assert set(files) == {
        'foo', pjoin('dir1', 'bar'), pjoin('dir1', 'subdir', 'qux'),
        pjoin('dir2', 'abc')
    }

def test_get_files_list_with_real_git(copy_sample):
    if not which('git'):
        pytest.skip("requires git")

    td = copy_sample('module1_toml')
    unicode_file = td / 'café.txt'
    unicode_file.write_text('tracked by git', encoding='utf-8')

    run(['git', 'init'], cwd=td, check=True, capture_output=True)
    run(['git', 'add', '.'], cwd=td, check=True, capture_output=True)

    builder = sdist.SdistBuilder.from_ini_path(td / 'pyproject.toml')
    files = builder.select_files()

    assert unicode_file.name in files

def test_get_files_list_hg(tmp_path):
    dir1 = tmp_path / 'dir1'
    copytree(str(samples_dir / 'module1_toml'), str(dir1))
    (tmp_path / '.hg').mkdir()
    builder = sdist.SdistBuilder.from_ini_path(dir1 / 'pyproject.toml')
    with MockCommand('hg', LIST_FILES_HG):
        files = builder.select_files()

    assert set(files) == {
        'bar', pjoin('subdir', 'qux')
    }


# Every file the VCS is asked about for the with_data_dir sample project,
# relative to the project root, using POSIX separators as git/hg report them.
DATA_PROJECT_ALL = [
    'pyproject.toml',
    'mypkg/__init__.py',
    'data/runtime.json',
    'data/nested/codec.tbl',
    'tests/case.json',
]


def _fake_git_listing(omit=()):
    """Build a fake ``git`` command listing the data project's tracked files.

    *omit* are POSIX-relative paths left out of the listing, so the VCS can be
    made to "forget" a file that still exists on disk (no external service is
    involved). The ``--deleted/--others`` probe returns nothing, mimicking a
    clean working tree apart from the omitted tracking entry.
    """
    files = [f for f in DATA_PROJECT_ALL if f not in omit]
    return ("#!{python}\n"
            "import sys\n"
            "if '--deleted' in sys.argv:\n"
            "    sys.stdout.write('')\n"
            "else:\n"
            "    files = {files!r}\n"
            "    sys.stdout.write('\\0'.join(files) + '\\0')\n"
            ).format(python=sys.executable, files=files)


def test_vcs_sdist_rejects_missing_data_file(copy_sample):
    # The VCS file set omits data/nested/codec.tbl even though the file is
    # present in the working tree. Building the sdist must be rejected up front
    # and name the project-relative path of the missing runtime data.
    td = copy_sample('with_data_dir')
    (td / '.git').mkdir()  # Fake a git repository so identify_vcs() finds git

    builder = sdist.SdistBuilder.from_ini_path(td / 'pyproject.toml')
    with MockCommand('git', _fake_git_listing(omit=('data/nested/codec.tbl',))):
        with pytest.raises(Exception, match=r'data/nested/codec\.tbl'):
            builder.apply_includes_excludes(builder.select_files())

    dist = td / 'dist'
    dist.mkdir()
    with MockCommand('git', _fake_git_listing(omit=('data/nested/codec.tbl',))):
        with pytest.raises(Exception, match=r'data/nested/codec\.tbl'):
            builder.build(dist)
    # Nothing is written when the selection is rejected.
    assert list(dist.iterdir()) == []


def test_vcs_sdist_includes_all_data_files(copy_sample):
    # When the VCS reports every file, the same data-directory check passes and
    # both runtime data files land in the sdist at their project-relative
    # paths. The unrelated tests/case.json is selected by VCS here but is not a
    # data-directory member, so it does not affect the data check.
    td = copy_sample('with_data_dir')
    (td / '.git').mkdir()

    builder = sdist.SdistBuilder.from_ini_path(td / 'pyproject.toml')
    with TemporaryDirectory() as out:
        with MockCommand('git', _fake_git_listing()):
            sdist_file = builder.build(Path(out))

        with tarfile.open(str(sdist_file)) as tf:
            names = tf.getnames()

    assert any(n.endswith('data/runtime.json') for n in names)
    assert any(n.endswith('data/nested/codec.tbl') for n in names)


def test_vcs_sdist_rejects_missing_data_file_real_git(copy_sample):
    # Same guard driven by a real local Git repository (no external service):
    # commit everything except data/nested/codec.tbl while leaving the file on
    # disk, so the working tree has it but the VCS file set does not.
    if not which('git'):
        pytest.skip("requires git")

    td = copy_sample('with_data_dir')
    run(['git', 'init'], cwd=td, check=True, capture_output=True)
    run(['git', 'add', '.'], cwd=td, check=True, capture_output=True)
    # Untrack the nested data file without deleting it from the working tree.
    run(['git', 'reset', '-q', 'data/nested/codec.tbl'],
        cwd=td, check=True, capture_output=True)

    builder = sdist.SdistBuilder.from_ini_path(td / 'pyproject.toml')

    # The omitted file is untracked, so the VCS builder's own untracked-file
    # guard fires first and refuses the build.
    with pytest.raises(common.VCSError):
        builder.select_files()

    # Independently, feed the tracked-only listing through the same selection
    # check the builder uses: the data-directory diff names the missing file by
    # its project-relative path even though it still exists on disk.
    tracked_files = run(
        ['git', 'ls-files'], cwd=td, check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert 'data/nested/codec.tbl' not in tracked_files
    normed = [os.path.normpath(f) for f in tracked_files if f]
    with pytest.raises(Exception, match=r'data/nested/codec\.tbl'):
        builder.apply_includes_excludes(normed)


def test_make_stubs_pkg():
    builder = sdist.SdistBuilder.from_ini_path(samples_dir / 'sample-stubs' / 'pyproject.toml')
    with TemporaryDirectory() as td:
        td = Path(td)
        builder.build(td)
        sdist_file = td / 'wcwidth_stubs-0.2.13.1.tar.gz'
        assert_isfile(sdist_file)
