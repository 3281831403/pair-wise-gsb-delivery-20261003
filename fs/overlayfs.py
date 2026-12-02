"""A read-only filesystem overlaid with a writable one.

An :class:`OverlayFS` presents a single, unified *view* of two other
filesystems: a *lower* filesystem which is never modified, and an
*upper* (writable) filesystem which absorbs every write. Files and
directories that exist on the lower filesystem are visible through the
view until they are deleted, at which point a *whiteout* marker is
recorded for that specific mount. The marker hides the lower resource
from every kind of query (existence checks, reads, directory scans and
metadata lookups) without physically removing anything from the lower
filesystem, so other views of the same lower data keep working
unchanged.

The whiteout markers are kept in a private namespace that is never
exposed through the filesystem interface, meaning the upper filesystem
remains an ordinary, usable filesystem and the query side never needs
to know how markers are laid out on disk.
"""

from __future__ import absolute_import, print_function, unicode_literals

import hashlib
import typing

from . import errors
from .base import FS
from .memoryfs import MemoryFS
from .mode import check_writable
from .path import abspath, normpath, recursepath

if typing.TYPE_CHECKING:
    from typing import (
        Any,
        BinaryIO,
        Collection,
        Iterator,
        List,
        MutableSet,
        Optional,
        Text,
        Tuple,
    )

    from .info import Info, RawInfo
    from .permissions import Permissions
    from .subfs import SubFS

    O = typing.TypeVar("O", bound="OverlayFS")


