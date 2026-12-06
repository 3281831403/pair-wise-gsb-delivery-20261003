"""
This script tests scanner-observed entry matching via
:meth:`.PathSpec.match_scan_entries`.
"""
from __future__ import annotations

import os
import stat
import tempfile
import unittest
from collections.abc import (
	Iterator)
from pathlib import (
	Path)
from typing import (
	Optional)
from unittest import (
	SkipTest,
	TestCase)

from pathspec import (
	PathSpec)
from pathspec.util import (
	EntryMatch,
	EntryType,
	ScanEntry,
	TreeEntry,
	iter_tree_entries)


def _stat_result(mode: int) -> os.stat_result:
	"""
	Build a minimal stat result for *mode*.
	"""
	return os.stat_result((mode, 0, 0, 1, 0, 0, 0, 0, 0, 0))


REG_MODE = stat.S_IFREG | 0o644
DIR_MODE = stat.S_IFDIR | 0o755
LNK_MODE = stat.S_IFLNK | 0o777


def make_entry(
	path: str,
	*,
	lstat_mode: int = REG_MODE,
	stat_mode: Optional[int] = None,
	name: Optional[str] = None,
) -> TreeEntry:
	"""
	Build a :class:`.TreeEntry` from raw stat modes without touching disk.
	"""
	if name is None:
		name = path.rstrip("/").split("/")[-1]
	lstat = _stat_result(lstat_mode)
	target_stat = _stat_result(stat_mode if stat_mode is not None else lstat_mode)
	return TreeEntry(name, path, lstat, target_stat)


