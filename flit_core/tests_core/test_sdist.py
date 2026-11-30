from io import BytesIO
import os
import os.path as osp
from pathlib import Path
import tarfile
import unicodedata
from zipfile import ZipFile
import pytest
from testpath import assert_isfile

from flit_core import sdist
from flit_core.wheel import make_wheel_in


def _write_minimal_project(proj):
    pkg = proj / 'mypkg'
    pkg.mkdir(parents=True)
    (pkg / '__init__.py').write_text(
        '"""demo package."""\n__version__ = "0.0.1"\n'
    )
    (proj / 'pyproject.toml').write_text(
        "[build-system]\n"
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        "[project]\n"
        "name = 'mypkg'\n"
        "version = '0.0.1'\n"
        "description = 'demo'\n",
        encoding='utf-8',
    )
    return pkg


# Content of the runtime data files used by the data-directory tests below.
RUNTIME_JSON = b'{"answer": 42}\n'
CODEC_TBL = b'CODEC TABLE V1\n\x00\x01\x02 binary payload\n'
CASE_JSON = b'{"case": "should not be packaged"}\n'


def _write_data_project(proj, sdist_table=""):
    """Small project with an external-data directory and a tests directory.

    Layout (all paths relative to *proj*)::

        mypkg/__init__.py
        pyproject.toml
        data/runtime.json
        data/nested/codec.tbl
        tests/case.json        # ordinary test data, not part of external-data

    *sdist_table* is appended verbatim under ``[tool.flit]`` (an
    ``[tool.flit.sdist]`` table) to drive include/exclude scenarios.
    """
    pkg = _write_minimal_project(proj)
    data = proj / 'data'
    nested = data / 'nested'
    nested.mkdir(parents=True)
    (data / 'runtime.json').write_bytes(RUNTIME_JSON)
    (nested / 'codec.tbl').write_bytes(CODEC_TBL)
    tests = proj / 'tests'
    tests.mkdir()
    (tests / 'case.json').write_bytes(CASE_JSON)
    (proj / 'pyproject.toml').write_text(
        "[build-system]\n"
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        "[project]\n"
        "name = 'mypkg'\n"
        "version = '0.0.1'\n"
        "description = 'demo'\n\n"
        "[tool.flit.external-data]\n"
        "directory = 'data'\n"
        + sdist_table,
        encoding='utf-8',
    )
    return pkg


def _wheel_data_members(whl_path):
    """Map data-member arcname -> bytes for a built wheel."""
    prefix = 'mypkg-0.0.1.data/data/'
    with ZipFile(whl_path, 'r') as zf:
        return {
            name[len(prefix):]: zf.read(name)
            for name in zf.namelist()
            if name.startswith(prefix)
        }


def _mkdir(p):
    p.mkdir(parents=True, exist_ok=True)
    return p


samples_dir = Path(__file__).parent / 'samples'

def test_make_sdist(tmp_path):
    # Smoke test of making a complete sdist
    builder = sdist.SdistBuilder.from_ini_path(samples_dir / 'package1.toml')
    builder.build(tmp_path)
    assert_isfile(tmp_path / 'package1-0.1.tar.gz')


def test_make_sdist_pep621(tmp_path):
    builder = sdist.SdistBuilder.from_ini_path(samples_dir / 'pep621' / 'pyproject.toml')
    path = builder.build(tmp_path)
    assert path == tmp_path / 'module1-0.1.tar.gz'
    assert_isfile(path)


def test_make_sdist_pep621_nodynamic(tmp_path):
    builder = sdist.SdistBuilder.from_ini_path(
        samples_dir / 'pep621_nodynamic' / 'pyproject.toml'
    )
    path = builder.build(tmp_path)
    assert path == tmp_path / 'module1-0.3.tar.gz'
    assert_isfile(path)


def test_clean_tarinfo():
    with tarfile.open(mode='w', fileobj=BytesIO()) as tf:
        ti = tf.gettarinfo(str(samples_dir / 'module1.py'))
    cleaned = sdist.clean_tarinfo(ti, mtime=42)
    assert cleaned.uid == 0
    assert cleaned.uname == ''
    assert cleaned.mtime == 42


