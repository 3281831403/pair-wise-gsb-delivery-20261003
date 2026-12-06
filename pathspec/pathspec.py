"""
This module provides :class:`.PathSpec` which is an object-oriented interface
for pattern matching of files.
"""
from __future__ import annotations

from collections.abc import (
	Collection,
	Iterable,
	Iterator,
	Mapping,
	Sequence)
from itertools import (
	zip_longest)
from typing import (
	Any,
	Callable,  # Replaced by `collections.abc.Callable` in 3.9.2.
	Generic,
	Literal,
	Optional,  # Replaced by `X | None` in 3.10.
	TypeVar,
	Union,  # Replaced by `X | Y` in 3.10.
	cast,
	overload)

Self = TypeVar("Self", bound='PathSpec')
"""
:class:`.PathSpec` self type hint to support Python v<3.11 using PEP 673
recommendation.
"""

from pathspec import util
from pathspec.backend import (
	BackendNamesHint,
	_Backend,
	_TestBackendFactoryHint)
from pathspec._backends.agg import (
	make_pathspec_backend)
from pathspec.explain import (
	ExplainResult,
	LineOrigin,
	RuleSource,
	RuleScope,
	SourceLike,
	_build_scope,
	coerce_sources,
	compile_sources,
	explain_pathspec,
	merge_origins,
	sources_from_origins)
from pathspec.pattern import (
	Pattern)
from pathspec.patterns.gitignore.basic import (
	GitIgnoreBasicPattern)
from pathspec._typing import (
	AnyStr,  # Removed in 3.18.
	deprecated)  # Added in 3.13.
from pathspec.util import (
	CheckResult,
	StrPath,
	TPattern,
	TPattern_co,
	TStrPath,
	TreeEntry,
	_is_iterable,
	normalize_file)


