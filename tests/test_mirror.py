from __future__ import unicode_literals

import unittest
from parameterized import parameterized_class

from fs import open_fs
from fs.memoryfs import MemoryFS
from fs.mirror import mirror
from fs.time import epoch_to_datetime


EPOCH = 1600000000.0


class _CoarseMemoryFS(MemoryFS):
    """MemoryFS that only stores whole-second timestamps."""

    def __init__(self):
        super(_CoarseMemoryFS, self).__init__()
        self.writes = 0

    def setinfo(self, path, info):
        if "details" in info:
            details = dict(info["details"])
            for name in ("accessed", "modified", "metadata_changed"):
                if details.get(name) is not None:
                    details[name] = int(details[name])
            info = dict(info)
            info["details"] = details
        return super(_CoarseMemoryFS, self).setinfo(path, info)

    def openbin(self, path, mode="r", buffering=-1, **options):
        if "w" in mode or "a" in mode:
            self.writes += 1
        return super(_CoarseMemoryFS, self).openbin(
            path, mode, buffering, **options
        )


class _CountingMemoryFS(MemoryFS):
    def __init__(self):
        super(_CountingMemoryFS, self).__init__()
        self.data_reads = 0

    def openbin(self, path, mode="r", buffering=-1, **options):
        if "r" in mode:
            self.data_reads += 1
        return super(_CountingMemoryFS, self).openbin(
            path, mode, buffering, **options
        )


class _MutatingReader(object):
    def __init__(self, inner, fs, path):
        self.inner = inner
        self.fs = fs
        self.path = path

    def read(self, size=-1):
        data = self.inner.read(size)
        if not data and not self.fs.changed:
            self.fs.changed = True
            self.fs.writebytes(self.path, b"BB")
            _set_modified(self.fs, self.path, EPOCH + 0.6)
        return data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return self.inner.__exit__(*args)

    def __getattr__(self, name):
        return getattr(self.inner, name)


class _RacingMemoryFS(MemoryFS):
    def __init__(self):
        super(_RacingMemoryFS, self).__init__()
        self.changed = False

    def openbin(self, path, mode="r", buffering=-1, **options):
        read_file = super(_RacingMemoryFS, self).openbin(
            path, mode, buffering, **options
        )
        if "r" in mode:
            return _MutatingReader(read_file, self, path)
        return read_file


def _set_modified(fs, path, modified):
    fs.setinfo(path, {"details": {"modified": modified}})


