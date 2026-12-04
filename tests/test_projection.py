import io
import unittest

from zipp import FastLookup, Path, Projection
from zipp.compat.overlay import zipfile


class ProjectionTestCase(unittest.TestCase):
    def setUp(self):
        self.buffer = io.BytesIO()
        self.archive = zipfile.ZipFile(self.buffer, "w")
        self.archive.writestr("a/first", b"one")
        self.addCleanup(self._close_archive)

    def _close_archive(self):
        if self.archive.fp is not None:
            self.archive.close()

    def test_path_uses_independent_projection_without_mutating_source(self):
        view = Path(self.archive)

        self.assertIsInstance(view.root, Projection)
        self.assertIs(view.root.source, self.archive)
        self.assertIs(type(self.archive), zipfile.ZipFile)
        self.assertEqual(self.archive.namelist(), ["a/first"])
        self.assertEqual([child.at for child in view.iterdir()], ["a/"])
        self.assertTrue((view / "a").is_dir())
        self.assertEqual((view / "a" / "first").read_bytes(), b"one")

    def test_appends_are_visible_to_source_and_projection(self):
        view = Path(self.archive)
        self.assertEqual([child.at for child in view.iterdir()], ["a/"])

        member = self.archive.open("a/first")
        self.addCleanup(member.close)

        self.archive.writestr("b/second", b"two")

        self.assertFalse(member.closed)
        self.assertEqual(member.read(), b"one")
        self.assertFalse(member.closed)

        self.assertEqual(
            self.archive.namelist(),
            ["a/first", "b/second"],
        )
        self.assertEqual(
            [child.at for child in view.iterdir()],
            ["a/", "b/"],
        )
        self.assertTrue((view / "b").is_dir())
        self.assertEqual((view / "b" / "second").read_bytes(), b"two")
        self.assertEqual((view / "a" / "first").read_bytes(), b"one")

    def test_cached_projection_refreshes_implied_parents(self):
        view = Path(self.archive)
        list(view.iterdir())

        projection = view.root
        old_revision = projection._revision
        old_names = projection._names

        self.archive.writestr("b/second", b"two")

        projection._refresh()
        self.assertNotEqual(projection._revision, old_revision)
        self.assertIsNot(projection._names, old_names)
        self.assertEqual(
            [child.at for child in view.iterdir()],
            ["a/", "b/"],
        )

    def test_source_close_reports_closed_for_new_borrowed_read(self):
        view = Path(self.archive)
        self.archive.close()

        self.assertIsNone(self.archive.fp)
        self.assertTrue(view.root.closed)
        with self.assertRaisesRegex(ValueError, "already closed"):
            (view / "a" / "first").read_bytes()

    def test_separate_projections_over_same_source_compare_equal(self):
        first = Path(self.archive)
        second = Path(self.archive)

        self.assertIsNot(first.root, second.root)
        self.assertEqual(first, second)
        self.assertEqual(hash(first), hash(second))

    def test_fast_lookup_make_keeps_same_special_object(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as writer:
            writer.writestr("a/first", b"one")

        source = zipfile.ZipFile(buffer)
        self.addCleanup(source.close)

        special = FastLookup.make(source)

        self.assertIs(special, source)
        self.assertIsInstance(source, FastLookup)
        self.assertEqual(special.namelist(), ["a/first", "a/"])

    def test_fast_lookup_cache_refreshes_after_append(self):
        archive = FastLookup(io.BytesIO(), "w")
        self.addCleanup(archive.close)

        archive.writestr("a/first", b"one")
        self.assertEqual(archive.namelist(), ["a/first", "a/"])

        archive.writestr("b/second", b"two")
        self.assertEqual(
            archive.namelist(),
            ["a/first", "b/second", "a/", "b/"],
        )


if __name__ == "__main__":
    unittest.main()
