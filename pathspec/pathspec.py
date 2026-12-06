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
from pathspec.versioned import (
	Checkpoint,
	CheckpointError,
	CheckpointReleasedError,
	PathSpecCheckpoint,
	PathSpecVersion,
	SourceAdvancedError,
	SourceReplacedError,
	VersionInUseError,
	VersionNotFoundError,
	VersionReclaimedError,
	VersionedCheckIterator,
	VersionedCheckResult,
	_SourceCursor,
	coerce_checkpoint)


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

		self._versions: dict[int, PathSpecVersion] = {}
		"""
		*_versions* (:class:`dict`) maps each published version identifier to its
		:class:`PathSpecVersion`.
		"""

		self._next_version_id: int = 1
		"""
		*_next_version_id* (:class:`int`) is the next version identifier to assign.
		"""

		self._active_version: PathSpecVersion = self._create_version(
			use_patterns, use_backend, backend_name)
		"""
		*_active_version* (:class:`PathSpecVersion`) is the version used by new
		checks.
		"""

		self._pattern_factory: Optional[Callable[[AnyStr], Pattern]] = None
		"""
		*_pattern_factory* is the factory used by :meth:`.from_lines`, if any.
		"""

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
			return self.__class__([*self.patterns, *other.patterns], backend=self._backend_name)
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
			self.publish(other, backend=self._backend_name)
			return self
		elif _is_iterable(other):
			self.publish(other, backend=self._backend_name)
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
	def version(self) -> PathSpecVersion:
		"""
		The active pattern version used by new checks
		(:class:`PathSpecVersion`).
		"""
		return self._active_version

	@property
	def active_version(self) -> PathSpecVersion:
		"""
		The active pattern version used by new checks
		(:class:`PathSpecVersion`).
		"""
		return self._active_version

	@property
	def current_version(self) -> PathSpecVersion:
		"""
		The active pattern version used by new checks
		(:class:`PathSpecVersion`).
		"""
		return self._active_version

	@property
	def versions(self) -> tuple[PathSpecVersion, ...]:
		"""
		All known pattern versions in publication order
		(:class:`tuple` of :class:`PathSpecVersion`).
		"""
		return tuple(
			version
			for _version_id, version in sorted(self._versions.items())
		)

	@property
	def live_versions(self) -> tuple[PathSpecVersion, ...]:
		"""
		Pattern versions that have not been reclaimed
		(:class:`tuple` of :class:`PathSpecVersion`).
		"""
		return tuple(
			version for version in self.versions if not version.reclaimed
		)

	def get_version(
		self,
		version: Union[int, str, PathSpecVersion, None],
	) -> PathSpecVersion:
		"""
		Resolve a version identifier or object.

		*version* may be :data:`None` for the active version, a version object,
		a numeric identifier, or a name such as ``"v2"``.

		Returns the resolved :class:`PathSpecVersion`.
		"""
		if version is None:
			return self._active_version

		if isinstance(version, Checkpoint):
			version = version.version

		if isinstance(version, PathSpecVersion):
			version_id = version.id
		elif isinstance(version, bool):
			version_id = self._active_version.id
		elif isinstance(version, int):
			version_id = version
		elif isinstance(version, str):
			name = version.strip()
			if name.startswith(('v', 'V')):
				name = name[1:]
			try:
				version_id = int(name)
			except ValueError:
				raise VersionNotFoundError((
					f"pattern version {version!r} is not known."
				)) from None
		else:
			raise TypeError((
				f"version:{version!r} is not a pattern version identifier."
			))

		resolved = self._versions.get(version_id)
		if resolved is None:
			raise VersionNotFoundError((
				f"pattern version v{version_id} is not known by this path-spec."
			))
		if resolved.reclaimed:
			raise VersionReclaimedError((
				f"pattern version {resolved.name} has been reclaimed and cannot "
				f"be used for new checks."
			))
		return resolved

	def _create_version(
		self,
		patterns: Sequence[Pattern],
		backend: _Backend,
		backend_name: BackendNamesHint,
	) -> PathSpecVersion:
		"""
		Create and register a new pattern version.
		"""
		version_id = self._next_version_id
		self._next_version_id += 1
		version = PathSpecVersion(
			self, version_id, patterns, backend, backend_name)
		self._versions[version_id] = version
		return version

	def _acquire_version(self, version: PathSpecVersion) -> None:
		"""
		Acquire one reference to a pattern version.
		"""
		if version.reclaimed:
			raise VersionReclaimedError((
				f"pattern version {version.name} has been reclaimed."
			))
		version._refs += 1

	def _release_version_ref(self, version: PathSpecVersion) -> None:
		"""
		Release one reference to a pattern version.

		An obsolete version is reclaimed only after its last cursor/checkpoint is
		released. The active version is retained until a later version supersedes
		it.
		"""
		if version._refs > 0:
			version._refs -= 1
		if (
			version._refs == 0
			and version is not self._active_version
			and not version.reclaimed
		):
			version._reclaimed = True

	def reclaim_version(
		self,
		version: Union[int, str, PathSpecVersion],
		force: bool = False,
	) -> PathSpecVersion:
		"""
		Reclaim a pattern version.

		*version* is the version to reclaim.

		*force* (:class:`bool`) is whether to reclaim the version even while
		cursors or checkpoints still use it. Default is :data:`False`.

		Returns the reclaimed version.
		"""
		if isinstance(version, PathSpecVersion):
			resolved = version
		elif isinstance(version, int):
			resolved = self._versions.get(version)
		elif isinstance(version, str):
			name = version.strip()
			if name.startswith(('v', 'V')):
				name = name[1:]
			try:
				resolved = self._versions.get(int(name))
			except ValueError:
				resolved = None
		else:
			raise TypeError((
				f"version:{version!r} is not a pattern version identifier."
			))

		if resolved is None:
			raise VersionNotFoundError((
				f"pattern version {version!r} is not known by this path-spec."
			))
		if resolved.reclaimed:
			return resolved
		if resolved is self._active_version:
			raise VersionInUseError((
				f"pattern version {resolved.name} is active and cannot be "
				f"reclaimed."
			))
		if resolved._refs and not force:
			raise VersionInUseError((
				f"pattern version {resolved.name} is still in use by "
				f"{resolved._refs} cursor(s)/checkpoint(s)."
			))
		resolved._reclaimed = True
		return resolved

	retire_version = reclaim_version
	release_version = reclaim_version

	def _resolve_publish_patterns(
		self,
		patterns: Optional[Union[PathSpec, Sequence[TPattern], Iterable[TPattern], Iterable[AnyStr]]],
		lines: Optional[Iterable[AnyStr]],
		pattern_factory: Optional[Union[str, type[Pattern], Callable[[AnyStr], Pattern]]],
	) -> list[Pattern]:
		"""
		Resolve the patterns supplied to :meth:`.publish`.
		"""
		if lines is not None:
			if patterns is not None:
				raise TypeError("publish() accepts either patterns or lines, not both.")
			source: Iterable[AnyStr] = lines
		else:
			if patterns is None:
				return []
			if isinstance(patterns, PathSpec):
				return list(patterns.patterns)
			if isinstance(patterns, (str, bytes)):
				source = [patterns]
			else:
				source = cast(Iterable[Any], patterns)

		use_factory: Callable[[AnyStr], Pattern]
		if pattern_factory is None:
			use_factory = self._pattern_factory or self._default_pattern_factory()
		elif isinstance(pattern_factory, str):
			use_factory = util.lookup_pattern(pattern_factory)  # type: ignore[assignment]
		elif callable(pattern_factory):
			use_factory = pattern_factory  # type: ignore[assignment]
		else:
			raise TypeError(f"pattern_factory:{pattern_factory!r} is not callable.")

		resolved: list[Pattern] = []
		for item in source:
			if isinstance(item, Pattern):
				resolved.append(item)
				continue
			if item:
				resolved.append(use_factory(item))  # type: ignore[arg-type]
		return resolved

	def _default_pattern_factory(self) -> Callable[[AnyStr], Pattern]:
		"""
		Return the default line-to-pattern factory for this path-spec class.
		"""
		return GitIgnoreBasicPattern  # type: ignore[return-value]

	def publish(
		self,
		patterns: Optional[Union[PathSpec, Sequence[TPattern], Iterable[TPattern], Iterable[AnyStr]]] = None,
		*,
		lines: Optional[Iterable[AnyStr]] = None,
		pattern_factory: Optional[Union[str, type[Pattern], Callable[[AnyStr], Pattern]]] = None,
		backend: Union[BackendNamesHint, str, None] = None,
	) -> PathSpecVersion:
		"""
		Publish a new pattern version.

		*patterns* may be another :class:`PathSpec`, compiled patterns, or pattern
		lines. The new patterns are appended to the current patterns, preserving
		the existing append/negation semantics of ``+=``.

		*lines* may be used instead of *patterns*.

		*pattern_factory* optionally compiles uncompiled lines.

		*backend* is the matching backend for the new version. Default is
		:data:`None` for the current backend name.

		Returns the newly published :class:`PathSpecVersion`.
		"""
		if backend is None:
			backend_name = self._backend_name
		else:
			backend_name = cast(BackendNamesHint, backend)

		new_patterns = [
			*self.patterns,
			*self._resolve_publish_patterns(patterns, lines, pattern_factory),
		]
		new_backend = self._make_backend(backend_name, new_patterns)

		old_version = self._active_version
		self.patterns = new_patterns
		self._backend = new_backend
		self._backend_name = backend_name
		self._active_version = self._create_version(
			new_patterns, new_backend, backend_name)
		if old_version._refs == 0 and not old_version.reclaimed:
			old_version._reclaimed = True
		return self._active_version

	def _checkpoint_from_data(
		self,
		version: Union[int, str, PathSpecVersion],
		position: int,
		file: Any,
		separators: Optional[Sequence[str]],
		source: Any,
	) -> Checkpoint:
		"""
		Recreate a checkpoint from persisted public data.
		"""
		resolved = self.get_version(version)
		if position < 0:
			raise CheckpointError("checkpoint position cannot be negative.")
		frozen_separators = (
			tuple(separators) if separators is not None else None)
		return Checkpoint._acquire(
			self,
			resolved,
			position,
			file,
			frozen_separators,
			source,
			isinstance(source, Iterator),
			None,
			None,
		)

	def check_file(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
	) -> CheckResult[TStrPath]:
		"""
		Check the files against this path-spec.

		*file* (:class:`str` or :class:`os.PathLike`) is the file path to be matched
		against :attr:`self.patterns <.PathSpec.patterns>` using the active
		backend at call time.

		*separators* (:class:`~collections.abc.Collection` of :class:`str`; or
		:data:`None`) optionally contains the path separators to normalize. See
		:func:`.normalize_file` for more information.

		Returns the file check result (:class:`.CheckResult`).
		"""
		norm_file = normalize_file(file, separators)
		include, index = self._backend.match_file(norm_file)
		return CheckResult(file, include, index)

	def check_file_versioned(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
		*,
		version: Union[int, str, PathSpecVersion, Checkpoint, None] = None,
		position: Optional[int] = None,
	) -> VersionedCheckResult[TStrPath]:
		"""
		Check a single file with an explicit pattern version.
		"""
		use_version = self.get_version(version)
		norm_file = normalize_file(file, separators)
		include, index = use_version.match_file(norm_file)
		frozen_separators = (
			tuple(separators) if separators is not None else None)
		return VersionedCheckResult(
			file,
			include,
			index,
			use_version,
			position if position is not None else 0,
			frozen_separators,
		)

	def check_files(
		self,
		files: Optional[Iterable[TStrPath]] = None,
		separators: Optional[Collection[str]] = None,
		*,
		version: Union[int, str, PathSpecVersion, Checkpoint, None] = None,
		checkpoint: Optional[Union[Checkpoint, Mapping[str, Any], tuple[Any, ...]]] = None,
		versioned: Optional[bool] = None,
		fixed: Union[bool, int, str, PathSpecVersion, None] = None,
		pinned: Union[bool, int, str, PathSpecVersion, None] = None,
		revision: Union[bool, int, str, PathSpecVersion, None] = None,
		fixed_version: Union[bool, int, str, PathSpecVersion, None] = None,
		pin: Union[bool, int, str, PathSpecVersion, None] = None,
		snapshot: Union[bool, int, str, PathSpecVersion, None] = None,
		start: Optional[int] = None,
		position: Optional[int] = None,
		offset: Optional[int] = None,
	) -> Iterator[VersionedCheckResult[TStrPath]]:
		"""
		Check the files against this path-spec.

		*files* (:class:`~collections.abc.Iterable` of :class:`str` or
		:class:`os.PathLike`) contains the file paths to be checked against
		:attr:`self.patterns <.PathSpec.patterns>`.

		*separators* (:class:`~collections.abc.Collection` of :class:`str`; or
		:data:`None`) optionally contains the path separators to normalize. See
		:func:`.normalize_file` for more information.

		*version* optionally selects a fixed pattern version. Default is
		:data:`None`; without this parameter or ``versioned=True``, the
		original live iterator is returned. When a version is selected, the
		iterator pins that version for its whole lifetime.

		*checkpoint* optionally resumes from a saved checkpoint.

		*versioned*, *version*, or one of the versioned-entry aliases selects
		the fixed-version iterator. Without one of those explicit entries, the
		original live-backend iterator is returned unchanged.

		Returns an :class:`~collections.abc.Iterator` yielding each file check
		result (:class:`.CheckResult`).
		"""
		if checkpoint is None and isinstance(version, Checkpoint):
			checkpoint = version
			version = None

		if checkpoint is not None:
			return self.resume(checkpoint, files, separators=separators)

		if files is None:
			raise TypeError("files must be supplied when not resuming a checkpoint.")

		for explicit_false in (fixed, pinned, pin, snapshot):
			if explicit_false is False:
				versioned = False

		if versioned is False:
			return self._check_files_legacy(files, separators)

		if version is None:
			for candidate in (
				revision, fixed_version, fixed, pinned, pin, snapshot):
				if candidate is None or isinstance(candidate, bool):
					continue
				version = candidate
				break

		if start is None:
			start = position if position is not None else offset

		explicit_versioned_entry = (
			versioned is True
			or version is not None
			or fixed is True
			or pinned is True
			or pin is True
			or snapshot is True
			or revision is not None
			or fixed_version is not None
		)
		if not explicit_versioned_entry:
			return self._check_files_legacy(files, separators)

		return self._check_files_versioned(
			files,
			separators,
			version=version,
			start=start,
		)

	def _check_files_legacy(
		self,
		files: Iterable[TStrPath],
		separators: Optional[Collection[str]] = None,
	) -> Iterator[CheckResult[TStrPath]]:
		"""
		The original lazy iterator that evaluates every item against the
		backend active when that item is read.
		"""
		if not _is_iterable(files):
			raise TypeError(f"files:{files!r} is not an iterable.")
		for orig_file in files:
			norm_file = normalize_file(orig_file, separators)
			include, index = self._backend.match_file(norm_file)
			yield CheckResult(orig_file, include, index)

	def _check_files_versioned(
		self,
		files: Iterable[TStrPath],
		separators: Optional[Collection[str]] = None,
		*,
		version: Union[int, str, PathSpecVersion, Checkpoint, None] = None,
		start: Optional[int] = None,
	) -> VersionedCheckIterator[TStrPath]:
		"""
		Create a lazy iterator pinned to one published pattern version.
		"""
		use_version = self.get_version(version)
		self._acquire_version(use_version)
		frozen_separators = (
			tuple(separators) if separators is not None else None)
		if start is not None:
			if start < 0:
				self._release_version_ref(use_version)
				raise ValueError("start cannot be negative.")
			source_is_iterator = isinstance(files, Iterator)
			return VersionedCheckIterator(
				use_version,
				files,
				iter(files),
				frozen_separators,
				position=start,
				skip=0 if source_is_iterator else start,
				source_is_iterator=source_is_iterator,
			)
		return VersionedCheckIterator(
			use_version,
			files,
			iter(files),
			frozen_separators,
		)

	def resume(
		self,
		checkpoint: Union[Checkpoint, Mapping[str, Any], tuple[Any, ...]],
		source: Optional[Iterable[TStrPath]] = None,
		separators: Optional[Collection[str]] = None,
	) -> VersionedCheckIterator[TStrPath]:
		"""
		Resume checks from a saved checkpoint.

		*source* may be omitted to continue the original source. If supplied, it
		must be the same source object as the one recorded by the checkpoint.

		The pattern version and path separators are always taken from the
		checkpoint.
		"""
		use_checkpoint = coerce_checkpoint(checkpoint, owner=self)
		if not isinstance(use_checkpoint, Checkpoint):
			raise CheckpointError(f"{checkpoint!r} is not a checkpoint.")
		if use_checkpoint.spec is not self:
			raise CheckpointError((
				"checkpoint belongs to a different path-spec."
			))

		use_version = use_checkpoint.version
		if use_version.reclaimed:
			raise VersionReclaimedError((
				f"pattern version {use_version.name} used by checkpoint at "
				f"position {use_checkpoint.position} has been reclaimed."
			))
		if use_checkpoint.released:
			raise CheckpointReleasedError((
				f"checkpoint at position {use_checkpoint.position} has already "
				f"been released."
			))

		if separators is not None and tuple(separators) != use_checkpoint.separators:
			raise CheckpointError((
				"the checkpoint was created with different path separators; "
				"resume must keep the original path format."
			))

		original_source = use_checkpoint.source
		if original_source is None:
			if source is None:
				raise CheckpointError(
					"checkpoint does not contain an input source.")
		elif source is None:
			source = original_source
		elif source is not original_source:
			raise SourceReplacedError((
				f"input source {id(original_source)} has been replaced by "
				f"{id(source)} at checkpoint position "
				f"{use_checkpoint.position}."
			))

		self._acquire_version(use_version)

		if use_checkpoint.source_is_iterator:
			cursor = use_checkpoint._cursor
			if cursor is None:
				cursor = _SourceCursor(source, iter(source))
				skip = use_checkpoint.position
				if cursor.count > use_checkpoint.position:
					raise SourceAdvancedError((
						f"input source {id(source)} has advanced beyond the "
						f"saved checkpoint position {use_checkpoint.position}."
					))
			else:
				skip = 0
				if cursor.count > use_checkpoint.position:
					self._release_version_ref(use_version)
					raise SourceAdvancedError((
						f"input source {id(source)} has advanced beyond the "
						f"saved checkpoint position {use_checkpoint.position}."
					))
			iterator = VersionedCheckIterator(
				use_version,
				source,
				iter(source),
				use_checkpoint.separators,
				position=use_checkpoint.position,
				file=use_checkpoint.file,
				prefix_digest=use_checkpoint._prefix_digest,
				cursor=cursor,
				skip=skip,
				source_is_iterator=True,
			)
		else:
			iterator = VersionedCheckIterator(
				use_version,
				source,
				iter(source),
				use_checkpoint.separators,
				position=use_checkpoint.position,
				file=use_checkpoint.file,
				prefix_digest=use_checkpoint._prefix_digest,
				skip=use_checkpoint.position,
				source_is_iterator=False,
			)
		return iterator

	resume_check_files = resume
	continue_check_files = resume
	check_files_from_checkpoint = resume
	check_files_from = resume

	def release(
		self,
		cursor: Any,
		*,
		force_version: bool = False,
	) -> None:
		"""
		Release a cursor, checkpoint, or pattern version.

		Releasing a cursor or checkpoint only drops this user's version
		reference. A version still used by another cursor or checkpoint remains
		available to that user.
		"""
		if isinstance(cursor, Checkpoint):
			cursor.release()
		elif isinstance(cursor, VersionedCheckIterator):
			cursor.close()
		elif isinstance(cursor, PathSpecVersion):
			self.reclaim_version(cursor, force=force_version)
		else:
			release = getattr(cursor, 'release', None)
			if callable(release):
				release()
			else:
				raise TypeError(f"{cursor!r} is not a releasable cursor.")

	release_cursor = release
	release_checkpoint = release

	def check_files_versioned(
		self,
		files: Optional[Iterable[TStrPath]] = None,
		separators: Optional[Collection[str]] = None,
		*,
		version: Union[int, str, PathSpecVersion, Checkpoint, None] = None,
		**kwargs: Any,
	) -> VersionedCheckIterator[TStrPath]:
		"""
		Check files with a fixed pattern version.
		"""
		if files is None:
			raise TypeError("files must be supplied to check_files_versioned().")
		return self._check_files_versioned(
			files,
			separators,
			version=version,
		)

	check_files_pinned = check_files_versioned
	check_files_snapshot = check_files_versioned
	iter_check_files = check_files_versioned
	versioned_check_files = check_files_versioned
	check_files_fixed = check_files_versioned
	check_files_fixed_version = check_files_versioned
	check_files_with_version = check_files_versioned
	check_files_at_version = check_files_versioned
	iter_check_files_versioned = check_files_versioned

	publish_version = publish
	new_version = publish

	check_files_resumable = check_files_versioned
	resumable_check_files = check_files_versioned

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

		patterns = [use_factory(__line) for __line in lines if __line]  # type: ignore[arg-type]
		self = cls(patterns, backend=backend, _test_backend_factory=_test_backend_factory)
		self._pattern_factory = use_factory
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


