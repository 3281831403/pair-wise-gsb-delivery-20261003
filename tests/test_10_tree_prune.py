"""
This script tests optional pruning of tree walks.

The acceptance fixture is an in-memory tree instead of a real directory. A fake
``os.scandir()`` records every path that is opened, so a test can prove which
scopes were skipped (their descendants were never opened) without comparing
timings.
"""
from __future__ import annotations

import os
import os.path
import stat
from collections.abc import (
	Iterator)
from types import (
	TracebackType)
from typing import (
	Any,
	Optional)
from unittest import (
	TestCase)
from unittest.mock import (
	patch)

from pathspec import (
	GitIgnoreSpec)
from pathspec.prune import (
	TreePruner)
from pathspec.util import (
	TreeEntry,
	iter_tree_entries,
	iter_tree_files)


class FakeEntry:
	"""
	The :class:`FakeEntry` class is a minimal stand-in for
	:class:`os.DirEntry` backed by the in-memory tree.
	"""

	__slots__ = (
		'_kind',
		'name')

	def __init__(self, name: str, kind: str) -> None:
		self.name = name
		self._kind = kind

	def is_dir(self, follow_symlinks: bool = True) -> bool:
		return self._kind == 'dir'

	def is_file(self, follow_symlinks: bool = True) -> bool:
		return self._kind == 'file'

	def is_symlink(self) -> bool:
		return False

	def stat(self, follow_symlinks: bool = True) -> os.stat_result:
		mode = stat.S_IFDIR if self._kind == 'dir' else stat.S_IFREG
		return os.stat_result((mode, 0, 0, 0, 0, 0, 0, 0, 0, 0))


class FakeScan:
	"""
	The :class:`FakeScan` class is a context manager mirroring the object
	returned by :func:`os.scandir`.
	"""

	def __init__(self, entries: list[FakeEntry]) -> None:
		self._entries = entries

	def __iter__(self) -> Iterator[FakeEntry]:
		return iter(self._entries)

	def __enter__(self) -> "FakeScan":
		return self

	def __exit__(
		self,
		exc_type: Optional[type[BaseException]],
		exc: Optional[BaseException],
		tb: Optional[TracebackType],
	) -> bool:
		return False


class FakeTree:
	"""
	The :class:`FakeTree` class is an in-memory directory tree that records every
	directory the walk attempted to open.

	Directories map to nested :class:`dict` instances; files are :data:`None`.
	"""

	def __init__(self, tree: dict[str, Any]) -> None:
		self._tree = tree
		self.opened: list[str] = []
		"""
		*opened* (:class:`list` of :class:`str`) records the POSIX relative path
		of every directory passed to :func:`os.scandir`, including the root as
		``""``.
		"""

	def scandir(self, path: str) -> FakeScan:
		rel = os.path.relpath(path, '/root')
		rel = '' if rel == '.' else rel.replace(os.sep, '/')
		self.opened.append(rel)

		node = self._tree
		for part in rel.split('/') if rel else ():
			node = node[part]

		entries = [
			FakeEntry(name, 'dir' if isinstance(child, dict) else 'file')
			for name, child in node.items()
		]
		return FakeScan(entries)


def build_tree() -> dict[str, Any]:
	"""
	Build the acceptance tree.

	Two large directories are excluded by the root rules. ``big`` has a
	registered exception for a deep file; ``other`` has no exception. Useful
	files also live outside the excluded directories.
	"""
	return {
		'kept.txt': None,
		'src': {
			'main.py': None,
		},
		'big': {
			'shallow.txt': None,
			'deep': {
				'keep.txt': None,
				'other.txt': None,
			},
		},
		'other': {
			'a.txt': None,
			'nested': {
				'b.txt': None,
			},
		},
	}


ROOT_LINES = [
	'big/',
	'other/',
]

EXCEPTION_LINES = [
	'!big/deep/keep.txt',
]


def posix(path: str) -> str:
	"""
	Normalize a native relative path to POSIX separators for assertions.
	"""
	return path.replace(os.sep, '/')


