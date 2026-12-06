"""
This module provides :class:`.GitIgnoreSpec` which replicates *.gitignore*
behavior, and handles edge-cases where Git's behavior differs from what's
documented. Git allows including files from excluded directories which directly
contradicts the documentation. This uses :class:`.GitIgnoreSpecPattern` to fully
replicate Git's handling.
"""
from __future__ import annotations

from collections.abc import (
	Iterable,
	Iterator,
	Sequence)
from typing import (
	Callable,  # Replaced by `collections.abc.Callable` in 3.9.2.
	Optional,  # Replaced by `X | None` in 3.10.
	TypeVar,
	Union,  # Replaced by `X | Y` in 3.10.
	cast,
	overload)

from pathspec.backend import (
	BackendNamesHint,
	_Backend,
	_TestBackendFactoryHint)
from pathspec._backends.agg import (
	make_gitignore_backend)
from pathspec.pathspec import (
	PathSpec)
from pathspec.pattern import (
	Pattern)
from pathspec.patterns.gitignore.basic import (
	GitIgnoreBasicPattern)
from pathspec.patterns.gitignore.spec import (
	GitIgnoreSpecPattern)
from pathspec._typing import (
	AnyStr,  # Removed in 3.18.
	override)  # Added in 3.12.
from pathspec.util import (
	StrPath,
	_is_iterable,
	lookup_pattern)

Self = TypeVar("Self", bound='GitIgnoreSpec')
"""
:class:`.GitIgnoreSpec` self type hint to support Python v<3.11 using PEP 673
recommendation.
"""