class PathSpec(Generic[TPattern_co]):
	"""
	The :class:`PathSpec` class is a wrapper around a list of compiled
	:class:`.Pattern` instances.
	"""

	def __init__(
		self,
		patterns: Union[Sequence[TPattern_co], Iterable[TPattern_co]],
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
		origins: Optional[Sequence[Optional[LineOrigin]]] = None,
	) -> None:
		"""
		Initializes the :class:`.PathSpec` instance.

		*patterns* (:class:`~collections.abc.Sequence` or :class:`~collections.abc.Iterable`)
		contains each compiled pattern (:class:`.Pattern`). If not a sequence, it
		will be converted to a :class:`list`.

		*backend* (:class:`str` or :data:`None`) is the pattern (regular expression)
		matching backend to use. Default is :data:`None` for "best" to use the best
		available backend. Priority of backends is: "re2", "hyperscan", "simple".
		The "simple" backend is always available. Automatic selection uses "simple"
		when any pattern is not a :class:`.RegexPattern`. Native backends only
		support regular expressions.

		*origins* optionally aligns one :class:`pathspec.explain.LineOrigin` with
		each compiled pattern.
		"""
		if isinstance(patterns, Sequence):
			use_patterns = patterns
		else:
			use_patterns = list(patterns)

		if backend is None:
			backend = 'best'

		backend_name = cast(BackendNamesHint, backend)
		if _test_backend_factory is not None:
			use_backend = _test_backend_factory(use_patterns)
		else:
			use_backend = self._make_backend(backend_name, use_patterns)

		self._backend: _Backend = use_backend
		"""
		*_backend* (:class:`._Backend`) is the pattern (regular expression) matching
		backend.
		"""

		self._backend_name: BackendNamesHint = backend_name
		"""
		*_backend_name* (:class:`str`) is the name of backend to use.
		"""

		self.patterns: Sequence[TPattern_co] = use_patterns
		"""
		*patterns* (:class:`~collections.abc.Sequence` of :class:`.Pattern`)
		contains the compiled patterns.
		"""

		self._origins: Optional[tuple[Optional[LineOrigin], ...]] = (
			tuple(origins) if origins is not None else None
		)
		"""Source provenance aligned with :attr:`patterns`."""

		self._sources: tuple[RuleSource, ...] = sources_from_origins(self._origins)
		"""Distinct source manifests referenced by :attr:`_origins`."""

		self._line_factory: Optional[Callable[[AnyStr], Pattern]] = None
		"""The factory used to compile lines."""

	def __repr__(self) -> str:
		"""
		Returns a debug representation of this path-spec.
		"""
		return f"{self.__class__.__name__}(patterns={self.patterns!r}, backend={self._backend_name!r})"

	def __add__(self: Self, other: PathSpec) -> Self:
		"""
		Combines the :attr:`self.patterns <.PathSpec.patterns>` patterns from two
		:class:`PathSpec` instances.
		"""
		if isinstance(other, PathSpec):
			return self.__class__(
				[*self.patterns, *other.patterns],
				backend=self._backend_name,
				origins=merge_origins(self, other),
			)
		else:
			return NotImplemented

	def __eq__(self, other: object) -> bool:
		"""
		Tests the equality of this path-spec with *other* (:class:`PathSpec`) by
		comparing their :attr:`self.patterns <.PathSpec.patterns>` attributes.
		"""
		if isinstance(other, PathSpec):
			paired_patterns = zip_longest(self.patterns, other.patterns)
			return all(a == b for a, b in paired_patterns)
		else:
			return NotImplemented

	def __iadd__(self: Self, other: PathSpec) -> Self:  # type: ignore[misc]
		"""
		Adds the :attr:`self.patterns <.PathSpec.patterns>` from *other*
		(:class:`PathSpec`) to this instance.
		"""
		if isinstance(other, PathSpec):
			patterns = [*self.patterns, *other.patterns]
			backend = self._make_backend(self._backend_name, patterns)
			origins = merge_origins(self, other)
			self.patterns = patterns
			self._backend = backend
			self._origins = origins
			self._sources = sources_from_origins(origins)
			return self
		else:
			return NotImplemented

	def __len__(self) -> int:
		"""
		Returns the number of :attr:`self.patterns <.PathSpec.patterns>` this
		path-spec contains (:class:`int`).
		"""
		return len(self.patterns)

	@property
	def origins(self) -> Optional[tuple[Optional[LineOrigin], ...]]:
		"""The source provenance aligned with :attr:`patterns`."""
		return self._origins

	@property
	def sources(self) -> tuple[RuleSource, ...]:
		"""The source manifests referenced by this path-spec."""
		return self._sources

	def subset(self: Self, key: Union[int, slice]) -> Self:
		"""Return a new path-spec containing the selected compiled rules."""
		if isinstance(key, slice):
			patterns = list(self.patterns[key])
			origins = (
				self._origins[key]
				if self._origins is not None else None
			)
		else:
			patterns = [self.patterns[key]]
			origins = (
				(self._origins[key],)
				if self._origins is not None else None
			)
		selected = self.__class__(
			patterns,
			backend=self._backend_name,
			origins=origins,
		)
		if origins is not None:
			selected._sources = sources_from_origins(origins)
		selected._line_factory = self._line_factory
		return selected

	def check_file(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
	) -> CheckResult[TStrPath]:
		"""
		Check the files against this path-spec.

		*file* (:class:`str` or :class:`os.PathLike`) is the file path to be matched
		against :attr:`self.patterns <.PathSpec.patterns>`.

		*separators* (:class:`~collections.abc.Collection` of :class:`str`; or
		:data:`None`) optionally contains the path separators to normalize. See
		:func:`.normalize_file` for more information.

		Returns the file check result (:class:`.CheckResult`).
		"""
		norm_file = normalize_file(file, separators)
		include, index = self._backend.match_file(norm_file)
		return self._make_check_result(
			file, include, index, separators,
		)

	def _make_check_result(
		self,
		file: TStrPath,
		include: Optional[bool],
		index: Optional[int],
		separators: Optional[Collection[str]] = None,
	) -> CheckResult[TStrPath]:
		"""Create a check result with optional source provenance."""
		origin: Optional[LineOrigin] = None
		scope: Optional[RuleScope] = None
		if (
			index is not None
			and self._origins is not None
			and index < len(self._origins)
		):
			origin = self._origins[index]
			if origin is not None and index < len(self.patterns):
				scope = _build_scope(
					self.patterns[index],
					origin.text,
					origin.source.prefix,
				)
		return CheckResult(
			file,
			include,
			index,
			origin=origin,
			scope=scope,
			_spec=self,
			_separators=separators,
		)

	def explain_file(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
		*,
		sources: Optional[SourceLike] = None,
	) -> ExplainResult:
		"""
		Explain why *file* receives its check decision.

		The returned :class:`~pathspec.explain.ExplainResult` carries the same
		``include`` and ``index`` values as :meth:`check_file`, plus the winning
		rule's source manifest and physical line, the scope of every matched
		rule, the merged precedence order, and rules which matched but were not
		adopted because of ancestor-directory adjudication.

		*sources* optionally supplies the original manifests for a spec compiled
		from one concatenated line list.
		"""
		return explain_pathspec(self, file, separators, sources=sources)

	def explain(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
		*,
		sources: Optional[SourceLike] = None,
	) -> ExplainResult:
		"""Alias for :meth:`explain_file`."""
		return self.explain_file(file, separators, sources=sources)

	def explain_check(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
		*,
		sources: Optional[SourceLike] = None,
	) -> ExplainResult:
		"""Alias for :meth:`explain_file`."""
		return self.explain_file(file, separators, sources=sources)

	def check_file_explained(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
		*,
		sources: Optional[SourceLike] = None,
	) -> ExplainResult:
		"""Alias for :meth:`explain_file`."""
		return self.explain_file(file, separators, sources=sources)

	explain_path = explain_file
	check_file_with_explanation = explain_file

	def check_files(
		self,
		files: Iterable[TStrPath],
		separators: Optional[Collection[str]] = None,
	) -> Iterator[CheckResult[TStrPath]]:
		"""
		Check the files against this path-spec.

		*files* (:class:`~collections.abc.Iterable` of :class:`str` or
		:class:`os.PathLike`) contains the file paths to be checked against
		:attr:`self.patterns <.PathSpec.patterns>`.

		*separators* (:class:`~collections.abc.Collection` of :class:`str`; or
		:data:`None`) optionally contains the path separators to normalize. See
		:func:`.normalize_file` for more information.

		Returns an :class:`~collections.abc.Iterator` yielding each file check
		result (:class:`.CheckResult`).
		"""
		if not _is_iterable(files):
			raise TypeError(f"files:{files!r} is not an iterable.")

		for orig_file in files:
			norm_file = normalize_file(orig_file, separators)
			include, index = self._backend.match_file(norm_file)
			yield self._make_check_result(
				orig_file, include, index, separators,
			)

	def check_tree_files(
		self,
		root: StrPath,
		on_error: Optional[Callable[[OSError], None]] = None,
		follow_links: Optional[bool] = None,
	) -> Iterator[CheckResult[str]]:
		"""
		Walks the specified root path for all files and checks them against this
		path-spec.

		*root* (:class:`str` or :class:`os.PathLike`) is the root directory to
		search for files.

		*on_error* (:class:`~collections.abc.Callable` or :data:`None`) optionally
		is the error handler for file-system exceptions. It will be called with the
		exception (:exc:`OSError`). Reraise the exception to abort the walk. Default
		is :data:`None` to ignore file-system exceptions.

		*follow_links* (:class:`bool` or :data:`None`) optionally is whether to walk
		symbolic links that resolve to directories. Default is :data:`None` for
		:data:`True`.

		*negate* (:class:`bool` or :data:`None`) is whether to negate the match
		results of the patterns. If :data:`True`, a pattern matching a file will
		exclude the file rather than include it. Default is :data:`None` for
		:data:`False`.

		Returns an :class:`~collections.abc.Iterator` yielding each file check
		result (:class:`.CheckResult`).
		"""
		files = util.iter_tree_files(root, on_error=on_error, follow_links=follow_links)
		yield from self.check_files(files)

	@overload
	@classmethod
	def from_lines(
		cls: type[PathSpec],
		pattern_factory: Literal['gitignore'],
		lines: Iterable[AnyStr],
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> PathSpec[GitIgnoreBasicPattern]:
		...

	@overload
	@classmethod
	def from_lines(
		cls: type[PathSpec],
		pattern_factory: str,
		lines: Iterable[AnyStr],
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> PathSpec[Pattern]:
		...

	@overload
	@classmethod
	def from_lines(
		cls: type[PathSpec],
		pattern_factory: type[TPattern],
		lines: Iterable[AnyStr],
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> PathSpec[TPattern]:
		...

	@overload
	@classmethod
	def from_lines(
		cls: type[PathSpec],
		pattern_factory: Callable[[AnyStr], TPattern],
		lines: Iterable[AnyStr],
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> PathSpec[TPattern]:
		...

	@classmethod
	def from_lines(
		cls: type[Self],
		pattern_factory: Union[str, type[Pattern], Callable[[AnyStr], Pattern]],
		lines: Iterable[AnyStr],
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> Self:
		"""
		Compiles the pattern lines.

		*pattern_factory* can be either the name of a registered pattern factory
		(:class:`str`), or a :class:`~collections.abc.Callable` used to compile
		patterns. It must accept an uncompiled pattern (:class:`str`) and return the
		compiled pattern (:class:`.Pattern`).

		*lines* (:class:`~collections.abc.Iterable`) yields each uncompiled pattern
		(:class:`str`). This simply has to yield each line so that it can be a
		:class:`io.TextIOBase` (e.g., from :func:`open` or :class:`io.StringIO`) or
		the result from :meth:`str.splitlines`.

		*backend* (:class:`str` or :data:`None`) is the pattern (or regular
		expression) matching backend to use. Default is :data:`None` for "best" to
		use the best available backend. Priority of backends is: "re2", "hyperscan",
		"simple". The "simple" backend is always available.

		Returns the :class:`PathSpec` instance.
		"""
		use_factory: Callable[[AnyStr], Pattern]
		if isinstance(pattern_factory, str):
			use_factory = util.lookup_pattern(pattern_factory)  # type: ignore[assignment]
		elif callable(pattern_factory):
			use_factory = pattern_factory  # type: ignore[assignment]
		else:
			raise TypeError(f"pattern_factory:{pattern_factory!r} is not callable.")

		if not _is_iterable(lines):
			raise TypeError(f"lines:{lines!r} is not an iterable.")

		raw_lines = list(lines)
		source = lines if isinstance(lines, RuleSource) else None
		if source is None:
			source = RuleSource(raw_lines)

		patterns: list[Pattern] = []
		origins: list[Optional[LineOrigin]] = []
		for line_number, raw_line in enumerate(raw_lines, 1):
			display_line = source.lines[line_number - 1]
			if not raw_line or display_line == '':
				continue
			pattern = use_factory(raw_line)  # type: ignore[arg-type]
			index = len(patterns)
			patterns.append(pattern)
			origins.append(LineOrigin(
				source,
				line_number,
				display_line,
				index,
			))

		self = cls(
			patterns,
			backend=backend,
			_test_backend_factory=_test_backend_factory,
			origins=tuple(origins),
		)
		self._line_factory = use_factory
		self._sources = (source,)
		return self

	@classmethod
	def from_sources(
		cls: type[Self],
		sources: SourceLike,
		pattern_factory: Union[str, type[Pattern], Callable[[AnyStr], Pattern]] = 'gitignore',
		*,
		backend: Union[BackendNamesHint, str, None] = None,
		_test_backend_factory: _TestBackendFactoryHint = None,
	) -> Self:
		"""
		Compile one or more sourced rule manifests.

		Sources are compiled in order, so later sources have precedence in the
		merged compilation. Every compiled pattern keeps an origin pointing to
		its source manifest, physical line and exact raw text.
		"""
		use_factory: Callable[[AnyStr], Pattern]
		if isinstance(pattern_factory, str):
			use_factory = util.lookup_pattern(pattern_factory)  # type: ignore[assignment]
		elif callable(pattern_factory):
			use_factory = pattern_factory  # type: ignore[assignment]
		else:
			raise TypeError(f"pattern_factory:{pattern_factory!r} is not callable.")

		source_objects = coerce_sources(sources)
		patterns, origins = compile_sources(use_factory, source_objects)
		self = cls(
			patterns,
			backend=backend,
			_test_backend_factory=_test_backend_factory,
			origins=origins,
		)
		self._line_factory = use_factory
		self._sources = source_objects
		return self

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

		Returns the matcher (:class:`._Backend`).
		"""
		return make_pathspec_backend(name, patterns)

	def match_entries(
		self,
		entries: Iterable[TreeEntry],
		separators: Optional[Collection[str]] = None,
		*,
		negate: Optional[bool] = None,
	) -> Iterator[TreeEntry]:
		"""
		Matches the entries to this path-spec.

		*entries* (:class:`~collections.abc.Iterable` of :class:`.TreeEntry`)
		contains the entries to be matched against :attr:`self.patterns <.PathSpec.patterns>`.
		Directory entries are matched with a trailing path separator, without
		changing their :attr:`~.TreeEntry.path` attributes.

		*separators* (:class:`~collections.abc.Collection` of :class:`str`; or
		:data:`None`) optionally contains the path separators to normalize. See
		:func:`.normalize_file` for more information.

		*negate* (:class:`bool` or :data:`None`) is whether to negate the match
		results of the patterns. If :data:`True`, a pattern matching a file will
		exclude the file rather than include it. Default is :data:`None` for
		:data:`False`.

		Returns the matched entries (:class:`~collections.abc.Iterator` of
		:class:`.TreeEntry`).
		"""
		if not _is_iterable(entries):
			raise TypeError(f"entries:{entries!r} is not an iterable.")

		for entry in entries:
			norm_file = normalize_file(entry.path, separators)
			if entry.is_dir() and not norm_file.endswith('/'):
				norm_file += '/'

			include, _index = self._backend.match_file(norm_file)

			if negate:
				include = not include

			if include:
				yield entry

	def match_file(
		self,
		file: StrPath,
		separators: Optional[Collection[str]] = None,
	) -> bool:
		"""
		Matches the file to this path-spec.

		*file* (:class:`str` or :class:`os.PathLike`) is the file path to be matched
		against :attr:`self.patterns <.PathSpec.patterns>`.

		*separators* (:class:`~collections.abc.Collection` of :class:`str`)
		optionally contains the path separators to normalize. See
		:func:`.normalize_file` for more information.

		Returns :data:`True` if *file* matched; otherwise, :data:`False`.
		"""
		norm_file = normalize_file(file, separators)
		include, _index = self._backend.match_file(norm_file)
		return bool(include)

	def match_files(
		self,
		files: Iterable[TStrPath],
		separators: Optional[Collection[str]] = None,
		*,
		negate: Optional[bool] = None,
	) -> Iterator[TStrPath]:
		"""
		Matches the files to this path-spec.

		*files* (:class:`~collections.abc.Iterable` of :class:`str` or
		:class:`os.PathLike`) contains the file paths to be matched against
		:attr:`self.patterns <.PathSpec.patterns>`.

		*separators* (:class:`~collections.abc.Collection` of :class:`str`; or
		:data:`None`) optionally contains the path separators to normalize. See
		:func:`.normalize_file` for more information.

		*negate* (:class:`bool` or :data:`None`) is whether to negate the match
		results of the patterns. If :data:`True`, a pattern matching a file will
		exclude the file rather than include it. Default is :data:`None` for
		:data:`False`.

		Returns the matched files (:class:`~collections.abc.Iterator` of
		:class:`str` or :class:`os.PathLike`).
		"""
		if not _is_iterable(files):
			raise TypeError(f"files:{files!r} is not an iterable.")

		for orig_file in files:
			norm_file = normalize_file(orig_file, separators)
			include, _index = self._backend.match_file(norm_file)

			if negate:
				include = not include

			if include:
				yield orig_file

	def match_tree_entries(
		self,
		root: StrPath,
		on_error: Optional[Callable[[OSError], None]] = None,
		follow_links: Optional[bool] = None,
		*,
		negate: Optional[bool] = None,
	) -> Iterator[TreeEntry]:
		"""
		Walks the specified root path for all files and matches them to this
		path-spec.

		*root* (:class:`str` or :class:`os.PathLike`) is the root directory to
		search.

		*on_error* (:class:`~collections.abc.Callable` or :data:`None`) optionally
		is the error handler for file-system exceptions. It will be called with the
		exception (:exc:`OSError`). Reraise the exception to abort the walk. Default
		is :data:`None` to ignore file-system exceptions.

		*follow_links* (:class:`bool` or :data:`None`) optionally is whether to walk
		symbolic links that resolve to directories. Default is :data:`None` for
		:data:`True`.

		*negate* (:class:`bool` or :data:`None`) is whether to negate the match
		results of the patterns. If :data:`True`, a pattern matching a file will
		exclude the file rather than include it. Default is :data:`None` for
		:data:`False`.

		Returns the matched files (:class:`~collections.abc.Iterator` of
		:class:`.TreeEntry`).
		"""
		entries = util.iter_tree_entries(root, on_error=on_error, follow_links=follow_links)
		yield from self.match_entries(entries, negate=negate)

	# NOTICE: The deprecation warning was only added in 1.0.0 (from 2026-01-05).
	@deprecated((
		"PathSpec.match_tree() is deprecated. Use .match_tree_files() instead."
	))
	def match_tree(self, *args, **kw) -> Iterator[str]:
		"""
		.. version-deprecated:: 0.3.2
			This is an alias for the :meth:`self.match_tree_files <.PathSpec.match_tree_files>`
			method.
		"""
		return self.match_tree_files(*args, **kw)

	def match_tree_files(
		self,
		root: StrPath,
		on_error: Optional[Callable[[OSError], None]] = None,
		follow_links: Optional[bool] = None,
		*,
		negate: Optional[bool] = None,
	) -> Iterator[str]:
		"""
		Walks the specified root path for all files and matches them to this
		path-spec.

		*root* (:class:`str` or :class:`os.PathLike`) is the root directory to
		search for files.

		*on_error* (:class:`~collections.abc.Callable` or :data:`None`) optionally
		is the error handler for file-system exceptions. It will be called with the
		exception (:exc:`OSError`). Reraise the exception to abort the walk. Default
		is :data:`None` to ignore file-system exceptions.

		*follow_links* (:class:`bool` or :data:`None`) optionally is whether to walk
		symbolic links that resolve to directories. Default is :data:`None` for
		:data:`True`.

		*negate* (:class:`bool` or :data:`None`) is whether to negate the match
		results of the patterns. If :data:`True`, a pattern matching a file will
		exclude the file rather than include it. Default is :data:`None` for
		:data:`False`.

		Returns the matched files (:class:`~collections.abc.Iterable` of :class:`str`).
		"""
		files = util.iter_tree_files(root, on_error=on_error, follow_links=follow_links)
		yield from self.match_files(files, negate=negate)
