"""
This module provides :class:`.TreePruner` which adds optional pruning to a tree
walk. A normal walk reads the entire tree and only then filters the results.
When the root rules exclude a whole directory, and it can be proven that no
pre-registered exception can re-include anything below it, the subtree does not
have to be opened at all.

The root rules and the exception list are kept as separate :class:`.GitIgnoreSpec`
instances on purpose. Merging them into one spec would fold the structural
decision ("may we stop descending?") into the per-file match and lose the
ability to prove a subtree is unreachable. The root spec keeps its original
meaning, including the ancestor handling in :class:`.GitIgnoreSpec`, while the
exception list only grants individual exceptions.

When an exception cannot be proven to stay out of a directory, the safe choice
is to keep scanning it. A pre-declared negation whose scope is unknown (for
example one containing a wildcard) is never used to justify dropping reads.
"""
from __future__ import annotations

from collections.abc import (
	Callable,
	Iterable,
	Iterator)
from typing import (
	Optional)

from .gitignore import (
	GitIgnoreSpec)
from .util import (
	StrPath,
	TreeEntry,
	normalize_file)

# Characters that give a gitignore line non-literal (glob) meaning. A line
# without any of these, after the leading negation and an optional trailing
# directory slash, names a single concrete path.
_MAGIC_CHARS = frozenset('*?[')


def _is_literal_line(line: str) -> bool:
	"""
	Determine whether a gitignore *line* names a single concrete path instead of
	a glob.

	*line* (:class:`str`) is a raw gitignore line including any leading
	negation.

	Returns whether the line is a literal path (:class:`bool`).
	"""
	if line.startswith('!'):
		line = line[1:]

	# A trailing directory slash only constrains the match to directories; it
	# does not introduce any wildcard scope.
	if line.endswith('/'):
		line = line[:-1]

	return not any(char in _MAGIC_CHARS for char in line)


def _literal_path(line: str) -> str:
	"""
	Normalize the concrete path named by a literal gitignore *line*.

	*line* (:class:`str`) is a raw, literal gitignore line including any leading
	negation and an optional trailing directory slash.

	Returns the normalized POSIX path (:class:`str`) relative to the walk root.
	"""
	if line.startswith('!'):
		line = line[1:]

	if line.endswith('/'):
		line = line[:-1]

	return normalize_file(line)


