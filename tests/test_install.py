import json
import os
import pathlib
import sys
import subprocess
import tempfile
from unittest import TestCase, SkipTest, skipIf
from unittest.mock import patch

import pytest
from testpath import (
    assert_isfile, assert_isdir, assert_islink, assert_not_path_exists, MockCommand
)

from flit import install
from flit.install import Installer, _requires_dist_to_pip_requirement, DependencyError

tests_dir = pathlib.Path(__file__).parent
samples_dir = tests_dir / 'samples'
core_samples_dir = tests_dir.parent / 'flit_core' / 'tests_core' / 'samples'

class InstallTests(TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.get_dirs_patch = patch('flit.install.get_dirs',
                return_value={
                    'scripts': os.path.join(td.name, 'scripts'),
                    'purelib': os.path.join(td.name, 'site-packages'),
                    'data': os.path.join(td.name, 'data'),
                })
        self.get_dirs_patch.start()
        self.tmpdir = pathlib.Path(td.name)

    def tearDown(self):
        self.get_dirs_patch.stop()

    def _assert_direct_url(self, directory, package, version, expected_editable):
        direct_url_file = (
            self.tmpdir
            / 'site-packages'
            / f'{package}-{version}.dist-info'
            / 'direct_url.json'
        )
        assert_isfile(direct_url_file)
        with direct_url_file.open() as f:
            direct_url = json.load(f)
            assert direct_url['url'].startswith('file:///')
            assert direct_url['url'] == directory.as_uri()
            assert direct_url['dir_info'].get('editable') is expected_editable

    def test_install_module(self):
        Installer.from_ini_path(samples_dir / 'module1_toml' / 'pyproject.toml').install_directly()
        assert_isfile(self.tmpdir / 'site-packages' / 'module1.py')
        assert_isdir(self.tmpdir / 'site-packages' / 'module1-0.1.dist-info')
        self._assert_direct_url(
            samples_dir / 'module1_toml', 'module1', '0.1', expected_editable=False
        )

    @skipIf(not core_samples_dir.is_dir(), "Missing flit_core samples")
    def test_install_module_pep621(self):
        Installer.from_ini_path(
            core_samples_dir / 'pep621_nodynamic' / 'pyproject.toml',
        ).install_directly()
        assert_isfile(self.tmpdir / 'site-packages' / 'module1.py')
        assert_isdir(self.tmpdir / 'site-packages' / 'module1-0.3.dist-info')
        self._assert_direct_url(
            core_samples_dir / 'pep621_nodynamic', 'module1', '0.3',
            expected_editable=False
        )

    def test_install_package(self):
        oldcwd = os.getcwd()
        os.chdir(str(samples_dir / 'package1'))
        try:
            Installer.from_ini_path(pathlib.Path('pyproject.toml')).install_directly()
        finally:
            os.chdir(oldcwd)
        assert_isdir(self.tmpdir / 'site-packages' / 'package1')
        assert_isdir(self.tmpdir / 'site-packages' / 'package1-0.1.dist-info')
        assert_isfile(self.tmpdir / 'scripts' / 'pkg_script')
        with (self.tmpdir / 'scripts' / 'pkg_script').open() as f:
            assert f.readline().strip() == "#!" + sys.executable
        if sys.platform == 'win32':
            cmd_path = self.tmpdir / 'scripts' / 'pkg_script.cmd'
            assert_isfile(cmd_path)
            raw = cmd_path.read_bytes()
            assert b'\r\r\n' not in raw
            assert raw.startswith(b'@echo off\r\n')
            assert sys.executable.encode('utf-8') in raw
        self._assert_direct_url(
            samples_dir / 'package1', 'package1', '0.1', expected_editable=False
        )

    def test_install_module_in_src(self):
        oldcwd = os.getcwd()
        os.chdir(samples_dir / 'packageinsrc')
        try:
            Installer.from_ini_path(pathlib.Path('pyproject.toml')).install_directly()
        finally:
            os.chdir(oldcwd)
        assert_isfile(self.tmpdir / 'site-packages' / 'module1.py')
        assert_isdir(self.tmpdir / 'site-packages' / 'module1-0.1.dist-info')

    def test_install_ns_package_native(self):
        Installer.from_ini_path(samples_dir / 'ns1-pkg' / 'pyproject.toml').install_directly()
        assert_isdir(self.tmpdir / 'site-packages' / 'ns1')
        assert_isfile(self.tmpdir / 'site-packages' / 'ns1' / 'pkg' / '__init__.py')
        assert_not_path_exists(self.tmpdir / 'site-packages' / 'ns1' / '__init__.py')
        assert_isdir(self.tmpdir / 'site-packages' / 'ns1_pkg-0.1.dist-info')

    def test_install_ns_package_module_native(self):
        Installer.from_ini_path(samples_dir / 'ns1-pkg-mod' / 'pyproject.toml').install_directly()
        assert_isfile(self.tmpdir / 'site-packages' / 'ns1' / 'module.py')
        assert_not_path_exists(self.tmpdir / 'site-packages' / 'ns1' / '__init__.py')

    def test_install_ns_package_native_symlink(self):
        if os.name == 'nt':
            raise SkipTest('symlink')
        Installer.from_ini_path(
            samples_dir / 'ns1-pkg' / 'pyproject.toml', symlink=True
        ).install_directly()
        Installer.from_ini_path(
            samples_dir / 'ns1-pkg2' / 'pyproject.toml', symlink=True
        ).install_directly()
        Installer.from_ini_path(
            samples_dir / 'ns1-pkg-mod' / 'pyproject.toml', symlink=True
        ).install_directly()
        assert_isdir(self.tmpdir / 'site-packages' / 'ns1')
        assert_isdir(self.tmpdir / 'site-packages' / 'ns1' / 'pkg')
        assert_islink(self.tmpdir / 'site-packages' / 'ns1' / 'pkg',
                      to=str(samples_dir / 'ns1-pkg' / 'ns1' / 'pkg'))
        assert_isdir(self.tmpdir / 'site-packages' / 'ns1_pkg-0.1.dist-info')

        assert_isdir(self.tmpdir / 'site-packages' / 'ns1' / 'pkg2')
        assert_islink(self.tmpdir / 'site-packages' / 'ns1' / 'pkg2',
                      to=str(samples_dir / 'ns1-pkg2' / 'ns1' / 'pkg2'))
        assert_isdir(self.tmpdir / 'site-packages' / 'ns1_pkg2-0.1.dist-info')

        assert_islink(self.tmpdir / 'site-packages' / 'ns1' / 'module.py',
                      to=samples_dir / 'ns1-pkg-mod' / 'ns1' / 'module.py')
        assert_isdir(self.tmpdir / 'site-packages' / 'ns1_module-0.1.dist-info')

    def test_install_ns_package_pth_file(self):
        Installer.from_ini_path(
            samples_dir / 'ns1-pkg' / 'pyproject.toml', pth=True
        ).install_directly()

        pth_file = self.tmpdir / 'site-packages' / 'ns1.pkg.pth'
        assert_isfile(pth_file)
        assert pth_file.read_text('utf-8').strip() == str(samples_dir / 'ns1-pkg')

    def test_symlink_package(self):
        if os.name == 'nt':
            raise SkipTest("symlink")
        Installer.from_ini_path(samples_dir / 'package1' / 'pyproject.toml', symlink=True).install()
        assert_islink(self.tmpdir / 'site-packages' / 'package1',
                      to=samples_dir / 'package1' / 'package1')
        assert_isfile(self.tmpdir / 'scripts' / 'pkg_script')
        with (self.tmpdir / 'scripts' / 'pkg_script').open() as f:
            assert f.readline().strip() == "#!" + sys.executable
        self._assert_direct_url(
            samples_dir / 'package1', 'package1', '0.1', expected_editable=True
        )

    @skipIf(not core_samples_dir.is_dir(), "Missing flit_core samples")
    def test_symlink_module_pep621(self):
        if os.name == 'nt':
            raise SkipTest("symlink")
        Installer.from_ini_path(
            core_samples_dir / 'pep621_nodynamic' / 'pyproject.toml', symlink=True
        ).install_directly()
        assert_islink(self.tmpdir / 'site-packages' / 'module1.py',
                      to=core_samples_dir / 'pep621_nodynamic' / 'module1.py')
        assert_isdir(self.tmpdir / 'site-packages' / 'module1-0.3.dist-info')
        self._assert_direct_url(
            core_samples_dir / 'pep621_nodynamic', 'module1', '0.3',
            expected_editable=True
        )

    def test_symlink_module_in_src(self):
        if os.name == 'nt':
            raise SkipTest("symlink")
        oldcwd = os.getcwd()
        os.chdir(samples_dir / 'packageinsrc')
        try:
            Installer.from_ini_path(
                pathlib.Path('pyproject.toml'), symlink=True
            ).install_directly()
        finally:
            os.chdir(oldcwd)
        assert_islink(self.tmpdir / 'site-packages' / 'module1.py',
                      to=(samples_dir / 'packageinsrc' / 'src' / 'module1.py'))
        assert_isdir(self.tmpdir / 'site-packages' / 'module1-0.1.dist-info')

    def test_pth_package(self):
        Installer.from_ini_path(samples_dir / 'package1' / 'pyproject.toml', pth=True).install()
        assert_isfile(self.tmpdir / 'site-packages' / 'package1.pth')
        with open(str(self.tmpdir / 'site-packages' / 'package1.pth')) as f:
            assert f.read() == str(samples_dir / 'package1')
        assert_isfile(self.tmpdir / 'scripts' / 'pkg_script')
        self._assert_direct_url(
            samples_dir / 'package1', 'package1', '0.1', expected_editable=True
        )

    def test_pth_module_in_src(self):
        oldcwd = os.getcwd()
        os.chdir(samples_dir / 'packageinsrc')
        try:
            Installer.from_ini_path(
                pathlib.Path('pyproject.toml'), pth=True
            ).install_directly()
        finally:
            os.chdir(oldcwd)
        pth_path = self.tmpdir / 'site-packages' / 'module1.pth'
        assert_isfile(pth_path)
        assert pth_path.read_text('utf-8').strip() == str(
            samples_dir / 'packageinsrc' / 'src'
        )
        assert_isdir(self.tmpdir / 'site-packages' / 'module1-0.1.dist-info')

    def test_dist_name(self):
        Installer.from_ini_path(samples_dir / 'altdistname' / 'pyproject.toml').install_directly()
        assert_isdir(self.tmpdir / 'site-packages' / 'package1')
        assert_isdir(self.tmpdir / 'site-packages' / 'package_dist1-0.1.dist-info')

    def test_entry_points(self):
        Installer.from_ini_path(samples_dir / 'entrypoints_valid' / 'pyproject.toml').install_directly()
        assert_isfile(self.tmpdir / 'site-packages' / 'package1-0.1.dist-info' / 'entry_points.txt')

    def test_pip_install(self):
        ins = Installer.from_ini_path(samples_dir / 'package1' / 'pyproject.toml', python='mock_python',
                        user=False)

        with MockCommand('mock_python') as mock_py:
            ins.install()

        calls = mock_py.get_calls()
        assert len(calls) == 1
        cmd = calls[0]['argv']
        assert cmd[1:4] == ['-m', 'pip', 'install']
        assert cmd[4].endswith('package1')

    def test_symlink_other_python(self):
        if os.name == 'nt':
            raise SkipTest('symlink')
        (self.tmpdir / 'site-packages2').mkdir()
        (self.tmpdir / 'scripts2').mkdir()

        # Called by Installer._auto_user() :
        script1 = ("#!{python}\n"
                   "import sysconfig\n"
                   "print(True)\n"   # site.ENABLE_USER_SITE
                   "print({purelib!r})"  # sysconfig.get_path('purelib')
                  ).format(python=sys.executable,
                           purelib=str(self.tmpdir / 'site-packages2'))

        # Called by Installer._get_dirs() :
        script2 = ("#!{python}\n"
                   "import json, sys\n"
                   "json.dump({{'purelib': {purelib!r}, 'scripts': {scripts!r}, 'data': {data!r} }}, "
                   "sys.stdout)"
                  ).format(python=sys.executable,
                           purelib=str(self.tmpdir / 'site-packages2'),
                           scripts=str(self.tmpdir / 'scripts2'),
                           data=str(self.tmpdir / 'data'),
                  )

        with MockCommand('mock_python', content=script1):
            ins = Installer.from_ini_path(samples_dir / 'package1' / 'pyproject.toml', python='mock_python',
                      symlink=True)
        with MockCommand('mock_python', content=script2):
            ins.install()

        assert_islink(self.tmpdir / 'site-packages2' / 'package1',
                      to=samples_dir / 'package1' / 'package1')
        assert_isfile(self.tmpdir / 'scripts2' / 'pkg_script')
        with (self.tmpdir / 'scripts2' / 'pkg_script').open() as f:
            assert f.readline().strip() == "#!mock_python"

    def test_install_requires(self):
        ins = Installer.from_ini_path(samples_dir / 'requires-requests.toml',
                        user=False, python='mock_python')

        with MockCommand('mock_python') as mockpy:
            ins.install_requirements()
        calls = mockpy.get_calls()
        assert len(calls) == 1
        assert calls[0]['argv'][1:5] == ['-m', 'pip', 'install', '-r']

    @skipIf(not core_samples_dir.is_dir(), "Missing flit_core samples")
    def test_install_reqs_my_python_if_needed_pep621(self):
        ins = Installer.from_ini_path(
            core_samples_dir / 'pep621_nodynamic' / 'pyproject.toml',
            deps='none',
        )

        # This shouldn't try to get version & docstring from the module
        ins.install_reqs_my_python_if_needed()

    def test_extras_error(self):
        with pytest.raises(DependencyError):
            Installer.from_ini_path(samples_dir / 'requires-requests.toml',
                            user=False, deps='none', extras='dev')

    @skipIf(not core_samples_dir.is_dir(), "Missing flit_core samples")
    def test_install_data_dir(self):
        Installer.from_ini_path(
            core_samples_dir / 'with_data_dir' / 'pyproject.toml',
        ).install_directly()
        assert_isfile(self.tmpdir / 'site-packages' / 'module1.py')
        assert_isfile(self.tmpdir / 'data' / 'share' / 'man' / 'man1' / 'foo.1')

    @skipIf(not core_samples_dir.is_dir(), "Missing flit_core samples")
    def test_symlink_data_dir(self):
        if os.name == 'nt':
            raise SkipTest("symlink")
        Installer.from_ini_path(
            core_samples_dir / 'with_data_dir' / 'pyproject.toml', symlink=True
        ).install_directly()
        assert_isfile(self.tmpdir / 'site-packages' / 'module1.py')
        assert_islink(
            self.tmpdir / 'data' / 'share' / 'man' / 'man1' / 'foo.1',
            to=core_samples_dir / 'with_data_dir' / 'data' / 'share' / 'man' / 'man1' / 'foo.1'
        )

@pytest.mark.parametrize(('deps', 'extras', 'installed'), [
    ('none', [], set()),
    ('develop', [], {'pytest ;', 'toml ;'}),
    ('production', [], {'toml ;'}),
    ('all', [], {'toml ;', 'pytest ;', 'requests ;'}),
])
def test_install_requires_extra(deps, extras, installed):
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(samples_dir / 'extras' / 'pyproject.toml', python='mock_python',
                        user=False, deps=deps, extras=extras)

        cmd = MockCommand('mock_python')
        get_reqs = (
            f"#!{sys.executable}\n"
            "import sys\n"
            f"with open({cmd.recording_file!r}, 'wb') as w, open(sys.argv[-1], 'rb') as r:\n"
            "    w.write(r.read())"
        )
        cmd.content = get_reqs

        with cmd as mock_py:
            ins.install_requirements()
        with open(mock_py.recording_file) as f:
            str_deps = f.read()
        deps = str_deps.split('\n') if str_deps else []

        assert set(deps) == installed
    finally:
        it.tearDown()


# A project with base dependencies, a dotted 'build.tools' extra group
# (published with the normalised name 'build-tools') and another group.
extras_aliases_dir = samples_dir / 'extras-aliases'

# Requirements of each group, in the pip requirements-file form produced by
# _requires_dist_to_pip_requirement(). A requirement with an environment marker
# keeps a double space before the ';' (the source spacing plus the space added
# by the requirements-file conversion).
base_reqs = {
    'toml ;',
    "docutils  ; python_version >= '3.7'",
}
build_tools_reqs = {
    'wheel ;',
    "setuptools  ; python_version >= '3.8'",
    "setuptools  ; sys_platform == 'win32'",
}
test_reqs = {'pytest ;'}


def _capture_pip_requirements(installer):
    """Run install_requirements() without network access.

    The mock Python command copies the temporary requirements file which flit
    passes to 'pip install -r' into the recording file, so its contents can be
    inspected afterwards.
    """
    cmd = MockCommand('mock_python')
    cmd.content = (
        f"#!{sys.executable}\n"
        "import sys\n"
        f"with open({cmd.recording_file!r}, 'wb') as w, open(sys.argv[-1], 'rb') as r:\n"
        "    w.write(r.read())"
    )
    with cmd as mock_py:
        installer.install_requirements()
    with open(mock_py.recording_file) as f:
        contents = f.read()
    return contents.split('\n') if contents else []


@pytest.mark.parametrize(('extras', 'expected_extra_reqs'), [
    # Every equivalent spelling of the group selects the configured 'build.tools'
    (('Build_Tools',), build_tools_reqs),
    (('build-tools',), build_tools_reqs),
    (('build.tools',), build_tools_reqs),
    # Several equivalent spellings in one command expand the group only once
    (('Build_Tools', 'build.tools', 'BUILD-TOOLS'), build_tools_reqs),
    (('test', 'TEST', 'Test'), test_reqs),
    # An equivalent spelling alongside a different, separately configured group
    (('BUILD-TOOLS', 'test'), build_tools_reqs | test_reqs),
])
def test_install_extra_name_normalisation(extras, expected_extra_reqs):
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            extras_aliases_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='production', extras=extras,
        )
        reqs = _capture_pip_requirements(ins)

        # Base dependencies are always kept with the production install config
        assert set(reqs) == base_reqs | expected_extra_reqs
        # The group is expanded exactly once, even with repeated aliases
        assert len(reqs) == len(set(reqs))
        for req in expected_extra_reqs:
            assert reqs.count(req) == 1
    finally:
        it.tearDown()