def test_include_exclude():
    builder = sdist.SdistBuilder.from_ini_path(
        samples_dir / 'inclusion' / 'pyproject.toml'
    )
    files = builder.apply_includes_excludes(builder.select_files())

    assert osp.join('doc', 'test.rst') in files
    assert osp.join('doc', 'test.txt') not in files
    assert osp.join('doc', 'subdir', 'test.txt') in files
    assert osp.join('doc', 'subdir', 'subsubdir', 'test.md') not in files


def test_data_dir():
    builder = sdist.SdistBuilder.from_ini_path(
        samples_dir / 'with_data_dir' / 'pyproject.toml'
    )
    files = builder.apply_includes_excludes(builder.select_files())

    assert osp.join('data', 'share', 'man', 'man1', 'foo.1') in files


def test_filepatterns_unicode_normalisation(tmp_path):
    # CWE-176 / CWE-697: file selection must be normalisation-insensitive, so an
    # exclude/include rule still matches the same file when it is stored on disk
    # in a different Unicode normalisation form (as happens on macOS APFS/HFS+,
    # where glob() yields the rule's form but os.walk yields the on-disk form).
    nfc = unicodedata.normalize('NFC', 'café.txt')
    nfd = unicodedata.normalize('NFD', 'café.txt')
    assert nfc != nfd

    # File on disk under one form; glob() picks it up into the raw set as-is.
    (tmp_path / nfc).write_bytes(b'secret')
    pats = sdist.FilePatterns([nfc], str(tmp_path))
    assert nfc in pats.files  # raw on-disk form preserved (needed to open it)
    # A candidate walked in the *other* form must still match.
    assert pats.match_file(nfd) is True
    assert pats.match_file(nfc) is True

    # Same for directory patterns and the subdirectory-prefix check.
    nfc_dir = unicodedata.normalize('NFC', 'données')
    nfd_dir = unicodedata.normalize('NFD', 'données')
    (tmp_path / nfc_dir).mkdir()
    (tmp_path / nfc_dir / 'inner.txt').write_bytes(b'x')
    dpats = sdist.FilePatterns([nfc_dir], str(tmp_path))
    assert dpats.match_dir(nfd_dir) is True
    assert dpats.match_file(osp.join(nfd_dir, 'inner.txt')) is True


def test_apply_excludes_unicode_normalisation(tmp_path):
    # Integration-level regression for the macOS APFS scenario: the exclude rule
    # and the glob-built set are NFC, while the walk yields the file as NFD. The
    # secret must not survive into the selected file list. (ext4 glob/walk never
    # disagree on form, so we simulate APFS by feeding the walk result as NFD.)
    nfc = unicodedata.normalize('NFC', 'secret_café.txt')
    nfd = unicodedata.normalize('NFD', 'secret_café.txt')
    assert nfc != nfd

    pkg = tmp_path / 'mypkg'
    pkg.mkdir()
    (pkg / '__init__.py').write_text('"""demo package."""\n__version__ = "0.0.1"\n')
    (pkg / nfc).write_text('AWS_SECRET_ACCESS_KEY=AKIA_TOP_SECRET')  # on disk NFC
    (pkg / 'keep.txt').write_text('public\n')
    (tmp_path / 'pyproject.toml').write_text(
        "[build-system]\n"
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        "[project]\n"
        "name = 'mypkg'\n"
        "version = '0.0.1'\n"
        "description = 'demo'\n\n"
        "[tool.flit.sdist]\n"
        f"exclude = ['mypkg/{nfc}']\n",  # rule written NFC
        encoding='utf-8',
    )

    builder = sdist.SdistBuilder.from_ini_path(tmp_path / 'pyproject.toml')
    # Simulate the on-disk name being yielded by the walk in NFD form.
    walked = [
        osp.join('mypkg', nfd) if osp.basename(f) == nfc else f
        for f in builder.select_files()
    ]
    files = builder.apply_includes_excludes(walked)

    assert not any(
        unicodedata.normalize('NFC', osp.basename(f)) == nfc for f in files
    ), "NFD secret bypassed its NFC exclude rule"
    assert osp.join('mypkg', 'keep.txt') in files