class TreePruneTest(TestCase):
	"""
	The :class:`TreePruneTest` class tests :class:`.TreePruner` against the
	in-memory tree.
	"""

	def walk(self, tree: dict[str, Any], pruner: TreePruner):
		"""
		Run a pruned file walk against the in-memory *tree* and return the kept
		files, the pruned directories, and every opened directory.
		"""
		fake = FakeTree(tree)
		pruned: list[str] = []
		with patch('pathspec.util.os.scandir', side_effect=fake.scandir):
			kept = set(pruner.walk_files('/root', on_prune=pruned.append))
		return set(map(posix, kept)), set(map(posix, pruned)), list(map(posix, fake.opened))

	def test_01_prunes_uncovered_directory_and_keeps_exception(self):
		"""
		The useful files are listed, the deep exception is still reached, and the
		directory without an exception is never opened.
		"""
		pruner = TreePruner(GitIgnoreSpec.from_lines(ROOT_LINES), EXCEPTION_LINES)
		kept, pruned, opened = self.walk(build_tree(), pruner)

		self.assertEqual(kept, {
			'kept.txt',
			'src/main.py',
			'big/deep/keep.txt',
		})

		# The directory with no covering exception is the only pruned scope.
		self.assertEqual(pruned, {'other'})

		# "other" itself is read while scanning its parent, but its contents are
		# never opened, including its nested directory.
		self.assertNotIn('other', opened)
		self.assertNotIn('other/nested', opened)

		# The exception subtree had to stay reachable.
		self.assertIn('big/deep', opened)

	def test_02_no_descendants_opened_for_pruned_scope(self):
		"""
		The read record distinguishes a directory that was inspected from one
		whose descendants were never opened.
		"""
		pruner = TreePruner(GitIgnoreSpec.from_lines(ROOT_LINES), EXCEPTION_LINES)
		_kept, pruned, opened = self.walk(build_tree(), pruner)

		# Every opened directory was actually scanned; a pruned directory never
		# appears in the open record.
		self.assertTrue(set(opened).isdisjoint(pruned))
		self.assertIn('big', opened)
		self.assertNotIn('other', opened)

	def test_03_without_exceptions_both_directories_are_pruned(self):
		"""
		With no exception list, both excluded directories stay closed.
		"""
		pruner = TreePruner(GitIgnoreSpec.from_lines(ROOT_LINES))
		kept, pruned, opened = self.walk(build_tree(), pruner)

		self.assertEqual(kept, {
			'kept.txt',
			'src/main.py',
		})
		self.assertEqual(pruned, {'big', 'other'})
		self.assertEqual(set(opened), {'', 'src'})

	def test_04_legacy_root_spec_keeps_original_results(self):
		"""
		Checking only the old root rules (no exceptions) returns the original
		answer and does not prune.
		"""
		tree = build_tree()
		root_spec = GitIgnoreSpec.from_lines(ROOT_LINES)
		fake = FakeTree(tree)

		with patch('pathspec.util.os.scandir', side_effect=fake.scandir):
			# The legacy entry point walks the full tree before filtering.
			full_files = set(iter_tree_files('/root'))
			legacy = set(map(
				posix,
				root_spec.match_files(full_files, negate=True),
			))

		self.assertEqual(legacy, {
			'kept.txt',
			'src/main.py',
		})

		# A full walk opened every directory, including both excluded ones.
		self.assertIn('other', fake.opened)
		self.assertIn('big', fake.opened)
		self.assertIn('other/nested', list(map(posix, fake.opened)))

	def test_05_unknown_negation_scope_forces_safe_scan(self):
		"""
		A pre-declared wildcard negation has unknown scope, so pruning is disabled
		rather than assuming the subtree is unused.
		"""
		pruner = TreePruner(
			GitIgnoreSpec.from_lines(ROOT_LINES),
			['!big/**/keep.txt'],
		)
		kept, pruned, opened = self.walk(build_tree(), pruner)

		# Nothing is pruned: the wildcard could reach below either directory.
		self.assertEqual(pruned, set())
		self.assertIn('other', opened)
		self.assertIn('other/nested', opened)

		# The concrete file the wildcard happens to match is still re-included.
		self.assertIn('big/deep/keep.txt', kept)

	def test_06_literal_directory_exception_covers_subtree(self):
		"""
		A literal negation of a directory keeps that directory reachable while a
		sibling excluded directory is still pruned.
		"""
		pruner = TreePruner(
			GitIgnoreSpec.from_lines(ROOT_LINES),
			['!other/'],
		)
		kept, pruned, opened = self.walk(build_tree(), pruner)

		# Re-including "other/" itself makes that directory reachable, but the
		# concrete exception says nothing about "other/nested", so the nested
		# subtree is still pruned.
		self.assertEqual(pruned, {'big', 'other/nested'})
		self.assertNotIn('big', opened)
		self.assertIn('other', opened)
		self.assertIn('src/main.py', kept)

	def test_07_type_change_is_reconfirmed_before_pruning(self):
		"""
		Pruning only runs on entries confirmed to be directories. If a path that
		used to be a directory is now a file, it must not be pruned and must be
		yielded as a file.
		"""
		# "other" is now a regular file, not a directory.
		tree = build_tree()
		tree['other'] = None

		pruner = TreePruner(GitIgnoreSpec.from_lines(ROOT_LINES), EXCEPTION_LINES)
		fake = FakeTree(tree)
		pruned: list[str] = []
		with patch('pathspec.util.os.scandir', side_effect=fake.scandir):
			files = set(iter_tree_files(
				'/root',
				prune=pruner.prune_path,
				on_prune=pruned.append,
			))

		# A file cannot be pruned, and no scandir was attempted on it.
		self.assertEqual(pruned, [])
		self.assertNotIn('other', fake.opened)
		self.assertIn('other', files)

	def test_08_entries_walk_reports_and_skips_pruned_scope(self):
		"""
		The entry-based walk also skips pruned directories and reports them.
		"""
		tree = build_tree()
		pruner = TreePruner(GitIgnoreSpec.from_lines(ROOT_LINES), EXCEPTION_LINES)
		fake = FakeTree(tree)
		pruned: list[TreeEntry] = []
		with patch('pathspec.util.os.scandir', side_effect=fake.scandir):
			entries = set(
				posix(entry.path)
				for entry in iter_tree_entries(
					'/root',
					prune=pruner.prune_entry,
					on_prune=pruned.append,
				)
			)

		self.assertEqual({posix(entry.path) for entry in pruned}, {'other'})
		self.assertNotIn('other', entries)
		self.assertNotIn('other/a.txt', entries)
		self.assertIn('big', entries)
		self.assertNotIn('other', fake.opened)

	def test_09_spec_methods_answer_separately(self):
		"""
		The root rules and the exception list keep their individual meanings.
		"""
		root_spec = GitIgnoreSpec.from_lines(ROOT_LINES)
		pruner = TreePruner(root_spec, EXCEPTION_LINES)

		# Root rules alone ignore the directory and the deep file.
		self.assertTrue(pruner.is_directory_ignored('big'))
		self.assertTrue(root_spec.match_file('big/deep/keep.txt'))

		# Only the exception list re-includes the registered deep file.
		self.assertTrue(pruner.is_exception_allowed('big/deep/keep.txt'))
		self.assertFalse(pruner.is_exception_allowed('big/deep/other.txt'))

		# The exception cannot rescue a file outside its concrete path.
		self.assertFalse(pruner.is_file_kept('big/deep/other.txt'))
		self.assertTrue(pruner.is_file_kept('big/deep/keep.txt'))

	def test_10_invalid_callbacks_are_rejected(self):
		"""
		The tree walkers validate the optional pruning callbacks up front.
		"""
		for walk in (iter_tree_files, iter_tree_entries):
			with self.subTest(walk=walk.__name__):
				with self.assertRaises(TypeError):
					list(walk('/root', prune='not callable'))
				with self.assertRaises(TypeError):
					list(walk('/root', on_prune='not callable'))

	def test_11_gitignore_spec_convenience_method(self):
		"""
		The GitIgnoreSpec entry point wires the same pruner and reports skips.
		"""
		tree = build_tree()
		spec = GitIgnoreSpec.from_lines(ROOT_LINES)
		fake = FakeTree(tree)
		pruned: list[str] = []
		with patch('pathspec.util.os.scandir', side_effect=fake.scandir):
			kept = set(map(
				posix,
				spec.prune_tree_files(
					'/root',
					EXCEPTION_LINES,
					on_prune=pruned.append,
				),
			))

		self.assertEqual(kept, {
			'kept.txt',
			'src/main.py',
			'big/deep/keep.txt',
		})
		self.assertEqual(set(map(posix, pruned)), {'other'})

	def test_12_walk_entries_filters_files_but_keeps_reached_dirs(self):
		"""
		Reached directories are always yielded; files still pass through the root
		rules and exception list.
		"""
		tree = build_tree()
		pruner = TreePruner(GitIgnoreSpec.from_lines(ROOT_LINES), EXCEPTION_LINES)
		fake = FakeTree(tree)
		with patch('pathspec.util.os.scandir', side_effect=fake.scandir):
			paths = set(posix(entry.path) for entry in pruner.walk_entries('/root'))

		# Reached directories survive even though the root rules ignore "big".
		self.assertIn('big', paths)
		self.assertIn('big/deep', paths)
		# The pruned directory and its descendants are absent.
		self.assertNotIn('other', paths)
		# Excluded files under "big" are filtered, but the exception file stays.
		self.assertNotIn('big/shallow.txt', paths)
		self.assertNotIn('big/deep/other.txt', paths)
		self.assertIn('big/deep/keep.txt', paths)
		# Files outside the excluded directories are kept.
		self.assertIn('kept.txt', paths)
		self.assertIn('src/main.py', paths)