class ScanEntryTypeTest(TestCase):
	"""
	Tests the scan record containers and their validation.
	"""

	def test_01_factory_observations(self):
		entry = make_entry("a")
		self.assertIs(ScanEntry.directory(entry).entry_type, EntryType.directory)
		self.assertIs(ScanEntry.file(entry).entry_type, EntryType.file)
		self.assertIs(ScanEntry.link(entry).entry_type, EntryType.link)
		self.assertIs(ScanEntry.unknown(entry).entry_type, EntryType.unknown)

	def test_02_unknown_carries_error(self):
		entry = make_entry("broken")
		error = FileNotFoundError(2, "no such file")
		scan = ScanEntry.unknown(entry, error)
		self.assertIs(scan.entry, entry)
		self.assertIs(scan.error, error)
		self.assertIsNone(ScanEntry.link(entry).error)

	def test_03_validation(self):
		entry = make_entry("a")
		with self.assertRaises(TypeError):
			ScanEntry("not-an-entry", EntryType.file)  # type: ignore[arg-type]
		with self.assertRaises(TypeError):
			ScanEntry(entry, "file")  # type: ignore[arg-type]
		with self.assertRaises(TypeError):
			ScanEntry(entry, EntryType.unknown, RuntimeError("not-os"))  # type: ignore[arg-type]

	def test_04_equal_path_distinct_records(self):
		# Two scan records for the same lexical path are distinct observations.
		link_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		dir_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=DIR_MODE)
		unfollowed = ScanEntry.link(link_entry)
		confirmed = ScanEntry.directory(dir_entry)
		self.assertEqual(unfollowed.entry.path, confirmed.entry.path)
		self.assertNotEqual(unfollowed, confirmed)
		self.assertEqual(len({unfollowed, confirmed}), 2)

	def test_05_from_tree_entry_uses_cached_stats_only(self):
		link = make_entry("lnk", lstat_mode=LNK_MODE, stat_mode=DIR_MODE)
		self.assertIs(
			ScanEntry.from_tree_entry(link, follow_links=False).entry_type,
			EntryType.link,
		)
		self.assertIs(
			ScanEntry.from_tree_entry(link, follow_links=True).entry_type,
			EntryType.directory,
		)

		regular = make_entry("f", lstat_mode=REG_MODE, stat_mode=REG_MODE)
		self.assertIs(ScanEntry.from_tree_entry(regular).entry_type, EntryType.file)

		# An unfollowed link whose target stat is also a link is unknown when
		# following links.
		raw_link = make_entry("raw", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		self.assertIs(
			ScanEntry.from_tree_entry(raw_link, follow_links=True).entry_type,
			EntryType.unknown,
		)

	def test_06_records_are_immutable(self):
		entry = make_entry("a")
		scan = ScanEntry.file(entry)
		match = EntryMatch.from_scan_entry(scan)
		for obj in (scan, match):
			with self.subTest(obj=type(obj).__name__):
				with self.assertRaises(AttributeError):
					obj.entry_type = EntryType.link  # type: ignore[misc]
				with self.assertRaises(AttributeError):
					del obj.error  # type: ignore[attr-defined]


class MatchScanEntriesTest(TestCase):
	"""
	Tests :meth:`.PathSpec.match_scan_entries`.
	"""

	def setUp(self) -> None:
		self.dir_spec = PathSpec.from_lines("gitignore", ["cache/"])
		self.name_spec = PathSpec.from_lines("gitignore", ["cache"])

	def test_01_directory_rule_uses_observation(self):
		# The same lexical path matches the directory-only rule only when the
		# scanner confirmed a directory target.
		link_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		dir_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=DIR_MODE)

		unfollowed = ScanEntry.link(link_entry)
		confirmed = ScanEntry.directory(dir_entry)

		self.assertEqual(list(self.dir_spec.match_scan_entries([unfollowed])), [])

		matches = list(self.dir_spec.match_scan_entries([confirmed]))
		self.assertEqual(len(matches), 1)
		self.assertIs(matches[0].entry, dir_entry)
		self.assertIs(matches[0].entry_type, EntryType.directory)
		self.assertIsNone(matches[0].error)
		# The original entry's path must remain untouched (no trailing slash).
		self.assertEqual(matches[0].entry.path, "cache")

	def test_02_plain_name_rule_matches_link_observation(self):
		link_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		unfollowed = ScanEntry.link(link_entry)

		matches = list(self.name_spec.match_scan_entries([unfollowed]))
		self.assertEqual(len(matches), 1)
		self.assertIs(matches[0].entry, link_entry)
		self.assertIs(matches[0].entry_type, EntryType.link)

	def test_03_unknown_is_never_a_directory(self):
		entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		error = FileNotFoundError(2, "target unreadable")
		unknown = ScanEntry.unknown(entry, error)

		# Directory-only rule requires a confirmed directory observation.
		self.assertEqual(list(self.dir_spec.match_scan_entries([unknown])), [])

		# A plain name rule still matches the lexical path and reports the error.
		matches = list(self.name_spec.match_scan_entries([unknown]))
		self.assertEqual(len(matches), 1)
		self.assertIs(matches[0].entry_type, EntryType.unknown)
		self.assertIs(matches[0].error, error)

	def test_04_unknown_without_error_state(self):
		# A non-directory, non-file target (e.g. a socket) is unknown but has no
		# error.
		socket_mode = stat.S_IFSOCK | 0o644
		entry = make_entry("sock", lstat_mode=socket_mode, stat_mode=socket_mode)
		scan = ScanEntry.unknown(entry)
		self.assertIs(scan.entry_type, EntryType.unknown)
		self.assertIsNone(scan.error)

	def test_05_result_returns_original_entry_and_basis(self):
		entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=DIR_MODE)
		scan = ScanEntry.directory(entry)
		(result,) = list(self.dir_spec.match_scan_entries([scan]))
		self.assertIsInstance(result, EntryMatch)
		self.assertIs(result.entry, entry)
		self.assertIs(result.entry_type, EntryType.directory)

	def test_06_negate(self):
		entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=DIR_MODE)
		scan = ScanEntry.directory(entry)
		self.assertEqual(list(self.dir_spec.match_scan_entries([scan], negate=True)), [])

		other = make_entry("keep.txt")
		self.assertEqual(
			[m.entry.path for m in self.dir_spec.match_scan_entries(
				[scan, ScanEntry.file(other)], negate=True,
			)],
			["keep.txt"],
		)

	def test_07_invalid_arguments(self):
		with self.assertRaises(TypeError):
			list(self.dir_spec.match_scan_entries("cache"))  # type: ignore[arg-type]
		with self.assertRaises(TypeError):
			list(self.dir_spec.match_scan_entries([make_entry("cache")]))  # type: ignore[list-item]


