"""flit build - build both wheel and sdist"""

from contextlib import contextmanager
import errno
import logging
import os
from pathlib import Path
import shutil
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys

from .config import read_flit_config, ConfigError
from .sdist import SdistBuilder
from .wheel import make_wheel_in

log = logging.getLogger(__name__)

ALL_FORMATS = {'wheel', 'sdist'}

@contextmanager
def unpacked_tarball(path):
    tf = tarfile.open(str(path))
    with TemporaryDirectory() as tmpdir:
        # Py >=3.12: restrict advanced tar features which sdists shouldn't use
        kw = {'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}
        tf.extractall(tmpdir, **kw)
        files = os.listdir(tmpdir)
        assert len(files) == 1, files
        yield os.path.join(tmpdir, files[0])

@contextmanager
def staging_dir():
    """A directory outside the project to build artifacts in before publishing
    them into dist/.

    Building here rather than straight into dist/ means a failure part-way
    through (e.g. while writing the wheel) leaves any existing artifacts in
    dist/ untouched. It also keeps partial output out of the source tree, so it
    can't be picked up by the sdist's VCS file listing.
    """
    with TemporaryDirectory(prefix='flit-build-') as tmpdir:
        yield Path(tmpdir)

def _publish_into_dist(staged_files, dist_dir: Path):
    """Move finished artifacts from the staging dir into dist/.

    Existing files with the same names are replaced. Every artifact is first
    put under a temporary name inside dist/ and only then renamed into place,
    so dist/ never holds a partially written file, and a failure moving one
    artifact does not leave the set half updated before the others are tried.
    """
    tmp_paths = []
    try:
        for src in staged_files:
            tmp_target = dist_dir / f'.{src.name}.tmp'
            try:
                os.replace(str(src), str(tmp_target))
            except OSError as e:
                # EXDEV: the staging dir is on another filesystem, so rename
                # can't cross into dist/. Copy across instead.
                if e.errno != errno.EXDEV:
                    raise
                shutil.copy2(str(src), str(tmp_target))
            tmp_paths.append(tmp_target)

        final_paths = []
        for tmp_target, src in zip(tmp_paths, staged_files):
            target = dist_dir / src.name
            os.replace(str(tmp_target), str(target))
            final_paths.append(target)
        return final_paths
    finally:
        for tmp_target in tmp_paths:
            if tmp_target.exists():
                tmp_target.unlink()

def main(ini_file: Path, formats=None, use_vcs=True):
    """Build wheel and sdist"""
    if not formats:
        formats = ALL_FORMATS
    elif not formats.issubset(ALL_FORMATS):
        raise ValueError(f"Unknown package formats: {formats - ALL_FORMATS}")

    sdist_info = wheel_info = None
    dist_dir = ini_file.parent / 'dist'
    dist_dir.mkdir(parents=True, exist_ok=True)

    try:
        # Load the config file to make sure it gets validated
        read_flit_config(ini_file)

        if 'wheel' in formats and 'sdist' in formats:
            # Build both formats in a staging directory first, then move them
            # into dist/ together. If anything fails (e.g. writing the wheel),
            # dist/ is left exactly as it was, so a previously built wheel and
            # sdist pair stays consistent instead of being half-replaced.
            with staging_dir() as tmpdist:
                sb = SdistBuilder.from_ini_path(ini_file, use_vcs=use_vcs)
                staged_sdist = sb.build(tmpdist)
                sdist_info = SimpleNamespace(builder=sb, file=staged_sdist)

                # Build the wheel from the unpacked sdist. This helps ensure
                # that the sdist contains all the necessary files.
                with unpacked_tarball(staged_sdist) as tmpdir:
                    log.debug('Building wheel from unpacked sdist %s', tmpdir)
                    tmp_ini_file = Path(tmpdir, ini_file.name)
                    staged_wheel = make_wheel_in(tmp_ini_file, tmpdist)
                wheel_info = SimpleNamespace(
                    builder=staged_wheel.builder, file=staged_wheel.file
                )

                # Both artifacts exist: swap them into dist/.
                dist_sdist, dist_wheel = _publish_into_dist(
                    [staged_sdist, staged_wheel.file], dist_dir
                )
                sdist_info.file = dist_sdist
                wheel_info.file = dist_wheel
        elif 'sdist' in formats:
            sb = SdistBuilder.from_ini_path(ini_file, use_vcs=use_vcs)
            sdist_file = sb.build(dist_dir)
            sdist_info = SimpleNamespace(builder=sb, file=sdist_file)
        elif 'wheel' in formats:
            wheel_info = make_wheel_in(ini_file, dist_dir)
    except ConfigError as e:
        sys.exit(f'Config error: {e}')

    return SimpleNamespace(wheel=wheel_info, sdist=sdist_info)
