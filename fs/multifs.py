"""Manage several filesystems through a single view.
"""

from __future__ import absolute_import, print_function, unicode_literals

import io
import threading
import typing

from collections import OrderedDict, namedtuple
from operator import itemgetter
from six import text_type

from . import errors
from .base import FS
from .mode import Mode, check_writable
from .opener import open_fs
from .path import abspath, normpath

if typing.TYPE_CHECKING:
    from typing import (
        IO,
        Any,
        BinaryIO,
        Collection,
        Iterator,
        List,
        MutableMapping,
        MutableSet,
        Optional,
        Set,
        Text,
        Tuple,
    )

    from .enums import ResourceType
    from .info import Info, RawInfo
    from .permissions import Permissions
    from .subfs import SubFS

    M = typing.TypeVar("M", bound="MultiFS")


_PrioritizedFS = namedtuple("_PrioritizedFS", ["priority", "fs"])


class _InheritedFile(io.RawIOBase):
    """A binary handle over an inherited, copy-on-write file.

    The real bytes live on a temporary file inside the write layer while
    the handle is open. Only once the handle is closed successfully are
    they published at their final path, so other readers keep seeing the
    lower layer version until the new version is complete.

    """

    def __init__(self, multi_fs, path, temp_path, raw_file, mode):
        # type: (MultiFS, Text, Text, BinaryIO, Text) -> None
        super(_InheritedFile, self).__init__()
        self._multi_fs = multi_fs
        self._path = path
        self._temp_path = temp_path
        self._raw_file = raw_file
        self._mode = Mode(mode)
        self.mode = mode
        self.name = path
        self._aborted = False
        self._closing = False

    def _abort(self):
        # type: () -> None
        self._aborted = True

    def close(self):
        # type: () -> None
        if self.closed:
            return
        try:
            self._closing = True
            self._raw_file.close()
        finally:
            super(_InheritedFile, self).close()
            self._multi_fs._commit_inherited(
                self._path, self._temp_path, commit=not self._aborted
            )

    def readable(self):
        # type: () -> bool
        return self._raw_file.readable()

    def writable(self):
        # type: () -> bool
        return self._raw_file.writable()

    def seekable(self):
        # type: () -> bool
        return self._raw_file.seekable()

    def read(self, size=-1):
        # type: (int) -> bytes
        return self._raw_file.read(size)

    def readall(self):
        # type: () -> bytes
        return self._raw_file.readall()

    def read1(self, size=-1):
        # type: (int) -> bytes
        read1 = getattr(self._raw_file, "read1", None)
        if read1 is None:
            return self._raw_file.read(size)
        return read1(size)

    def readinto(self, byte_array):
        # type: (bytearray) -> int
        return self._raw_file.readinto(byte_array)

    def isatty(self):
        # type: () -> bool
        isatty = getattr(self._raw_file, "isatty", None)
        if isatty is None:
            return False
        return isatty()

    def fileno(self):
        # type: () -> int
        fileno = getattr(self._raw_file, "fileno", None)
        if fileno is None:
            raise io.UnsupportedOperation("fileno")
        return fileno()

    def write(self, data):
        # type: (bytes) -> int
        try:
            if self._mode.appending:
                self._raw_file.seek(0, io.SEEK_END)
            return self._raw_file.write(data)
        except Exception:
            self._abort()
            raise

    def seek(self, offset, whence=io.SEEK_SET):
        # type: (int, int) -> int
        return self._raw_file.seek(offset, whence)

    def tell(self):
        # type: () -> int
        return self._raw_file.tell()

    def truncate(self, size=None):
        # type: (Optional[int]) -> int
        try:
            return self._raw_file.truncate(size)
        except Exception:
            self._abort()
            raise

    def flush(self):
        # type: () -> None
        if self.closed or self._closing:
            return
        try:
            self._raw_file.flush()
        except Exception:
            self._abort()
            raise