class OverlayFS(FS):
    """Combine a read-only filesystem with a writable layer.

    Reads are served from the *upper* filesystem first and fall back to
    the *lower* filesystem, while writes always target the upper
    filesystem. Removing a resource drops a whiteout marker so that the
    lower copy becomes invisible to this view without being physically
    deleted.
    """

    _meta = {
        "case_insensitive": False,
        "invalid_path_chars": "\0",
        "network": False,
        "read_only": False,
        "thread_safe": True,
        "unicode_paths": True,
        "virtual": True,
    }

    def __init__(self, lower_fs, upper_fs, auto_close=True):
        # type: (FS, FS, bool) -> None
        """Create a new overlay filesystem.

        Arguments:
            lower_fs (FS): The read-only *lower* filesystem. It is never
                modified by the overlay; lower files are only hidden via
                whiteout markers.
            upper_fs (FS): The writable *upper* filesystem. Every write,
                as well as the whiteout markers used to express deletions,
                lands here.
            auto_close (bool): If `True` (the default), both wrapped
                filesystems are closed when the overlay is closed.
        """
        super(OverlayFS, self).__init__()
        if not isinstance(lower_fs, FS) or not isinstance(upper_fs, FS):
            raise TypeError("lower_fs and upper_fs must be FS objects")
        self.lower_fs = lower_fs
        self.upper_fs = upper_fs
        self.auto_close = auto_close
        # Whiteout markers live in their own filesystem so they can never
        # collide with real upper entries and never leak into listings.
        self._whiteout_fs = MemoryFS()

    def __repr__(self):
        # type: () -> Text
        return "OverlayFS({!r}, {!r}, auto_close={!r})".format(
            self.lower_fs, self.upper_fs, self.auto_close
        )

    def __str__(self):
        # type: () -> Text
        return "<overlayfs>"

    # ---------------------------------------------------------------- #
    # Whiteout helpers                                                 #
    # ---------------------------------------------------------------- #

    def _is_whiteout(self, path):
        # type: (Text) -> bool
        """Check whether ``path`` has been deleted in this view."""
        return self._whiteout_fs.exists(self._whiteout_key(path))

    def _add_whiteout(self, path):
        # type: (Text) -> None
        """Record that ``path`` must stay invisible in this view."""
        self._whiteout_fs.makedirs("/__whiteouts__", recreate=True)
        self._whiteout_fs.touch(self._whiteout_key(path))

    def _remove_whiteout(self, path):
        # type: (Text) -> None
        """Drop a whiteout when a resource is brought back to life."""
        key = self._whiteout_key(path)
        if self._whiteout_fs.exists(key):
            self._whiteout_fs.remove(key)

    @staticmethod
    def _whiteout_key(path):
        # type: (Text) -> Text
        """Map a view path to a flat, collision-free marker filename.

        Whiteouts are stored as flat files in a single private directory
        rather than as a mirrored tree, so a marker on a directory can
        never be confused with the parent directory needed to store
        markers beneath it.
        """
        normalized = abspath(normpath(path))
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return "/__whiteouts__/" + digest

    def _resolve_optional(self, path):
        # type: (Text) -> Optional[FS]
        """Return the FS backing ``path``, or `None` if it is invisible."""
        if self._is_whiteout(path):
            return None
        if self.upper_fs.exists(path):
            return self.upper_fs
        if self.lower_fs.exists(path):
            return self.lower_fs
        return None

    def _resolve(self, path):
        # type: (Text) -> FS
        """Return the filesystem that currently backs ``path``."""
        delegate_fs = self._resolve_optional(path)
        if delegate_fs is None:
            raise errors.ResourceNotFound(path)
        return delegate_fs

    # ---------------------------------------------------------------- #
    # Lifecycle                                                        #
    # ---------------------------------------------------------------- #

    def close(self):
        # type: () -> None
        if not self._closed:
            self._whiteout_fs.close()
            if self.auto_close:
                try:
                    self.upper_fs.close()
                finally:
                    self.lower_fs.close()
        super(OverlayFS, self).close()

    def validatepath(self, path):
        # type: (Text) -> Text
        self.check()
        self.upper_fs.validatepath(path)
        return abspath(normpath(path))

    # ---------------------------------------------------------------- #
    # Required methods                                                 #
    # ---------------------------------------------------------------- #

    def getinfo(self, path, namespaces=None):
        # type: (Text, Optional[Collection[Text]]) -> Info
        self.check()
        namespaces = namespaces or ()
        _path = abspath(normpath(path))
        delegate_fs = self._resolve_optional(_path)
        if delegate_fs is None:
            raise errors.ResourceNotFound(path)
        return delegate_fs.getinfo(_path, namespaces=namespaces)

    def listdir(self, path):
        # type: (Text) -> List[Text]
        self.check()
        _path = abspath(normpath(path))

        if self._is_whiteout(_path):
            raise errors.ResourceNotFound(path)

        names = set()  # type: MutableSet[Text]
        directory_exists = False

        if self.upper_fs.exists(_path):
            directory_exists = True
            names.update(self.upper_fs.listdir(_path))
        if self.lower_fs.exists(_path):
            directory_exists = True
            names.update(self.lower_fs.listdir(_path))

        if not directory_exists:
            raise errors.ResourceNotFound(path)

        visible = [
            name
            for name in names
            if not self._is_whiteout(abspath(normpath(_path + "/" + name)))
        ]
        return sorted(visible)

    def scandir(
        self,
        path,  # type: Text
        namespaces=None,  # type: Optional[Collection[Text]]
        page=None,  # type: Optional[Tuple[int, int]]
    ):
        # type: (...) -> Iterator[Info]
        self.check()
        namespaces = namespaces or ()
        _path = abspath(normpath(path))
        names = self.listdir(_path)
        if page is not None:
            start, end = page
            names = names[start:end]
        for name in names:
            child_path = abspath(normpath(_path + "/" + name))
            yield self.getinfo(child_path, namespaces=namespaces)

    def makedir(
        self,  # type: O
        path,  # type: Text
        permissions=None,  # type: Optional[Permissions]
        recreate=False,  # type: bool
    ):
        # type: (...) -> SubFS[O]
        self.check()
        _path = abspath(normpath(path))

        if _path == "/":
            if not recreate:
                raise errors.DirectoryExists(path)
            return self.opendir("/")

        existing = self._resolve_optional(_path)
        if existing is not None:
            if not recreate:
                raise errors.DirectoryExists(path)
            if not existing.isdir(_path):
                raise errors.DirectoryExpected(path)
            return self.opendir(_path)

        parent_path = abspath(normpath(_path + "/.."))
        parent = self._resolve_optional(parent_path)
        if parent is None:
            raise errors.ResourceNotFound(path)
        if not parent.isdir(parent_path):
            raise errors.DirectoryExpected(path)

        # Re-creating a whiteouted directory makes a fresh, empty upper
        # directory; whiteouted descendants stay hidden until re-added.
        self._remove_whiteout(_path)
        self.upper_fs.makedir(_path, permissions=permissions, recreate=True)
        return self.opendir(_path)

    def makedirs(
        self,  # type: O
        path,  # type: Text
        permissions=None,  # type: Optional[Permissions]
        recreate=False,  # type: bool
    ):
        # type: (...) -> SubFS[O]
        self.check()
        _path = abspath(normpath(path))
        with self._lock:
            target_existed = self._resolve_optional(_path) is not None
            for dir_path in recursepath(_path):
                if dir_path == "/":
                    continue
                self.makedir(
                    dir_path, permissions=permissions, recreate=True
                )
            if target_existed and not recreate:
                raise errors.DirectoryExists(path)
            return self.opendir(_path)

    def openbin(self, path, mode="r", buffering=-1, **options):
        # type: (Text, Text, int, **Any) -> BinaryIO
        self.check()
        _path = abspath(normpath(path))

        if check_writable(mode):
            parent_path = abspath(normpath(_path + "/.."))
            parent = self._resolve_optional(parent_path)
            if parent is None:
                raise errors.ResourceNotFound(path)
            if not parent.isdir(parent_path):
                raise errors.DirectoryExpected(path)
            # Re-creating a whiteouted file clears the marker so the new
            # upper copy becomes visible again.
            self._remove_whiteout(_path)
            return self.upper_fs.openbin(
                _path, mode=mode, buffering=buffering, **options
            )

        delegate_fs = self._resolve(_path)
        return delegate_fs.openbin(
            _path, mode=mode, buffering=buffering, **options
        )

    def remove(self, path):
        # type: (Text) -> None
        self.check()
        _path = abspath(normpath(path))

        if self._is_whiteout(_path):
            raise errors.ResourceNotFound(path)

        if self.upper_fs.exists(_path):
            if self.upper_fs.isdir(_path):
                raise errors.FileExpected(path)
            # Physical removal must succeed before the deletion becomes
            # visible to the view; never record a whiteout ahead of it.
            self.upper_fs.remove(_path)
            if self.lower_fs.exists(_path):
                self._add_whiteout(_path)
            return

        if self.lower_fs.exists(_path):
            if self.lower_fs.isdir(_path):
                raise errors.FileExpected(path)
            self._add_whiteout(_path)
            return

        raise errors.ResourceNotFound(path)

    def removedir(self, path):
        # type: (Text) -> None
        self.check()
        _path = abspath(normpath(path))
        if _path == "/":
            raise errors.RemoveRootError()

        if self._is_whiteout(_path):
            raise errors.ResourceNotFound(path)

        delegate_fs = self._resolve_optional(_path)
        if delegate_fs is None:
            raise errors.ResourceNotFound(path)
        if not delegate_fs.isdir(_path):
            raise errors.DirectoryExpected(path)

        # Empty according to the merged, whiteout-aware view.
        if self.listdir(_path):
            raise errors.DirectoryNotEmpty(path)

        if self.upper_fs.exists(_path):
            if self.upper_fs.listdir(_path):
                raise errors.DirectoryNotEmpty(path)
            self.upper_fs.removedir(_path)
        if self.lower_fs.exists(_path):
            self._add_whiteout(_path)

    def removetree(self, dir_path):
        # type: (Text) -> None
        self.check()
        _path = abspath(normpath(dir_path))

        if _path == "/":
            # Match the standard FS contract: clear the view but keep root.
            for name in list(self.listdir("/")):
                child_path = "/" + name
                if self.getinfo(child_path).is_dir:
                    self.removetree(child_path)
                else:
                    self.remove(child_path)
            return

        if self._is_whiteout(_path):
            raise errors.ResourceNotFound(dir_path)

        delegate_fs = self._resolve_optional(_path)
        if delegate_fs is None:
            raise errors.ResourceNotFound(dir_path)
        if not self.getinfo(_path).is_dir:
            raise errors.DirectoryExpected(dir_path)

        # Remove visible children recursively. Lower-only branches that
        # never appear in the view are covered by the directory whiteout.
        for name in list(self.listdir(_path)):
            child_path = abspath(normpath(_path + "/" + name))
            if self.getinfo(child_path).is_dir:
                self.removetree(child_path)
            else:
                self.remove(child_path)

        if self.upper_fs.exists(_path):
            self.upper_fs.removetree(_path)
        if self.lower_fs.exists(_path):
            self._add_whiteout(_path)

    def setinfo(self, path, info):
        # type: (Text, RawInfo) -> None
        self.check()
        _path = abspath(normpath(path))
        if self._is_whiteout(_path):
            raise errors.ResourceNotFound(path)
        if self.upper_fs.exists(_path):
            self.upper_fs.setinfo(_path, info)
            return
        if self.lower_fs.exists(_path):
            # The lower layer must not be mutated; copy the resource up so
            # the metadata change is recorded on the writable layer.
            self._copy_up(_path)
            self.upper_fs.setinfo(_path, info)
            return
        raise errors.ResourceNotFound(path)

    # ---------------------------------------------------------------- #
    # Capability probes                                                #
    # ---------------------------------------------------------------- #

    def getsyspath(self, path):
        # type: (Text) -> Text
        self.check()
        _path = abspath(normpath(path))
        if self._resolve_optional(_path) is None:
            raise errors.ResourceNotFound(path)
        raise errors.NoSysPath(path=path)

    def hassyspath(self, path):
        # type: (Text) -> bool
        self.check()
        return False

    def geturl(self, path, purpose="download"):
        # type: (Text, Text) -> Text
        self.check()
        _path = abspath(normpath(path))
        if self._resolve_optional(_path) is None:
            raise errors.ResourceNotFound(path)
        raise errors.NoURL(path, purpose)

    def hasurl(self, path, purpose="download"):
        # type: (Text, Text) -> bool
        self.check()
        return False

    def islink(self, path):
        # type: (Text) -> bool
        self.check()
        _path = abspath(normpath(path))
        self._resolve(_path)
        return False

    # ---------------------------------------------------------------- #
    # Helpers                                                          #
    # ---------------------------------------------------------------- #

    def _copy_up(self, path):
        # type: (Text) -> None
        """Duplicate a lower-only resource onto the upper layer."""
        if self.upper_fs.exists(path):
            return
        if self.lower_fs.isdir(path):
            self.upper_fs.makedir(path, recreate=True)
        else:
            parent = abspath(normpath(path + "/.."))
            if parent != "/":
                self.upper_fs.makedirs(parent, recreate=True)
            with self.lower_fs.openbin(path, "rb") as read_file:
                self.upper_fs.upload(path, read_file)
