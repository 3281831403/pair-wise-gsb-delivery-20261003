"""Sandbox workaround: dirs created with mode=0o700 become inaccessible here."""

import os


_orig_mkdir = os.mkdir
_orig_makedirs = os.makedirs


def _mkdir(path, mode=0o777, *, dir_fd=None):
    if dir_fd is not None:
        return _orig_mkdir(path, dir_fd=dir_fd)
    return _orig_mkdir(path)


def _makedirs(name, mode=0o777, exist_ok=False):
    return _orig_makedirs(name, exist_ok=exist_ok)


os.mkdir = _mkdir
os.makedirs = _makedirs
