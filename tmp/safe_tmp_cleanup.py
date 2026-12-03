"""Pytest plugin: tolerate sandbox permission errors during basetemp cleanup."""

import os
from pathlib import Path

import _pytest.pathlib
import _pytest.tmpdir


def _safe_cleanup_dead_symlinks(root):
    try:
        entries = os.scandir(root)
    except OSError:
        return
    with entries as iterator:
        for entry in iterator:
            try:
                if entry.is_symlink() and not entry.exists():
                    os.unlink(entry.path)
            except OSError:
                continue


_pytest.pathlib.cleanup_dead_symlinks = _safe_cleanup_dead_symlinks
_pytest.tmpdir.cleanup_dead_symlinks = _safe_cleanup_dead_symlinks


def _safe_make_numbered_dir(root, prefix, mode=0o700):
    # The sandbox rejects directory enumeration on folders created via the
    # restricted (0o700) creation path, so use a plain mkdir and avoid the
    # scandir-based numbering/symlink machinery entirely.
    import uuid

    new_path = root / f"{prefix}{uuid.uuid4().hex[:8]}"
    new_path.mkdir(parents=True, exist_ok=False)
    return new_path


_pytest.pathlib.make_numbered_dir = _safe_make_numbered_dir
_pytest.tmpdir.make_numbered_dir = _safe_make_numbered_dir


def pytest_configure(config):
    # Pre-create the basetemp with default permissions. The sandbox rejects
    # directory enumeration on folders created with the restricted 0o700
    # creation flags that pytest normally uses.
    basetemp = config.option.basetemp
    if not basetemp:
        return
    root = Path(str(basetemp))
    root.mkdir(parents=True, exist_ok=True)

    def _getbasetemp(self):
        if self._basetemp is None:
            self._basetemp = root.resolve()
        return self._basetemp

    _pytest.tmpdir.TempPathFactory.getbasetemp = _getbasetemp