class ScanSnapshotTest(TestCase):
	"""
	Tests that separate scan batches keep independent point-in-time observations
	for identical lexical paths.
	"""

	def test_01_two_batches_same_path_different_target(self):
		spec = PathSpec.from_lines("gitignore", ["cache/"])

		# First scan: the link was not followed, so the target was never read.
		first_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		first_batch = [ScanEntry.link(first_entry)]

		# Second scan: the link now resolves to a directory.
		second_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=DIR_MODE)
		second_batch = [ScanEntry.directory(second_entry)]

		# First report reflects the original (unfollowed) observation.
		self.assertEqual(list(spec.match_scan_entries(iter(first_batch))), [])

		# Switching to the next batch reflects the confirmed directory target.
		second_matches = list(spec.match_scan_entries(iter(second_batch)))
		self.assertEqual(len(second_matches), 1)
		self.assertIs(second_matches[0].entry, second_entry)
		self.assertIs(second_matches[0].entry_type, EntryType.directory)

	def test_02_first_batch_remaining_records_keep_original_observation(self):
		spec = PathSpec.from_lines("gitignore", ["cache/"])

		# Two distinct records share the lexical path "cache": the first scan did
		# not follow the link, a later scan confirmed a directory target.
		unfollowed_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		confirmed_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=DIR_MODE)

		# The first scan's record keeps its original (unfollowed) type and does not
		# match the directory-only rule.
		first_report = list(spec.match_scan_entries(iter([
			ScanEntry.link(unfollowed_entry),
		])))
		self.assertEqual(first_report, [])

		# Only the later, directory-confirmed record matches.
		second_report = list(spec.match_scan_entries(iter([
			ScanEntry.directory(confirmed_entry),
		])))
		self.assertEqual([m.entry for m in second_report], [confirmed_entry])
		self.assertEqual(
			[m.entry_type for m in second_report],
			[EntryType.directory],
		)

	def test_03_three_states_are_distinguishable(self):
		# Confirmed conclusion, read error, and never-visited target all map to
		# distinct observations for the same lexical path.
		spec = PathSpec.from_lines("gitignore", ["cache"])
		confirmed = ScanEntry.directory(
			make_entry("cache", lstat_mode=LNK_MODE, stat_mode=DIR_MODE),
		)
		error = FileNotFoundError(2, "target gone")
		failed = ScanEntry.unknown(
			make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE),
			error,
		)
		never_visited = ScanEntry.link(
			make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE),
		)

		results = {
			scan.entry_type: list(spec.match_scan_entries([scan]))[0]
			for scan in (confirmed, failed, never_visited)
		}
		self.assertIs(results[EntryType.directory].entry_type, EntryType.directory)
		self.assertIsNone(results[EntryType.directory].error)
		self.assertIs(results[EntryType.unknown].error, error)
		self.assertIs(results[EntryType.link].entry_type, EntryType.link)
		self.assertIsNone(results[EntryType.link].error)

	def test_04_error_does_not_stop_later_matches(self):
		# In one batch, a broken link is reported unknown but later files still
		# match.
		spec = PathSpec.from_lines("gitignore", ["cache", "notes.txt"])

		broken_entry = make_entry("cache", lstat_mode=LNK_MODE, stat_mode=LNK_MODE)
		error = OSError("target read failed")
		broken = ScanEntry.unknown(broken_entry, error)

		file_entry = make_entry("notes.txt")
		notes = ScanEntry.file(file_entry)

		matches = list(spec.match_scan_entries(iter([broken, notes])))
		paths = [m.entry.path for m in matches]
		self.assertEqual(paths, ["cache", "notes.txt"])

		cache_match = next(m for m in matches if m.entry.path == "cache")
		self.assertIs(cache_match.entry_type, EntryType.unknown)
		self.assertIs(cache_match.error, error)

		notes_match = next(m for m in matches if m.entry.path == "notes.txt")
		self.assertIs(notes_match.entry_type, EntryType.file)
		self.assertIsNone(notes_match.error)