def test_install_extra_all_includes_every_group():
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            extras_aliases_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='production', extras=('all',),
        )
        reqs = _capture_pip_requirements(ins)
        assert set(reqs) == base_reqs | build_tools_reqs | test_reqs
    finally:
        it.tearDown()


def test_install_extra_deps_all_default():
    # The default --deps=all selects every optional dependency group
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            extras_aliases_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='all',
        )
        reqs = _capture_pip_requirements(ins)
        assert set(reqs) == base_reqs | build_tools_reqs | test_reqs
    finally:
        it.tearDown()


def test_install_no_extras_keeps_only_base_dependencies():
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            extras_aliases_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='production',
        )
        reqs = _capture_pip_requirements(ins)
        assert set(reqs) == base_reqs
    finally:
        it.tearDown()


def test_install_deps_none_writes_no_requirements_file():
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            extras_aliases_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='none',
        )
        with MockCommand('mock_python') as mock_py:
            ins.install_requirements()
        # pip must not have been called at all with deps=none
        assert mock_py.get_calls() == []
    finally:
        it.tearDown()


def test_install_dependency_markers_not_merged_by_package_name():
    # The two setuptools requirements differ only by environment marker. They
    # must both survive: merging on the package name alone would lose a marker.
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            extras_aliases_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='production', extras=('build-tools',),
        )
        reqs = _capture_pip_requirements(ins)
        assert "setuptools  ; python_version >= '3.8'" in reqs
        assert "setuptools  ; sys_platform == 'win32'" in reqs
    finally:
        it.tearDown()