class MultiFS(FS):
    """A filesystem that delegates to a sequence of other filesystems.

    Operations on the MultiFS will try each 'child' filesystem in order,
    until it succeeds. In effect, creating a filesystem that combines
    the files and dirs of its children.

    """

    _meta = {"virtual": True, "read_only": False, "case_insensitive": False}

    def __init__(self, auto_close=True, inherit=False):
        # type: (bool, bool) -> None
        """Create a new MultiFS.

        Arguments:
            auto_close (bool): If `True` (the default), the child
                filesystems will be closed when `MultiFS` is closed.
            inherit (bool): If `True`, opening an existing lower layer
                file for writing copies it in to the write layer first,
                so the caller can read and modify its original bytes.
                The new version is only published in the write layer once
                the returned file object is closed successfully. Defaults
                to `False`, which keeps the historical behaviour of
                opening the write layer directly.

        """
        super(MultiFS, self).__init__()

        self._auto_close = auto_close
        self.inherit = inherit
        self.write_fs = None  # type: Optional[FS]
        self._write_fs_name = None  # type: Optional[Text]
        self._sort_index = 0
        self._filesystems = {}  # type: MutableMapping[Text, _PrioritizedFS]
        self._fs_sequence = None  # type: Optional[List[Tuple[Text, FS]]]
        self._closed = False
        self._inherit_condition = threading.Condition(threading.RLock())
        self._in_progress = set()  # type: Set[Text]
        self._temp_counter = 0

    def __repr__(self):
        # type: () -> Text
        if self._auto_close:
            return "MultiFS()"
        else:
            return "MultiFS(auto_close=False)"

    def __str__(self):
        # type: () -> Text
        return "<multifs>"

    def add_fs(self, name, fs, write=False, priority=0):
        # type: (Text, FS, bool, int) -> None
        """Add a filesystem to the MultiFS.

        Arguments:
            name (str): A unique name to refer to the filesystem being
                added.
            fs (FS or str): The filesystem (instance or URL) to add.
            write (bool): If this value is True, then the ``fs`` will
                be used as the writeable FS (defaults to False).
            priority (int): An integer that denotes the priority of the
                filesystem being added. Filesystems will be searched in
                descending priority order and then by the reverse order
                they were added. So by default, the most recently added
                filesystem will be looked at first.

        """
        if isinstance(fs, text_type):
            fs = open_fs(fs)

        if not isinstance(fs, FS):
            raise TypeError("fs argument should be an FS object or FS URL")

        self._filesystems[name] = _PrioritizedFS(
            priority=(priority, self._sort_index), fs=fs
        )
        self._sort_index += 1
        self._resort()

        if write:
            self.write_fs = fs
            self._write_fs_name = name

    def get_fs(self, name):
        # type: (Text) -> FS
        """Get a filesystem from its name.

        Arguments:
            name (str): The name of a filesystem previously added.

        Returns:
            FS: the filesystem added as ``name`` previously.

        Raises:
            KeyError: If no filesystem with given ``name`` could be found.

        """
        return self._filesystems[name].fs

    def _resort(self):
        # type: () -> None
        """Force `iterate_fs` to re-sort on next reference."""
        self._fs_sequence = None

    def iterate_fs(self):
        # type: () -> Iterator[Tuple[Text, FS]]
        """Get iterator that returns (name, fs) in priority order."""
        if self._fs_sequence is None:
            self._fs_sequence = [
                (name, fs)
                for name, (_order, fs) in sorted(
                    self._filesystems.items(), key=itemgetter(1), reverse=True
                )
            ]
        return iter(self._fs_sequence)

    def _delegate(self, path):
        # type: (Text) -> Optional[FS]
        """Get a filesystem which has a given path."""
        for _name, fs in self.iterate_fs():
            if fs.exists(path):
                return fs
        return None

    def _delegate_required(self, path):
        # type: (Text) -> FS
        """Check that there is a filesystem with the given ``path``."""
        fs = self._delegate(path)
        if fs is None:
            raise errors.ResourceNotFound(path)
        return fs

    def _writable_required(self, path):
        # type: (Text) -> FS
        """Check that ``path`` is writeable."""
        if self.write_fs is None:
            raise errors.ResourceReadOnly(path)
        return self.write_fs

    def which(self, path, mode="r"):
        # type: (Text, Text) -> Tuple[Optional[Text], Optional[FS]]
        """Get a tuple of (name, fs) that the given path would map to.

        Arguments:
            path (str): A path on the filesystem.
            mode (str): An `io.open` mode.

        """
        if check_writable(mode):
            return self._write_fs_name, self.write_fs
        for name, fs in self.iterate_fs():
            if fs.exists(path):
                return name, fs
        return None, None

    def close(self):
        # type: () -> None
        self._closed = True
        if self._auto_close:
            try:
                for _order, fs in self._filesystems.values():
                    fs.close()
            finally:
                self._filesystems.clear()
                self._resort()

    def getinfo(self, path, namespaces=None):
        # type: (Text, Optional[Collection[Text]]) -> Info
        self.check()
        namespaces = namespaces or ()
        fs = self._delegate(path)
        if fs is None:
            raise errors.ResourceNotFound(path)
        _path = abspath(normpath(path))
        info = fs.getinfo(_path, namespaces=namespaces)
        return info

    def listdir(self, path):
        # type: (Text) -> List[Text]
        self.check()
        directory = []
        exists = False
        for _name, _fs in self.iterate_fs():
            try:
                directory.extend(_fs.listdir(path))
            except errors.ResourceNotFound:
                pass
            else:
                exists = True
        if not exists:
            raise errors.ResourceNotFound(path)
        directory = list(OrderedDict.fromkeys(directory))
        return directory

    def makedir(
        self,  # type: M
        path,  # type: Text
        permissions=None,  # type: Optional[Permissions]
        recreate=False,  # type: bool
    ):
        # type: (...) -> SubFS[FS]
        self.check()
        write_fs = self._writable_required(path)
        return write_fs.makedir(path, permissions=permissions, recreate=recreate)

    def openbin(self, path, mode="r", buffering=-1, **options):
        # type: (Text, Text, int, **Any) -> BinaryIO
        self.check()
        _mode = Mode(mode)
        _mode.validate_bin()
        if not check_writable(mode):
            _fs = self._delegate_required(path)
            return _fs.openbin(path, mode=mode, buffering=buffering, **options)

        write_fs = self._writable_required(path)
        _path = abspath(normpath(path))

        if not self.inherit:
            return write_fs.openbin(
                _path, mode=mode, buffering=buffering, **options
            )

        with self._inherit_condition:
            while _path in self._in_progress:
                self._inherit_condition.wait()

            source_fs = self._delegate(_path)

            if write_fs.exists(_path):
                return write_fs.openbin(
                    _path, mode=mode, buffering=buffering, **options
                )

            if _mode.exclusive and source_fs is not None:
                raise errors.FileExists(_path)

            if source_fs is None:
                if not _mode.create:
                    raise errors.ResourceNotFound(_path)
                write_fs.makedirs(
                    normpath(self._parent_path(_path)), recreate=True
                )
                return write_fs.openbin(
                    _path, mode=mode, buffering=buffering, **options
                )

            if source_fs.isdir(_path):
                raise errors.FileExpected(_path)

            self._in_progress.add(_path)

        temp_path = self._make_temp_path(_path)
        try:
            write_fs.makedirs(self._parent_path(_path), recreate=True)
            if _mode.truncate:
                raw_file = write_fs.openbin(
                    temp_path, mode="w+b", buffering=buffering, **options
                )
            else:
                with source_fs.openbin(_path) as read_file:
                    write_fs.upload(temp_path, read_file)
                raw_file = write_fs.openbin(
                    temp_path,
                    mode="r+b",
                    buffering=buffering,
                    **options
                )
        except Exception:
            self._release_inherited(_path, temp_path)
            raise

        return _InheritedFile(self, _path, temp_path, raw_file, mode)

    def _parent_path(self, path):
        # type: (Text) -> Text
        if path in ("", "/"):
            return "/"
        parent = path.rsplit("/", 1)[0]
        return parent or "/"

    def _make_temp_path(self, path):
        # type: (Text) -> Text
        self._temp_counter += 1
        parent = self._parent_path(path)
        prefix = "/" if parent == "/" else parent + "/"
        return "{}multifs-inherit-{}-{}".format(
            prefix, path.rsplit("/", 1)[-1], self._temp_counter
        )

    def _release_inherited(self, path, temp_path):
        # type: (Text, Text) -> None
        with self._inherit_condition:
            self._in_progress.discard(path)
            self._inherit_condition.notify_all()
        if self.write_fs is not None and self.write_fs.exists(temp_path):
            self.write_fs.remove(temp_path)

    def _commit_inherited(self, path, temp_path, commit):
        # type: (Text, Text, bool) -> None
        write_fs = self.write_fs
        try:
            if commit and write_fs is not None:
                write_fs.move(temp_path, path, overwrite=True)
            elif write_fs is not None and write_fs.exists(temp_path):
                write_fs.remove(temp_path)
        except BaseException:
            if write_fs is not None and write_fs.exists(temp_path):
                write_fs.remove(temp_path)
            raise
        finally:
            with self._inherit_condition:
                self._in_progress.discard(path)
                self._inherit_condition.notify_all()

    def remove(self, path):
        # type: (Text) -> None
        self.check()
        fs = self._delegate_required(path)
        return fs.remove(path)

    def removedir(self, path):
        # type: (Text) -> None
        self.check()
        fs = self._delegate_required(path)
        return fs.removedir(path)

    def scandir(
        self,
        path,  # type: Text
        namespaces=None,  # type: Optional[Collection[Text]]
        page=None,  # type: Optional[Tuple[int, int]]
    ):
        # type: (...) -> Iterator[Info]
        self.check()
        seen = set()  # type: MutableSet[Text]
        exists = False
        for _name, fs in self.iterate_fs():
            try:
                for info in fs.scandir(path, namespaces=namespaces, page=page):
                    if info.name not in seen:
                        yield info
                        seen.add(info.name)
                exists = True
            except errors.ResourceNotFound:
                pass

        if not exists:
            raise errors.ResourceNotFound(path)

    def readbytes(self, path):
        # type: (Text) -> bytes
        self.check()
        fs = self._delegate(path)
        if fs is None:
            raise errors.ResourceNotFound(path)
        return fs.readbytes(path)

    def download(self, path, file, chunk_size=None, **options):
        # type: (Text, BinaryIO, Optional[int], **Any) -> None
        fs = self._delegate_required(path)
        return fs.download(path, file, chunk_size=chunk_size, **options)

    def readtext(self, path, encoding=None, errors=None, newline=""):
        # type: (Text, Optional[Text], Optional[Text], Text) -> Text
        self.check()
        fs = self._delegate_required(path)
        return fs.readtext(path, encoding=encoding, errors=errors, newline=newline)

    def getsize(self, path):
        # type: (Text) -> int
        self.check()
        fs = self._delegate_required(path)
        return fs.getsize(path)

    def getsyspath(self, path):
        # type: (Text) -> Text
        self.check()
        fs = self._delegate_required(path)
        return fs.getsyspath(path)

    def gettype(self, path):
        # type: (Text) -> ResourceType
        self.check()
        fs = self._delegate_required(path)
        return fs.gettype(path)

    def geturl(self, path, purpose="download"):
        # type: (Text, Text) -> Text
        self.check()
        fs = self._delegate_required(path)
        return fs.geturl(path, purpose=purpose)

    def hassyspath(self, path):
        # type: (Text) -> bool
        self.check()
        fs = self._delegate(path)
        return fs is not None and fs.hassyspath(path)

    def hasurl(self, path, purpose="download"):
        # type: (Text, Text) -> bool
        self.check()
        fs = self._delegate(path)
        return fs is not None and fs.hasurl(path, purpose=purpose)

    def isdir(self, path):
        # type: (Text) -> bool
        self.check()
        fs = self._delegate(path)
        return fs is not None and fs.isdir(path)

    def isfile(self, path):
        # type: (Text) -> bool
        self.check()
        fs = self._delegate(path)
        return fs is not None and fs.isfile(path)

    def setinfo(self, path, info):
        # type:(Text, RawInfo) -> None
        self.check()
        write_fs = self._writable_required(path)
        return write_fs.setinfo(path, info)

    def validatepath(self, path):
        # type: (Text) -> Text
        self.check()
        if self.write_fs is not None:
            self.write_fs.validatepath(path)
        else:
            super(MultiFS, self).validatepath(path)
        path = abspath(normpath(path))
        return path

    def makedirs(
        self,
        path,  # type: Text
        permissions=None,  # type: Optional[Permissions]
        recreate=False,  # type: bool
    ):
        # type: (...) -> SubFS[FS]
        self.check()
        write_fs = self._writable_required(path)
        return write_fs.makedirs(path, permissions=permissions, recreate=recreate)

    def upload(self, path, file, chunk_size=None, **options):
        # type: (Text, BinaryIO, Optional[int], **Any) -> None
        self._writable_required(path).upload(
            path, file, chunk_size=chunk_size, **options
        )

    def writebytes(self, path, contents):
        # type: (Text, bytes) -> None
        self._writable_required(path).writebytes(path, contents)

    def writetext(
        self,
        path,  # type: Text
        contents,  # type: Text
        encoding="utf-8",  # type: Text
        errors=None,  # type: Optional[Text]
        newline="",  # type: Text
    ):
        # type: (...) -> None
        write_fs = self._writable_required(path)
        return write_fs.writetext(
            path, contents, encoding=encoding, errors=errors, newline=newline
        )