def test_pep625(tmp_path):
    builder = sdist.SdistBuilder.from_ini_path(
        samples_dir / 'normalization' / 'pyproject.toml'
    )
    path = builder.build(tmp_path)
    assert path == tmp_path / 'my_python_module-0.0.1.tar.gz'
    assert_isfile(path)

def test_license_inside_src(tmp_path):
    builder = sdist.SdistBuilder.from_ini_path(
        samples_dir / 'license_in_src' / 'pyproject.toml'
    )
    path = builder.build(tmp_path)

    with tarfile.open(path, 'r|*') as tar:
        lic_count = sum(
            1 for member in iter(tar.next, None)
            if member.name == 'license_in_src-0/license_in_src/lic.txt'
        )

    assert lic_count == 1


@pytest.mark.parametrize('relpath, linkname, escapes', [
    (osp.join('mypkg', 'leak'), '/etc/passwd', True),            # absolute
    (osp.join('mypkg', 'leak'), osp.join('..', '..', 'secret'), True),  # climbs out
    (osp.join('mypkg', 'leak'), osp.join('..', 'sibling.py'), False),   # stays in tree
    (osp.join('mypkg', 'leak'), 'neighbour.py', False),          # same dir
    ('leak', 'pyproject.toml', False),                           # root-level, in tree
    ('leak', osp.join('..', 'outside'), True),                   # root-level escape
])
def test_symlink_target_escapes(relpath, linkname, escapes):
    assert sdist._symlink_target_escapes(relpath, linkname) is escapes


def test_sdist_rejects_external_symlink(tmp_path):
    # CWE-22 tar-slip: a symlink whose target escapes the project directory must
    # not be packed into the sdist, since on extraction it would point outside
    # the extraction root (arbitrary file read/overwrite on the consumer).
    outside = tmp_path / 'outside_secret.txt'
    outside.write_text('AWS_SECRET_ACCESS_KEY=AKIA_TOP_SECRET')

    proj = tmp_path / 'proj'
    pkg = _write_minimal_project(proj)
    (pkg / 'leak.txt').symlink_to(outside)  # escapes the project tree

    builder = sdist.SdistBuilder.from_ini_path(proj / 'pyproject.toml')
    with pytest.raises(Exception, match='outside the project directory'):
        builder.build(tmp_path / 'dist')


def test_sdist_allows_internal_symlink(tmp_path):
    # A symlink that stays within the project tree is fine and must still build.
    proj = tmp_path / 'proj'
    pkg = _write_minimal_project(proj)
    (pkg / 'real.txt').write_text('data')
    (pkg / 'link.txt').symlink_to('real.txt')  # relative, same directory

    builder = sdist.SdistBuilder.from_ini_path(proj / 'pyproject.toml')
    path = builder.build(tmp_path / 'dist')
    assert_isfile(path)
    with tarfile.open(path) as tar:
        names = {osp.basename(m.name) for m in tar.getmembers()}
    assert 'link.txt' in names


def test_direct_wheel_and_sdist_carry_all_data(tmp_path):
    # Baseline for the data-directory checks: a direct wheel packs every
    # runtime data file under {dist}.data/data/, and the minimal sdist selects
    # the same files at their project-relative locations.
    proj = tmp_path / 'proj'
    _write_data_project(proj)
    ini = proj / 'pyproject.toml'

    info = make_wheel_in(ini, _mkdir(tmp_path / 'dist_wheel'))
    assert _wheel_data_members(info.file) == {
        'runtime.json': RUNTIME_JSON,
        'nested/codec.tbl': CODEC_TBL,
    }

    builder = sdist.SdistBuilder.from_ini_path(ini)
    selected = {f.replace(os.sep, '/')
                for f in builder.apply_includes_excludes(builder.select_files())}
    assert 'data/runtime.json' in selected
    assert 'data/nested/codec.tbl' in selected
    # tests/case.json is ordinary test data and stays out of the minimal sdist.
    assert 'tests/case.json' not in selected