class TreePruner:
	"""
	The :class:`TreePruner` class decides which directories of a tree walk can
	be skipped without losing files that the root rules or the pre-registered
	exceptions require.

	The two rule sets are intentionally separate:

	-	*root_spec* (:class:`.GitIgnoreSpec`) is the set of root rules. It keeps
		the original :class:`.GitIgnoreSpec` meaning, including the excluded
		ancestor behavior, when answering whether a directory is ignored.

	-	*exceptions* (:class:`.GitIgnoreSpec`) is the independently registered
		list of exceptions. Each line is a gitignore negation (e.g.
		``"!big/deep/keep.txt"``) granting access to a path the root rules would
		otherwise exclude.

	A directory is pruned only when all of the following hold:

	1.	The root rules ignore the directory itself (queried as a directory with
		a trailing separator).

	2.	There is no generic (non-literal) exception. A generic negation could
		reach into an unknown scope, so its presence forces a safe full scan.

	3.	No concrete, literal exception names the directory or anything below it.

	In every other case the directory is scanned. This deliberately prefers
	reading more over incorrectly returning no results.
	"""

	__slots__ = (
		'_allow_spec',
		'_generic_exceptions',
		'_literal_paths',
		'_root_spec',
	)

	def __init__(
		self,
		root_spec: GitIgnoreSpec,
		exceptions: Optional[Iterable[str]] = None,
	) -> None:
		"""
		Initialize the :class:`TreePruner` instance.

		*root_spec* (:class:`.GitIgnoreSpec`) contains the root rules.

		*exceptions* (:class:`~collections.abc.Iterable` of :class:`str` or
		:data:`None`) optionally yields the pre-registered gitignore negations.
		Only lines that are themselves negations (starting with ``"!"``) grant
		exceptions; other lines are ignored. Default is :data:`None` for no
		exceptions.
		"""
		if not isinstance(root_spec, GitIgnoreSpec):
			raise TypeError(f"root_spec:{root_spec!r} is not a GitIgnoreSpec.")

		self._root_spec: GitIgnoreSpec = root_spec
		"""
		*_root_spec* (:class:`.GitIgnoreSpec`) is the root rules.
		"""

		exception_lines: list[str] = []
		literal_paths: set[str] = set()
		generic_exceptions = False

		if exceptions is not None:
			for line in exceptions:
				if not isinstance(line, str) or not line.startswith('!'):
					# Only explicit negations grant an exception. Ignore anything
					# else rather than letting it change the structural decision.
					continue

				exception_lines.append(line)

				if _is_literal_line(line):
					literal_paths.add(_literal_path(line))
				else:
					# The negation may match paths in an unknown scope. Never use it
					# to justify pruning; remember that a safe scan is required.
					generic_exceptions = True

		self._allow_spec: GitIgnoreSpec = GitIgnoreSpec.from_lines(exception_lines)
		"""
		*_allow_spec* (:class:`.GitIgnoreSpec`) contains the exception negations
		used to re-include individual files that survive the walk.
		"""

		self._literal_paths: frozenset[str] = frozenset(literal_paths)
		"""
		*_literal_paths* (:class:`frozenset` of :class:`str`) contains the
		normalized concrete paths named by literal exceptions.
		"""

		self._generic_exceptions: bool = generic_exceptions
		"""
		*_generic_exceptions* (:class:`bool`) is whether at least one exception
		uses glob notation and therefore prevents any pruning.
		"""

	@property
	def root_spec(self) -> GitIgnoreSpec:
		"""
		*root_spec* (:class:`.GitIgnoreSpec`) is the root rules.
		"""
		return self._root_spec

	@property
	def exceptions(self) -> GitIgnoreSpec:
		"""
		*exceptions* (:class:`.GitIgnoreSpec`) is the compiled exception list.
		"""
		return self._allow_spec

	def _normalized_dir(self, path: str) -> str:
		"""
		Normalize a directory *path* for a directory query against the specs.

		*path* (:class:`str`) is the relative path of a confirmed directory.

		Returns the normalized POSIX directory path ending in ``"/"``
		(:class:`str`).
		"""
		norm = normalize_file(path)
		if not norm.endswith('/'):
			norm += '/'
		return norm

	def is_directory_ignored(self, dir_path: str) -> bool:
		"""
		Ask only the root rules whether the directory is ignored.

		*dir_path* (:class:`str`) is the relative path of a confirmed directory.

		Returns whether the root rules ignore the directory (:class:`bool`).
		"""
		return bool(self._root_spec.match_file(self._normalized_dir(dir_path)))

	def is_exception_allowed(self, file_path: str) -> bool:
		"""
		Ask only the exception list whether the file is re-included.

		*file_path* (:class:`str`) is the relative path of a file.

		Returns whether a registered exception matches the file (:class:`bool`).
		"""
		# A negation line compiles to an excluding rule (include is False). A file
		# the exception list matches at all is one it re-includes; an unmatched file
		# returns a null include.
		result = self._allow_spec.check_file(normalize_file(file_path))
		return result.include is False

	def should_prune_directory(self, dir_path: str) -> bool:
		"""
		Prove that no downstream rule needs anything in the directory.

		*dir_path* (:class:`str`) is the relative path of a confirmed directory.

		Returns :data:`True` only when the root rules ignore the directory and no
		exception can reach it or a descendant; otherwise :data:`False` so the
		directory is scanned.
		"""
		if not self.is_directory_ignored(dir_path):
			return False

		if self._generic_exceptions:
			# A wildcard negation has an unknown scope. Keep scanning rather than
			# guessing that it cannot match below this directory.
			return False

		norm_dir = normalize_file(dir_path).rstrip('/')
		prefix = norm_dir + '/'
		for literal_path in self._literal_paths:
			if literal_path == norm_dir or literal_path.startswith(prefix):
				# A concrete exception names the directory itself or something below
				# it, so the subtree must stay reachable.
				return False

		return True

	def prune_entry(self, entry: TreeEntry) -> bool:
		"""
		Directory-entry callback suitable for :func:`.iter_tree_entries`.

		*entry* (:class:`.TreeEntry`) is a confirmed directory entry.

		Returns whether to prune the directory (:class:`bool`).
		"""
		return self.should_prune_directory(entry.path)

	def prune_path(self, dir_path: str) -> bool:
		"""
		Directory-path callback suitable for :func:`.iter_tree_files`.

		*dir_path* (:class:`str`) is the relative path of a confirmed directory.

		Returns whether to prune the directory (:class:`bool`).
		"""
		return self.should_prune_directory(dir_path)

	def is_file_kept(self, file_path: str) -> bool:
		"""
		Decide whether a file that was reached by the walk is part of the result.

		*file_path* (:class:`str`) is the relative path of a file.

		Returns :data:`True` when the root rules do not ignore the file or a
		registered exception re-includes it (:class:`bool`).
		"""
		if not self._root_spec.match_file(normalize_file(file_path)):
			# The root rules do not exclude the file.
			return True

		return self.is_exception_allowed(file_path)

	def walk_files(
		self,
		root: StrPath,
		*,
		on_error: Optional[Callable[[OSError], None]] = None,
		follow_links: Optional[bool] = None,
		subdir: Optional[StrPath] = None,
		on_prune: Optional[Callable[[str], None]] = None,
	) -> Iterator[str]:
		"""
		Walk *root* with pruning enabled and yield the kept file paths.

		*root* (:class:`str` or :class:`os.PathLike`) is the root directory to
		search.

		*on_error* (:class:`~collections.abc.Callable` or :data:`None`) is the
		file-system error handler forwarded to the tree walk.

		*follow_links* (:class:`bool` or :data:`None`) is whether to follow
		symbolic links to directories.

		*subdir* (:class:`str`, :class:`os.PathLike`, or :data:`None`) constrains
		the walk to a sub directory of *root*.

		*on_prune* (:class:`~collections.abc.Callable` or :data:`None`) optionally
		receives the relative path of each directory that was actually skipped, so
		callers can report which scopes never had their descendants opened.

		Returns an :class:`~collections.abc.Iterator` yielding each kept file path
		(:class:`str`) relative to *root*.
		"""
		from .util import (
			iter_tree_files)

		files = iter_tree_files(
			root,
			on_error=on_error,
			follow_links=follow_links,
			subdir=subdir,
			prune=self.prune_path,
			on_prune=on_prune,
		)
		for file_path in files:
			if self.is_file_kept(file_path):
				yield file_path

	def walk_entries(
		self,
		root: StrPath,
		*,
		on_error: Optional[Callable[[OSError], None]] = None,
		follow_links: Optional[bool] = None,
		subdir: Optional[StrPath] = None,
		on_prune: Optional[Callable[[TreeEntry], None]] = None,
	) -> Iterator[TreeEntry]:
		"""
		Walk *root* with pruning enabled and yield the kept entries.

		Directory entries are yielded when they are reached (a pruned directory
		is not yielded). File entries are filtered through the root rules and the
		exception list; directory entries are always yielded once reached because
		their own inclusion is independent of whether their descendants are read.

		See :meth:`walk_files` for the arguments.

		Returns an :class:`~collections.abc.Iterator` yielding each kept
		:class:`.TreeEntry`.
		"""
		from .util import (
			iter_tree_entries)

		entries = iter_tree_entries(
			root,
			on_error=on_error,
			follow_links=follow_links,
			subdir=subdir,
			prune=self.prune_entry,
			on_prune=on_prune,
		)
		for entry in entries:
			if entry.is_dir() or self.is_file_kept(entry.path):
				yield entry
