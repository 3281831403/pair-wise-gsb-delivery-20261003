from __future__ import unicode_literals

import io
import threading
import unittest

from fs import errors
from fs.memoryfs import MemoryFS
from fs.multifs import MultiFS
from fs.test import FSTestCases


class _FaultyWriteFS(MemoryFS):
    """A write layer whose first *failures* write calls raise."""

    def __init__(self, failures):
        super(_FaultyWriteFS, self).__init__()
        self._failures = failures

    def openbin(self, path, mode="r", buffering=-1, **options):
        raw_file = super(_FaultyWriteFS, self).openbin(
            path, mode=mode, buffering=buffering, **options
        )
        if "w" not in mode and "a" not in mode and "+" not in mode:
            return raw_file

        class _FaultyFile(io.RawIOBase):
            def __init__(self, inner):
                self._inner = inner

            def readable(self):
                return self._inner.readable()

            def writable(self):
                return self._inner.writable()

            def seekable(self):
                return self._inner.seekable()

            def read(self, size=-1):
                return self._inner.read(size)

            def readinto(self, byte_array):
                return self._inner.readinto(byte_array)

            def seek(self, offset, whence=io.SEEK_SET):
                return self._inner.seek(offset, whence)

            def tell(self):
                return self._inner.tell()

            def write(self, data):
                if self._outer._failures > 0:
                    self._outer._failures -= 1
                    raise IOError("simulated write failure")
                return self._inner.write(data)

            def flush(self):
                return self._inner.flush()

            def close(self):
                self._inner.close()

        faulty = _FaultyFile(raw_file)
        faulty._outer = self
        return faulty


class TestMultiFS(FSTestCases, unittest.TestCase):
    """Test OSFS implementation."""

    def setUp(self):
        fs = MultiFS()
        mem_fs = MemoryFS()
        fs.add_fs("mem", mem_fs, write=True)
        self.fs = fs
        self.mem_fs = mem_fs

    def make_fs(self):
        fs = MultiFS()
        mem_fs = MemoryFS()
        fs.add_fs("mem", mem_fs, write=True)
        return fs

    def test_get_fs(self):
        self.assertIs(self.fs.get_fs("mem"), self.mem_fs)

    def test_which(self):
        self.fs.writebytes("foo", b"bar")
        self.assertEqual(self.fs.which("foo"), ("mem", self.mem_fs))
        self.assertEqual(self.fs.which("bar", "w"), ("mem", self.mem_fs))
        self.assertEqual(self.fs.which("baz"), (None, None))

    def test_auto_close(self):
        """Test MultiFS auto close is working"""
        multi_fs = MultiFS()
        m1 = MemoryFS()
        m2 = MemoryFS()
        multi_fs.add_fs("m1", m1)
        multi_fs.add_fs("m2", m2)
        self.assertFalse(m1.isclosed())
        self.assertFalse(m2.isclosed())
        multi_fs.close()
        self.assertTrue(m1.isclosed())
        self.assertTrue(m2.isclosed())

    def test_no_auto_close(self):
        """Test MultiFS auto close can be disabled"""
        multi_fs = MultiFS(auto_close=False)
        self.assertEqual(repr(multi_fs), "MultiFS(auto_close=False)")
        m1 = MemoryFS()
        m2 = MemoryFS()
        multi_fs.add_fs("m1", m1)
        multi_fs.add_fs("m2", m2)
        self.assertFalse(m1.isclosed())
        self.assertFalse(m2.isclosed())
        multi_fs.close()
        self.assertFalse(m1.isclosed())
        self.assertFalse(m2.isclosed())

    def test_opener(self):
        """Test use of FS URLs."""
        multi_fs = MultiFS()
        with self.assertRaises(TypeError):
            multi_fs.add_fs("foo", 5)
        multi_fs.add_fs("f1", "mem://")
        multi_fs.add_fs("f2", "temp://")
        self.assertIsInstance(multi_fs.get_fs("f1"), MemoryFS)

    def test_priority(self):
        """Test priority order is working"""
        m1 = MemoryFS()
        m2 = MemoryFS()
        m3 = MemoryFS()
        m1.writebytes("name", b"m1")
        m2.writebytes("name", b"m2")
        m3.writebytes("name", b"m3")
        multi_fs = MultiFS(auto_close=False)
        multi_fs.add_fs("m1", m1)
        multi_fs.add_fs("m2", m2)
        multi_fs.add_fs("m3", m3)
        self.assertEqual(multi_fs.readbytes("name"), b"m3")

        m1 = MemoryFS()
        m2 = MemoryFS()
        m3 = MemoryFS()
        m1.writebytes("name", b"m1")
        m2.writebytes("name", b"m2")
        m3.writebytes("name", b"m3")
        multi_fs = MultiFS(auto_close=False)
        multi_fs.add_fs("m1", m1)
        multi_fs.add_fs("m2", m2, priority=10)
        multi_fs.add_fs("m3", m3)
        self.assertEqual(multi_fs.readbytes("name"), b"m2")

        m1 = MemoryFS()
        m2 = MemoryFS()
        m3 = MemoryFS()
        m1.writebytes("name", b"m1")
        m2.writebytes("name", b"m2")
        m3.writebytes("name", b"m3")
        multi_fs = MultiFS(auto_close=False)
        multi_fs.add_fs("m1", m1)
        multi_fs.add_fs("m2", m2, priority=10)
        multi_fs.add_fs("m3", m3, priority=10)
        self.assertEqual(multi_fs.readbytes("name"), b"m3")

        m1 = MemoryFS()
        m2 = MemoryFS()
        m3 = MemoryFS()
        m1.writebytes("name", b"m1")
        m2.writebytes("name", b"m2")
        m3.writebytes("name", b"m3")
        multi_fs = MultiFS(auto_close=False)
        multi_fs.add_fs("m1", m1, priority=11)
        multi_fs.add_fs("m2", m2, priority=10)
        multi_fs.add_fs("m3", m3, priority=10)
        self.assertEqual(multi_fs.readbytes("name"), b"m1")

    def test_no_writable(self):
        fs = MultiFS()
        with self.assertRaises(errors.ResourceReadOnly):
            fs.writebytes("foo", b"bar")

    def test_validate_path(self):
        self.fs.write_fs = None
        self.fs.validatepath("foo")

    def test_listdir_duplicates(self):
        m1 = MemoryFS()
        m2 = MemoryFS()
        m1.touch("foo")
        m2.touch("foo")
        multi_fs = MultiFS()
        multi_fs.add_fs("m1", m1)
        multi_fs.add_fs("m2", m2)
        self.assertEqual(multi_fs.listdir("/"), ["foo"])


