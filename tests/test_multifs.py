from __future__ import unicode_literals

import unittest

from fs import errors
from fs.memoryfs import MemoryFS
from fs.multifs import MultiFS
from fs.test import FSTestCases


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

    def _make_layered_docs(self):
        upper = MemoryFS()
        lower = MemoryFS()
        upper.makedirs("docs")
        lower.makedirs("docs")
        upper.touch("docs/a")
        upper.touch("docs/b")
        lower.touch("docs/b")
        lower.touch("docs/c")
        multi_fs = MultiFS(auto_close=False)
        multi_fs.add_fs("lower", lower)
        multi_fs.add_fs("upper", upper)
        return multi_fs, upper, lower

    def test_scandir_merged_order(self):
        multi_fs, _upper, _lower = self._make_layered_docs()
        self.assertEqual(
            [info.name for info in multi_fs.scandir("docs")],
            ["a", "b", "c"],
        )

    def test_scandir_paging_on_merged_view(self):
        multi_fs, _upper, _lower = self._make_layered_docs()
        pages = [
            [info.name for info in multi_fs.scandir("docs", page=page)]
            for page in ((0, 1), (1, 2), (2, 3))
        ]
        self.assertEqual(pages, [["a"], ["b"], ["c"]])
        # Pages never exceed the requested interval, and cover everything.
        self.assertEqual(
            [info.name for info in multi_fs.scandir("docs", page=(0, 2))],
            ["a", "b"],
        )
        self.assertEqual(
            [info.name for info in multi_fs.scandir("docs", page=(3, 5))],
            [],
        )

    def test_scandir_page_start_stable_with_duplicates(self):
        multi_fs, _upper, _lower = self._make_layered_docs()
        # The duplicate ``b`` in the lower layer must not shift offsets.
        self.assertEqual(
            [info.name for info in multi_fs.scandir("docs", page=(2, 3))],
            ["c"],
        )

    def test_scandir_metadata_from_visible_layer(self):
        multi_fs, upper, lower = self._make_layered_docs()
        upper.writebytes("docs/b", b"upper")
        lower.writebytes("docs/b", b"lower-layer")
        entries = {
            entry.name: entry
            for entry in multi_fs.scandir("docs", namespaces=["details"])
        }
        self.assertEqual(entries["b"].size, len(b"upper"))
        self.assertEqual(multi_fs.which("docs/b")[0], "upper")

    def test_scandir_empty_vs_missing_vs_file(self):
        multi_fs, upper, _lower = self._make_layered_docs()
        upper.makedirs("empty")
        # An existing, visible but empty directory yields an empty page.
        self.assertEqual(list(multi_fs.scandir("empty", page=(0, 5))), [])
        # A path present in no layer is ResourceNotFound.
        with self.assertRaises(errors.ResourceNotFound):
            list(multi_fs.scandir("does_not_exist", page=(0, 5)))
        # A path occupied by a plain file is DirectoryExpected, distinct
        # from both the empty and the missing cases.
        upper.touch("afile")
        with self.assertRaises(errors.DirectoryExpected):
            list(multi_fs.scandir("afile", page=(0, 5)))

    def test_scandir_shadowed_directory(self):
        multi_fs, upper, lower = self._make_layered_docs()
        # Replace the upper ``docs`` directory with a plain file.
        upper.remove("docs/a")
        upper.remove("docs/b")
        upper.removedir("docs")
        upper.touch("docs")

        self.assertEqual(multi_fs.which("docs")[0], "upper")
        self.assertFalse(multi_fs.getinfo("docs").is_dir)
        # The lower layer's docs/c is no longer reachable through the view.
        with self.assertRaises(errors.DirectoryExpected):
            list(multi_fs.scandir("docs"))
        with self.assertRaises(errors.DirectoryExpected):
            list(multi_fs.scandir("docs", page=(0, 1)))

    def test_mount_generation(self):
        multi_fs, _upper, _lower = self._make_layered_docs()
        generation = multi_fs.mount_generation
        # Reading pages must not move the generation token.
        list(multi_fs.scandir("docs", page=(0, 1)))
        list(multi_fs.scandir("docs", page=(1, 2)))
        self.assertEqual(multi_fs.mount_generation, generation)
        # Re-ordering / adding a layer invalidates previously paged views.
        multi_fs.add_fs("another", MemoryFS())
        self.assertNotEqual(multi_fs.mount_generation, generation)