class GitIgnoreSpec(PathSpec[GitIgnoreSpecPattern]):
	"""
	The :class:`GitIgnoreSpec` class extends :class:`.PathSpec` to replicate
	*gitignore* behavior. This is uses :class:`.GitIgnoreSpecPattern` to fully
	replicate Git's handling.
	"""

	def __eq__(self, other: object) -> bool:
		"""
		Tests the equality of this gitignore-spec with *other* (:class:`.GitIgnoreSpec`)
		by comparing their :attr:`self.patterns <.PathSpec.patterns>` attributes. A
		non-:class:`GitIgnoreSpec` will not compare equal.
		"""
		if isinstance(other, GitIgnoreSpec):
			return super().__eq__(other)
		elif isinstance(other, PathSpec):
			return False
		else:
			return NotImplemented

	# Support reversed order of arguments from PathSpec.
	@overload  # type: ignore[override]
	@classmethod
	def from_lines(
		cls: type[Self],
		pattern_factory: Union[str, type[Pattern], Callable[[AnyStr], Pattern], None],
		lines: Iterable[AnyStr],
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> Self:
		...

	@overload
	@classmethod
	def from_lines(
		cls: type[Self],
		lines: Iterable[AnyStr],
		pattern_factory: Union[str, type[Pattern], Callable[[AnyStr], Pattern], None] = None,
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> Self:
		...

	@override  # type: ignore[misc]
	@classmethod
	def from_lines(  # type: ignore
		cls: type[Self],
		lines: Iterable[AnyStr],
		pattern_factory: Union[str, type[Pattern], Callable[[AnyStr], Pattern], None] = None,
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> Self:
		"""
		Compiles the pattern lines.

		*lines* (:class:`~collections.abc.Iterable`) yields each uncompiled pattern
		(:class:`str`). This simply has to yield each line, so it can be a
		:class:`io.TextIOBase` (e.g., from :func:`open` or :class:`io.StringIO`) or
		the result from :meth:`str.splitlines`.

		*pattern_factory* does not need to be set for :class:`GitIgnoreSpec`. If
		set, it should be either ``"gitignore"`` or :class:`.GitIgnoreSpecPattern`.
		There is no guarantee it will work with any other pattern class. Default is
		:data:`None` for :class:`.GitIgnoreSpecPattern`.

		*backend* (:class:`str` or :data:`None`) is the pattern (regular expression)
		matching backend to use. Default is :data:`None` for "best" to use the best
		available backend. Priority of backends is: "re2", "hyperscan", "simple".
		The "simple" backend is always available.

		Returns the :class:`GitIgnoreSpec` instance.
		"""
		if (isinstance(lines, (str, bytes)) or callable(lines)) and _is_iterable(pattern_factory):
			# Support reversed order of arguments from PathSpec.
			pattern_factory, lines = lines, pattern_factory  # type: ignore

		use_factory: Callable[[AnyStr], GitIgnoreSpecPattern]
		if pattern_factory is None:
			use_factory = GitIgnoreSpecPattern  # type: ignore[assignment]
		elif pattern_factory == 'gitignore':
			# Force use of GitIgnoreSpecPattern for "gitignore" to handle edge-cases.
			# This makes usage easier.
			use_factory = GitIgnoreSpecPattern  # type: ignore[assignment]
		elif isinstance(pattern_factory, str):
			use_factory = lookup_pattern(pattern_factory)  # type: ignore[assignment]
		else:
			use_factory = pattern_factory  # type: ignore[assignment]

		if (
			isinstance(use_factory, type)
			and issubclass(use_factory, GitIgnoreBasicPattern)
		):
			raise TypeError((
				f"pattern_factory={pattern_factory!r} (resolved to {use_factory}) "
				f"cannot be {GitIgnoreBasicPattern} because it will give unexpected "
				f"results."
			))  # TypeError

		self = super().from_lines(use_factory, lines, backend=backend, _test_backend_factory=_test_backend_factory)  # type: ignore[arg-type,type-var]
		return self  # type: ignore[return-value]

	@override
	@staticmethod
	def _make_backend(
		name: BackendNamesHint,
		patterns: Sequence[Pattern],
	) -> _Backend:
		"""
		.. warning:: This method is not part of the public API. It is subject to
			change.

		Create the backend for the patterns.

		*name* (:class:`str`) is the name of the backend.

		*patterns* (:class:`~collections.abc.Sequence` of :class:`.Pattern`)
		contains the compiled patterns.

		Returns the backend (:class:`._Backend`).
		"""
		return make_gitignore_backend(name, patterns)

	def prune_tree_files(
		self,
		root: StrPath,
		exceptions: Optional[Iterable[str]] = None,
		*,
		on_error: Optional[Callable[[OSError], None]] = None,
		follow_links: Optional[bool] = None,
		subdir: Optional[StrPath] = None,
		on_prune: Optional[Callable[[str], None]] = None,
	) -> Iterator[str]:
		"""
		Walks *root* and yields the kept file paths while pruning directories that
		the root rules exclude and no pre-registered exception can reach.

		This is separate from :meth:`.PathSpec.match_tree_files`, which always
		reads the whole tree first. The root rules keep their original
		:class:`GitIgnoreSpec` meaning here; *exceptions* is an independent
		negation list (see :class:`.TreePruner`) that re-includes individual paths
		such as a deep file inside an otherwise excluded directory.

		*root* (:class:`str` or :class:`os.PathLike`) is the root directory to
		search.

		*exceptions* (:class:`~collections.abc.Iterable` of :class:`str` or
		:data:`None`) optionally yields the pre-registered gitignore negations.

		*on_error* (:class:`~collections.abc.Callable` or :data:`None`) is the
		file-system error handler forwarded to the tree walk.

		*follow_links* (:class:`bool` or :data:`None`) is whether to follow
		symbolic links to directories.

		*subdir* (:class:`str`, :class:`os.PathLike`, or :data:`None`) constrains
		the walk to a sub directory of *root*.

		*on_prune* (:class:`~collections.abc.Callable` or :data:`None`) optionally
		receives the relative path of each directory that was actually skipped
		without opening its descendants.

		Returns an :class:`~collections.abc.Iterator` yielding each kept file path
		(:class:`str`) relative to *root*.
		"""
		from pathspec.prune import (
			TreePruner)

		pruner = TreePruner(self, exceptions)
		yield from pruner.walk_files(
			root,
			on_error=on_error,
			follow_links=follow_links,
			subdir=subdir,
			on_prune=on_prune,
		)