class VersionedPathSpec(PathSpec[TPattern_co]):
	"""
	A convenience subclass whose checks are explicitly versioned.

	Plain :meth:`PathSpec.check_files` keeps its original live-backend behavior.
	Calling :meth:`check_files` on this subclass selects the fixed-version entry
	by default, while :meth:`PathSpec.check_files_versioned` remains available
	on every :class:`PathSpec`.
	"""

	def check_files(
		self,
		files: Optional[Iterable[TStrPath]] = None,
		separators: Optional[Collection[str]] = None,
		*,
		version: Union[int, str, PathSpecVersion, Checkpoint, None] = None,
		checkpoint: Optional[Union[Checkpoint, Mapping[str, Any], tuple[Any, ...]]] = None,
		**kwargs: Any,
	) -> Iterator[CheckResult[TStrPath]]:
		if checkpoint is None and version is None:
			return self.check_files_versioned(files, separators, **kwargs)
		return super().check_files(
			files,
			separators,
			version=version,
			checkpoint=checkpoint,
			**kwargs,
		)

	def check_file(
		self,
		file: TStrPath,
		separators: Optional[Collection[str]] = None,
		*,
		version: Union[int, str, PathSpecVersion, Checkpoint, None] = None,
		position: Optional[int] = None,
	) -> VersionedCheckResult[TStrPath]:
		return self.check_file_versioned(
			file,
			separators,
			version=version,
			position=position,
		)


FixedVersionPathSpec = VersionedPathSpec