@parameterized_class(("WORKERS",), [(0,), (1,), (2,), (4,)])
class TestMirror(unittest.TestCase):
    def _contents(self, fs):
        """Extract an FS in to a simple data structure."""
        namespaces = ("details", "metadata_changed", "modified")
        contents = []
        for path, dirs, files in fs.walk():
            for info in dirs:
                _path = info.make_path(path)
                contents.append((_path, "dir", b""))
            for info in files:
                _path = info.make_path(path)
                _bytes = fs.readbytes(_path)
                _info = fs.getinfo(_path, namespaces)
                contents.append(
                    (
                        _path,
                        "file",
                        _bytes,
                        _info.modified,
                        _info.metadata_changed,
                    )
                )
        return sorted(contents)

    def assert_compare_fs(self, fs1, fs2):
        """Assert filesystems and contents are the same."""
        self.assertEqual(self._contents(fs1), self._contents(fs2))

    def test_empty_mirror(self):
        m1 = open_fs("mem://")
        m2 = open_fs("mem://")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_one_file(self):
        m1 = open_fs("mem://")
        m1.writetext("foo", "hello")
        m2 = open_fs("mem://")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_one_file_one_dir(self):
        m1 = open_fs("mem://")
        m1.writetext("foo", "hello")
        m1.makedir("bar")
        m2 = open_fs("mem://")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_delete_replace(self):
        m1 = open_fs("mem://")
        m1.writetext("foo", "hello")
        m1.makedir("bar")
        m2 = open_fs("mem://")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)
        m2.remove("foo")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)
        m2.removedir("bar")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_extra_dir(self):
        m1 = open_fs("mem://")
        m1.writetext("foo", "hello")
        m1.makedir("bar")
        m2 = open_fs("mem://")
        m2.makedir("baz")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_extra_file(self):
        m1 = open_fs("mem://")
        m1.writetext("foo", "hello")
        m1.makedir("bar")
        m2 = open_fs("mem://")
        m2.makedir("baz")
        m2.touch("egg")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_wrong_type(self):
        m1 = open_fs("mem://")
        m1.writetext("foo", "hello")
        m1.makedir("bar")
        m2 = open_fs("mem://")
        m2.makedir("foo")
        m2.touch("bar")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_update(self):
        m1 = open_fs("mem://")
        m1.writetext("foo", "hello")
        m1.makedir("bar")
        m2 = open_fs("mem://")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)
        m2.appendtext("foo", " world!")
        mirror(m1, m2, workers=self.WORKERS, preserve_time=True)
        self.assert_compare_fs(m1, m2)

    def test_mirror_same_second_update_with_coarse_destination(self):
        src_fs = MemoryFS()
        dst_fs = _CoarseMemoryFS()
        src_fs.writebytes("foo", b"AA")
        _set_modified(src_fs, "foo", EPOCH + 0.5)

        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)
        self.assertEqual(dst_fs.readbytes("foo"), b"AA")
        self.assertEqual(dst_fs.writes, 1)

        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)
        self.assertEqual(dst_fs.readbytes("foo"), b"AA")
        self.assertEqual(dst_fs.writes, 1)

        src_fs.writebytes("foo", b"BB")
        _set_modified(src_fs, "foo", EPOCH + 0.6)
        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)
        self.assertEqual(dst_fs.readbytes("foo"), b"BB")
        self.assertEqual(dst_fs.writes, 2)

        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)
        self.assertEqual(dst_fs.readbytes("foo"), b"BB")
        self.assertEqual(dst_fs.writes, 2)

    def test_mirror_exact_time_skips_without_reading_contents(self):
        src_fs = _CountingMemoryFS()
        dst_fs = MemoryFS()
        src_fs.writebytes("foo", b"AA")
        _set_modified(src_fs, "foo", EPOCH + 0.5)

        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)
        src_fs.data_reads = 0
        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)

        self.assertEqual(src_fs.data_reads, 0)

    def test_mirror_reports_ambiguous_destination_changes(self):
        src_fs = MemoryFS()
        dst_fs = _CoarseMemoryFS()
        src_fs.writebytes("foo", b"AA")
        _set_modified(src_fs, "foo", EPOCH + 0.5)
        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)

        dst_fs.writebytes("foo", b"XX")
        _set_modified(dst_fs, "foo", EPOCH + 0.75)
        conflicts = []

        def on_conflict(*args):
            conflicts.append(args)
            return False

        mirror(
            src_fs,
            dst_fs,
            workers=self.WORKERS,
            preserve_time=True,
            on_conflict=on_conflict,
        )
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(dst_fs.readbytes("foo"), b"XX")

        mirror(
            src_fs,
            dst_fs,
            workers=self.WORKERS,
            preserve_time=True,
            on_conflict=lambda *args: True,
        )
        self.assertEqual(dst_fs.readbytes("foo"), b"AA")

    def test_mirror_retries_if_source_changes_during_copy(self):
        src_fs = _RacingMemoryFS()
        dst_fs = MemoryFS()
        src_fs.writebytes("foo", b"AA")
        _set_modified(src_fs, "foo", EPOCH + 0.5)

        mirror(src_fs, dst_fs, workers=self.WORKERS, preserve_time=True)

        self.assertEqual(dst_fs.readbytes("foo"), b"BB")
        self.assertEqual(dst_fs.getmodified("foo"), epoch_to_datetime(EPOCH + 0.6))
