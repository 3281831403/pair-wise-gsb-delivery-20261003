from __future__ import unicode_literals

import unittest

from fs import errors
from fs.memoryfs import MemoryFS
from fs.overlayfs import OverlayFS
from fs.test import FSTestCases


class TestOverlayFS(FSTestCases, unittest.TestCase):
    """Standard FS conformance for an overlay of two MemoryFS layers."""

    def make_fs(self):
        lower_fs = MemoryFS()
        upper_fs = MemoryFS()
        return OverlayFS(lower_fs, upper_fs, auto_close=False)

    def destroy_fs(self, fs):
        fs.close()


class TestOverlayWhiteouts(unittest.TestCase):
    """Behaviour specific to whiteout / per-mount deletion semantics."""

    def setUp(self):
        self.lower_fs = MemoryFS()
        self.upper_fs = MemoryFS()
        self.view = OverlayFS(
            self.lower_fs, self.upper_fs, auto_close=False
        )

    def tearDown(self):
        self.view.close()

    def test_file_whiteout_hides_lower_copy_everywhere(self):
        self.lower_fs.makedirs("cache")
        self.lower_fs.writebytes("cache/old", b"old")
        self.upper_fs.makedirs("cache")
        self.upper_fs.writebytes("cache/index", b"latest")

        self.assertEqual(
            sorted(self.view.listdir("cache")), ["index", "old"]
        )
        self.assertEqual(self.view.readbytes("cache/index"), b"latest")

        self.view.remove("cache/index")

        # Existence, reads, scans and metadata all agree it is invisible.
        self.assertFalse(self.view.exists("cache/index"))
        self.assertFalse(self.view.isfile("cache/index"))
        self.assertNotIn("index", self.view.listdir("cache"))
        self.assertEqual(
            [info.name for info in self.view.scandir("cache")], ["old"]
        )
        with self.assertRaises(errors.ResourceNotFound):
            self.view.readbytes("cache/index")
        with self.assertRaises(errors.ResourceNotFound):
            self.view.getinfo("cache/index")

    def test_recreate_whiteouted_file_shows_only_new_content(self):
        self.lower_fs.makedirs("cache")
        self.lower_fs.writebytes("cache/old", b"old")
        self.upper_fs.makedirs("cache")
        self.upper_fs.writebytes("cache/index", b"latest")

        self.view.remove("cache/index")
        self.view.writebytes("cache/index", b"new")

        self.assertEqual(
            sorted(self.view.listdir("cache")), ["index", "old"]
        )
        self.assertEqual(self.view.readbytes("cache/index"), b"new")
        self.assertTrue(self.view.isfile("cache/index"))

    def test_lower_layer_is_never_modified(self):
        self.lower_fs.makedirs("cache")
        self.lower_fs.writebytes("cache/old", b"old")
        self.upper_fs.makedirs("cache")
        self.upper_fs.writebytes("cache/index", b"latest")

        self.view.remove("cache/index")
        self.view.writebytes("cache/index", b"new")

        # The lower filesystem keeps its original data untouched.
        self.assertEqual(self.lower_fs.readbytes("cache/old"), b"old")
        self.assertFalse(self.lower_fs.exists("cache/index"))
        # The upper filesystem remains an ordinary, directly usable FS.
        self.assertEqual(self.upper_fs.readbytes("cache/index"), b"new")

    def test_lower_only_file_delete_leaves_physical_copy(self):
        self.lower_fs.writebytes("only-lower", b"data")

        self.view.remove("only-lower")
        self.assertFalse(self.view.exists("only-lower"))
        with self.assertRaises(errors.ResourceNotFound):
            self.view.readbytes("only-lower")

        # Physically, the lower file is still there for other views.
        self.assertEqual(self.lower_fs.readbytes("only-lower"), b"data")

        another_view = OverlayFS(
            self.lower_fs, MemoryFS(), auto_close=False
        )
        try:
            self.assertTrue(another_view.exists("only-lower"))
            self.assertEqual(
                another_view.readbytes("only-lower"), b"data"
            )
        finally:
            another_view.close()

    def test_directory_whiteout_hides_entire_subtree(self):
        self.lower_fs.makedirs("dir/sub")
        self.lower_fs.writebytes("dir/a", b"a")
        self.lower_fs.writebytes("dir/sub/b", b"b")

        self.view.removetree("dir")

        self.assertFalse(self.view.exists("dir"))
        self.assertFalse(self.view.exists("dir/a"))
        self.assertFalse(self.view.exists("dir/sub/b"))
        with self.assertRaises(errors.ResourceNotFound):
            self.view.listdir("dir")

        # The lower subtree itself remains fully intact.
        self.assertTrue(self.lower_fs.exists("dir/sub/b"))
        self.assertEqual(self.lower_fs.readbytes("dir/sub/b"), b"b")

    def test_recreate_directory_does_not_revive_old_descendants(self):
        self.lower_fs.makedirs("dir/sub")
        self.lower_fs.writebytes("dir/a", b"a")
        self.lower_fs.writebytes("dir/sub/b", b"b")

        self.view.removetree("dir")
        self.view.makedirs("dir")

        # A fresh empty directory: old lower descendants stay hidden.
        self.assertTrue(self.view.isdir("dir"))
        self.assertEqual(self.view.listdir("dir"), [])
        self.assertFalse(self.view.exists("dir/a"))
        self.assertFalse(self.view.exists("dir/sub"))

        # Re-adding a descendant works without resurrecting its siblings.
        self.view.makedirs("dir/sub")
        self.view.writebytes("dir/sub/c", b"c")
        self.assertEqual(self.view.listdir("dir"), ["sub"])
        self.assertEqual(self.view.listdir("dir/sub"), ["c"])
        self.assertFalse(self.view.exists("dir/sub/b"))
        self.assertEqual(self.view.readbytes("dir/sub/c"), b"c")

    def test_whiteouts_are_per_mount(self):
        self.lower_fs.writebytes("shared", b"lower")

        first_view = OverlayFS(
            self.lower_fs, MemoryFS(), auto_close=False
        )
        second_view = OverlayFS(
            self.lower_fs, MemoryFS(), auto_close=False
        )
        try:
            first_view.remove("shared")
            self.assertFalse(first_view.exists("shared"))
            # The second, independent mount is completely unaffected.
            self.assertTrue(second_view.exists("shared"))
            self.assertEqual(second_view.readbytes("shared"), b"lower")
        finally:
            first_view.close()
            second_view.close()

    def test_markers_never_leak_into_the_upper_filesystem(self):
        self.lower_fs.writebytes("a", b"a")
        self.view.remove("a")

        # The upper FS must not expose any marker namespace or files.
        self.assertEqual(self.upper_fs.listdir("/"), [])

    def test_failed_upper_remove_does_not_announce_deletion(self):
        class RemoveFails(MemoryFS):
            def remove(self, path):
                raise errors.OperationFailed(path)

        failing_upper = RemoveFails()
        failing_upper.writebytes("index", b"upper")
        lower = MemoryFS()
        lower.writebytes("index", b"lower")
        local_view = OverlayFS(lower, failing_upper, auto_close=False)

        with self.assertRaises(errors.OperationFailed):
            local_view.remove("index")

        # Nothing was whiteouted, so the upper file stays visible.
        self.assertTrue(local_view.exists("index"))
        self.assertEqual(local_view.readbytes("index"), b"upper")
        local_view.close()

    def test_remove_missing_resource_raises(self):
        with self.assertRaises(errors.ResourceNotFound):
            self.view.remove("ghost")
        with self.assertRaises(errors.ResourceNotFound):
            self.view.removedir("ghost-dir")

    def test_removetree_root_handles_files_and_dirs(self):
        self.lower_fs.writebytes("top-file", b"f")
        self.lower_fs.makedirs("top-dir/sub")
        self.lower_fs.writebytes("top-dir/a", b"a")

        self.view.removetree("/")

        self.assertTrue(self.view.isdir("/"))
        self.assertEqual(self.view.listdir("/"), [])
        self.assertFalse(self.view.exists("top-file"))
        self.assertFalse(self.view.exists("top-dir"))
        # Lower data survives for other mounts.
        self.assertTrue(self.lower_fs.exists("top-dir/sub"))
        self.assertEqual(self.lower_fs.readbytes("top-file"), b"f")

    def test_removetree_on_file_raises_directory_expected(self):
        self.lower_fs.writebytes("plain-file", b"f")
        with self.assertRaises(errors.DirectoryExpected):
            self.view.removetree("plain-file")


if __name__ == "__main__":
    unittest.main()