class OneShotSourceTest(TestCase):
	"""
	Tests one-time (generator) entry sources and lazy consumption.
	"""

	def test_01_early_stop_does_not_consume_remaining_entries(self):
		spec = PathSpec.from_lines("gitignore", ["first"])

		consumed: list[str] = []

		def source() -> Iterator[ScanEntry]:
			for path in ("first", "second", "third"):
				consumed.append(path)
				yield ScanEntry.file(make_entry(path))

		iterator = spec.match_scan_entries(source())
		first = next(iterator)
		self.assertEqual(first.entry.path, "first")
		# Stopping here must leave the rest of the one-time source untouched.
		self.assertEqual(consumed, ["first"])

	def test_02_unknown_type_never_triggers_disk_access(self):
		# A custom entry whose stat methods raise proves matching never asks the
		# entry for its type; the scan record is the sole source of truth.
		class ExplodingEntry(TreeEntry):
			def is_dir(self, follow_links=None):  # type: ignore[override]
				raise AssertionError("disk must not be accessed")

			def is_file(self, follow_links=None):  # type: ignore[override]
				raise AssertionError("disk must not be accessed")

		placeholder_stat = make_entry("placeholder").stat(follow_links=False)
		entry = ExplodingEntry(
			"mystery",
			"mystery",
			placeholder_stat,
			placeholder_stat,
		)
		spec = PathSpec.from_lines("gitignore", ["mystery"])
		scan = ScanEntry.unknown(entry)
		matches = list(spec.match_scan_entries(iter([scan])))
		self.assertEqual([m.entry_type for m in matches], [EntryType.unknown])


class BackwardCompatibilityTest(TestCase):
	"""
	Tests that callers not using the new entry point keep the old behavior.
	"""

	def test_01_match_entries_still_uses_tree_entry_stats(self):
		spec = PathSpec.from_lines("gitignore", ["cache/"])

		# A directory according to the entry's own cached stat results.
		dir_entry = make_entry("cache", lstat_mode=DIR_MODE, stat_mode=DIR_MODE)
		self.assertEqual(
			[e.path for e in spec.match_entries([dir_entry])],
			["cache"],
		)

		# A regular file entry is not treated as a directory.
		file_entry = make_entry("cache", lstat_mode=REG_MODE, stat_mode=REG_MODE)
		self.assertEqual(list(spec.match_entries([file_entry])), [])


class TreeWalkerIntegrationTest(TestCase):
	"""
	Integrates :meth:`.ScanEntry.from_tree_entry` with the on-disk tree walker.
	"""

	def setUp(self) -> None:
		self.temp_dir = Path(tempfile.mkdtemp())

	def tearDown(self) -> None:
		import shutil

		shutil.rmtree(self.temp_dir, ignore_errors=True)

	def _require_symlink(self) -> None:
		target = self.temp_dir / "target"
		target.mkdir()
		link = self.temp_dir / "link"
		try:
			os.symlink(target, link)
		except (AttributeError, NotImplementedError, OSError):
			raise SkipTest("`os.symlink` is not supported.")

	def test_01_real_scan_observations(self):
		self._require_symlink()

		(self.temp_dir / "real_dir").mkdir()
		(self.temp_dir / "real_file").write_bytes(b"")
		os.symlink(
			self.temp_dir / "real_dir",
			self.temp_dir / "dir_link",
		)

		entries = list(iter_tree_entries(self.temp_dir, follow_links=False))
		scan = {
			entry.name: ScanEntry.from_tree_entry(entry, follow_links=False)
			for entry in entries
		}

		self.assertIs(scan["real_dir"].entry_type, EntryType.directory)
		self.assertIs(scan["real_file"].entry_type, EntryType.file)
		self.assertIs(scan["dir_link"].entry_type, EntryType.link)

		# Directory-only rules match the real directory but not the unfollowed link.
		spec = PathSpec.from_lines("gitignore", ["dir_link/"])
		matched = {
			match.entry.name
			for match in spec.match_scan_entries(scan.values())
		}
		self.assertEqual(matched, set())

		# A plain name rule matches the unfollowed link using its lexical path.
		name_spec = PathSpec.from_lines("gitignore", ["dir_link"])
		name_matched = {
			match.entry.name
			for match in name_spec.match_scan_entries(scan.values())
		}
		self.assertEqual(name_matched, {"dir_link"})

		# When the same walker follows links, the link resolves to a directory.
		followed_entries = list(iter_tree_entries(self.temp_dir, follow_links=True))
		followed_scan = {
			entry.name: ScanEntry.from_tree_entry(entry, follow_links=True)
			for entry in followed_entries
			if entry.name == "dir_link"
		}
		self.assertIs(followed_scan["dir_link"].entry_type, EntryType.directory)
		dir_matches = list(spec.match_scan_entries(followed_scan.values()))
		self.assertEqual([m.entry.name for m in dir_matches], ["dir_link"])


if __name__ == "__main__":
	unittest.main()