def test_install_unknown_extra_does_not_add_requirements():
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            extras_aliases_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='production', extras=('nonexistent',),
        )
        reqs = _capture_pip_requirements(ins)
        # Only the base requirements remain; the unknown extra is ignored
        assert set(reqs) == base_reqs
    finally:
        it.tearDown()


def test_install_all_group_dependencies_kept_with_everything():
    # A project which happens to define a group called 'all': its requirements
    # must be kept when all optional dependencies are selected.
    all_group_dir = samples_dir / 'extras-all-group'
    it = InstallTests()
    try:
        it.setUp()
        ins = Installer.from_ini_path(
            all_group_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='all',
        )
        reqs = _capture_pip_requirements(ins)
        assert set(reqs) == {'toml ;', 'requests ;', 'pytest ;'}

        # And when the group is requested explicitly by name
        ins2 = Installer.from_ini_path(
            all_group_dir / 'pyproject.toml', python='mock_python',
            user=False, deps='production', extras=('all',),
        )
        reqs2 = _capture_pip_requirements(ins2)
        assert set(reqs2) == {'toml ;', 'requests ;', 'pytest ;'}
    finally:
        it.tearDown()

def test_requires_dist_to_pip_requirement():
    rd = 'pathlib2 (>=2.3); python_version == "2.7"'
    assert _requires_dist_to_pip_requirement(rd) == \
        'pathlib2>=2.3 ; python_version == "2.7"'