def test_exclude_beats_include_for_data_file(tmp_path):
    # An explicit exclude must keep winning even if an include names the same
    # runtime data file, and the missing data file must be reported by its
    # project-relative path rather than silently dropped.
    proj = tmp_path / 'proj'
    _write_data_project(proj, sdist_table=(
        "\n[tool.flit.sdist]\n"
        "include = ['data/runtime.json']\n"
        "exclude = ['data/runtime.json']\n"
    ))
    ini = proj / 'pyproject.toml'
    builder = sdist.SdistBuilder.from_ini_path(ini)

    with pytest.raises(Exception, match=r'data/runtime\.json'):
        builder.apply_includes_excludes(builder.select_files())

    dist = tmp_path / 'dist'
    dist.mkdir()
    with pytest.raises(Exception, match=r'data/runtime\.json'):
        builder.build(dist)
    # The build is rejected before any archive is written.
    assert list(dist.iterdir()) == []


def test_data_check_ignored_when_no_data_directory(tmp_path):
    # Projects without an external-data directory keep the ordinary
    # include/exclude filtering and never trigger the missing-data check.
    proj = tmp_path / 'proj'
    pkg = _write_minimal_project(proj)
    docs = proj / 'doc'
    docs.mkdir()
    (docs / 'guide.rst').write_text('docs\n')
    (docs / 'draft.txt').write_text('scratch\n')
    (pkg / 'keep.txt').write_text('keep\n')
    (proj / 'pyproject.toml').write_text(
        "[build-system]\n"
        "requires = ['flit_core >=3.2,<4']\n"
        "build-backend = 'flit_core.buildapi'\n\n"
        "[project]\n"
        "name = 'mypkg'\n"
        "version = '0.0.1'\n"
        "description = 'demo'\n\n"
        "[tool.flit.sdist]\n"
        "include = ['doc']\n"
        "exclude = ['doc/*.txt']\n",
        encoding='utf-8',
    )

    builder = sdist.SdistBuilder.from_ini_path(proj / 'pyproject.toml')
    assert builder.data_files() == []
    files = builder.apply_includes_excludes(builder.select_files())
    assert osp.join('doc', 'guide.rst') in files
    assert osp.join('doc', 'draft.txt') not in files
    assert osp.join('mypkg', 'keep.txt') in files


def test_sdist_rebuilt_wheel_matches_direct_wheel_data(tmp_path):
    # End-to-end parity between the two CI routes:
    #   1. wheel built directly from the source tree, and
    #   2. sdist unpacked into a clean directory, then wheel rebuilt from it.
    # All data members must match by relative path and by byte content, and the
    # tests/ data must never enter the sdist.
    proj = tmp_path / 'proj'
    _write_data_project(proj)
    ini = proj / 'pyproject.toml'

    direct = make_wheel_in(ini, _mkdir(tmp_path / 'dist_direct'))
    direct_members = _wheel_data_members(direct.file)

    builder = sdist.SdistBuilder.from_ini_path(ini)
    sdist_path = builder.build(tmp_path / 'dist_sd')
    assert_isfile(sdist_path)

    with tarfile.open(sdist_path) as tf:
        top = f'{builder.dir_name}/'
        sdist_names = {
            n[len(top):] for n in tf.getnames() if n.startswith(top)
        }
    # The runtime data is archived at its project-relative path; the test file
    # (which is not under the data directory) is excluded.
    assert 'data/runtime.json' in sdist_names
    assert 'data/nested/codec.tbl' in sdist_names
    assert 'tests/case.json' not in sdist_names

    clean = tmp_path / 'clean'
    clean.mkdir()
    with tarfile.open(sdist_path) as tf:
        kw = {'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}
        tf.extractall(clean, **kw)
    roots = list(clean.iterdir())
    assert len(roots) == 1
    unpacked = roots[0]

    rebuilt = make_wheel_in(unpacked / 'pyproject.toml',
                            _mkdir(tmp_path / 'dist_rebuilt'))
    rebuilt_members = _wheel_data_members(rebuilt.file)

    assert set(rebuilt_members) == set(direct_members)
    assert rebuilt_members == direct_members