class TestMultiFSInherit(unittest.TestCase):
    """Tests for the opt-in inherited modification contract."""

    def setUp(self):
        self.lower = MemoryFS()
        self.upper = MemoryFS()
        self.fs = MultiFS(inherit=True)
        self.fs.add_fs("lower", self.lower)
        self.fs.add_fs("upper", self.upper, write=True)

    def test_disabled_by_default_keeps_legacy_behaviour(self):
        lower = MemoryFS()
        lower.writebytes("report", b"AB")
        multi_fs = MultiFS()
        multi_fs.add_fs("lower", lower)
        multi_fs.add_fs("upper", MemoryFS(), write=True)
        self.assertFalse(multi_fs.inherit)
        with self.assertRaises(errors.ResourceNotFound):
            multi_fs.openbin("report", "r+b")
        with multi_fs.openbin("report", "ab") as handle:
            handle.write(b"C")
        self.assertEqual(multi_fs.readbytes("report"), b"C")
        self.assertEqual(lower.readbytes("report"), b"AB")

    def test_append_reads_original_bytes(self):
        self.lower.writebytes("report", b"AB")
        with self.fs.openbin("report", "a+b") as handle:
            handle.seek(0)
            self.assertEqual(handle.read(1), b"A")
            handle.write(b"C")
        self.assertEqual(self.fs.readbytes("report"), b"ABC")
        self.assertEqual(self.lower.readbytes("report"), b"AB")
        self.assertEqual(self.upper.readbytes("report"), b"ABC")

    def test_rplus_opens_existing_lower_file(self):
        self.lower.writebytes("report", b"AB")
        with self.fs.openbin("report", "r+b") as handle:
            self.assertEqual(handle.read(), b"AB")
            handle.seek(1)
            handle.write(b"C")
        self.assertEqual(self.fs.readbytes("report"), b"AC")
        self.assertEqual(self.lower.readbytes("report"), b"AB")

    def test_failed_write_keeps_lower_version(self):
        self.lower.writebytes("report", b"AB")
        upper = _FaultyWriteFS(failures=1)
        multi_fs = MultiFS(inherit=True)
        multi_fs.add_fs("lower", self.lower)
        multi_fs.add_fs("upper", upper, write=True)

        with self.assertRaises(IOError):
            handle = multi_fs.openbin("report", "r+b")
            self.assertEqual(handle.read(1), b"A")
            handle.write(b"C")
            handle.close()

        self.assertEqual(multi_fs.readbytes("report"), b"AB")
        self.assertEqual(self.lower.readbytes("report"), b"AB")
        self.assertFalse(upper.exists("report"))
        self.assertEqual(upper.listdir("/"), [])

        with multi_fs.openbin("report", "r+b") as handle:
            self.assertEqual(handle.read(1), b"A")
            handle.seek(0, io.SEEK_END)
            handle.write(b"C")
        self.assertEqual(multi_fs.readbytes("report"), b"ABC")
        self.assertEqual(self.lower.readbytes("report"), b"AB")
        self.assertEqual(upper.readbytes("report"), b"ABC")

    def test_reader_sees_old_version_until_close(self):
        self.lower.writebytes("report", b"AB")
        handle = self.fs.openbin("report", "r+b")
        self.assertFalse(self.upper.exists("report"))
        handle.seek(0, io.SEEK_END)
        handle.write(b"ZZ")
        self.assertEqual(self.fs.readbytes("report"), b"AB")
        handle.close()
        self.assertEqual(self.fs.readbytes("report"), b"ABZZ")

    def test_write_layer_file_is_not_recopied(self):
        self.lower.writebytes("report", b"LOWER")
        self.upper.writebytes("report", b"UPPER")
        with self.fs.openbin("report", "r+b") as handle:
            self.assertEqual(handle.read(), b"UPPER")
            handle.seek(0, io.SEEK_END)
            handle.write(b"!")
        self.assertEqual(self.fs.readbytes("report"), b"UPPER!")
        self.assertEqual(self.lower.readbytes("report"), b"LOWER")

    def test_exclusive_creation_meaning_preserved(self):
        self.lower.writebytes("report", b"AB")
        with self.assertRaises(errors.FileExists):
            self.fs.openbin("report", "xb")
        with self.fs.openbin("fresh", "xb") as handle:
            handle.write(b"new")
        self.assertEqual(self.fs.readbytes("fresh"), b"new")

    def test_truncation_meaning_preserved(self):
        self.lower.writebytes("report", b"OLD")
        with self.fs.openbin("report", "wb") as handle:
            handle.write(b"NEW")
        self.assertEqual(self.fs.readbytes("report"), b"NEW")
        self.assertEqual(self.lower.readbytes("report"), b"OLD")

    def test_read_missing_still_not_found(self):
        with self.assertRaises(errors.ResourceNotFound):
            self.fs.openbin("missing", "rb")
        with self.assertRaises(errors.ResourceNotFound):
            self.fs.openbin("missing", "r+b")

    def test_directory_open_for_writing_is_file_expected(self):
        self.lower.makedir("adir")
        with self.assertRaises(errors.FileExpected):
            self.fs.openbin("adir", "ab")

    def test_no_write_fs_is_read_only(self):
        multi_fs = MultiFS(inherit=True)
        multi_fs.add_fs("lower", self.lower)
        self.lower.writebytes("report", b"AB")
        with self.assertRaises(errors.ResourceReadOnly):
            multi_fs.openbin("report", "ab")

    def test_text_mode_inherits_and_preserves_errors(self):
        self.lower.writetext("report", "hello", encoding="utf-8")
        with self.fs.open("report", "a+", encoding="utf-8") as handle:
            self.assertIsInstance(handle, io.TextIOBase)
            self.assertEqual(handle.read(), "hello")
            handle.write(" world")
        self.assertEqual(self.fs.readtext("report"), "hello world")
        self.assertEqual(self.lower.readtext("report"), "hello")

    def test_nested_parent_dirs_created_in_write_layer(self):
        self.lower.makedirs("deep/nested", recreate=True)
        self.lower.writebytes("deep/nested/file.bin", b"AB")
        with self.fs.openbin("deep/nested/file.bin", "ab") as handle:
            handle.write(b"C")
        self.assertEqual(
            self.fs.readbytes("deep/nested/file.bin"), b"ABC"
        )
        self.assertEqual(
            self.lower.readbytes("deep/nested/file.bin"), b"AB"
        )

    def test_concurrent_modifiers_build_on_committed_version(self):
        self.lower.writebytes("report", b"AB")
        order = []

        def modify(tag, delay):
            with self.fs.openbin("report", "r+b") as handle:
                order.append(("start", tag))
                handle.read()
                threading.Event().wait(delay)
                handle.seek(0, io.SEEK_END)
                handle.write(tag.encode("ascii"))
                order.append(("end", tag))

        first = threading.Thread(target=modify, args=("X", 0.3))
        second = threading.Thread(target=modify, args=("Y", 0.05))
        first.start()
        threading.Event().wait(0.05)
        second.start()
        first.join()
        second.join()

        self.assertEqual(order[0], ("start", "X"))
        self.assertEqual(order[1], ("end", "X"))
        self.assertEqual(order[2], ("start", "Y"))
        self.assertEqual(order[3], ("end", "Y"))
        self.assertEqual(self.fs.readbytes("report"), b"ABXY")
        self.assertEqual(self.lower.readbytes("report"), b"AB")

    def test_failed_commit_cleans_temp_and_releases_slot(self):
        class _FailMoveFS(MemoryFS):
            def move(self, src_path, dst_path, overwrite=False, preserve_time=False):
                raise OSError("simulated commit failure")

        self.lower.writebytes("report", b"AB")
        upper = _FailMoveFS()
        multi_fs = MultiFS(inherit=True)
        multi_fs.add_fs("lower", self.lower)
        multi_fs.add_fs("upper", upper, write=True)

        handle = multi_fs.openbin("report", "r+b")
        handle.write(b"C")
        with self.assertRaises(OSError):
            handle.close()

        self.assertEqual(upper.listdir("/"), [])
        self.assertEqual(multi_fs.readbytes("report"), b"AB")
        with multi_fs.openbin("report", "rb") as handle:
            self.assertEqual(handle.read(), b"AB")

        healthy_upper = MemoryFS()
        healthy = MultiFS(inherit=True)
        healthy.add_fs("lower", self.lower)
        healthy.add_fs("upper", healthy_upper, write=True)
        with healthy.openbin("report", "r+b") as handle:
            self.assertEqual(handle.read(), b"AB")