def test_test_writable_dir_win():
    with tempfile.TemporaryDirectory() as td:
        assert install._test_writable_dir_win(td) is True

        # Ironically, I don't know how to make a non-writable dir on Windows,
        # so although the functionality is for Windows, the test is for Posix
        if os.name != 'posix':
            return

        # Remove write permissions from the directory
        os.chmod(td, 0o444)
        try:
            assert install._test_writable_dir_win(td) is False
        finally:
            os.chmod(td, 0o644)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX executable shebangs')
@pytest.mark.parametrize('dirname', ['plain', 'with space', 'with\ttab', "space and 'quote"])
@pytest.mark.parametrize('path_type', [str, pathlib.Path])
def test_script_with_whitespace_interpreter(tmp_path, dirname, path_type):
    interpreter_dir = tmp_path / dirname
    interpreter_dir.mkdir()
    interpreter = interpreter_dir / 'python'
    interpreter.symlink_to(sys.executable)
    (tmp_path / 'launcher_demo.py').write_text(
        'import json, sys\ndef main():\n    print(json.dumps(sys.argv[1:]))\n'
    )
    installer = Installer.from_ini_path(
        samples_dir / 'package1' / 'pyproject.toml',
        python=path_type(interpreter), user=False, deps='none',
    )
    installer.install_scripts({'launcher-demo': 'launcher_demo:main'}, tmp_path)
    args = ['argument with spaces', "'quoted'", '$literal', '*']
    result = subprocess.check_output(
        [str(tmp_path / 'launcher-demo'), *args],
        env=dict(os.environ, PYTHONPATH=str(tmp_path)),
    )
    assert json.loads(result) == args
