"""
This module provides versioned pattern checks and resumable checkpoints for
:class:`pathspec.pathspec.PathSpec`.

The implementation deliberately keeps the input source lazy. A chunk of input
is only pulled when the next check result is requested. This makes it possible
to stop halfway through a very large list, publish a new pattern version, and
resume the original list with the version it started with.
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import (
	Iterator,
	Mapping,
	Sequence)
from dataclasses import (
	dataclass,
	field)
from typing import (
	Any,
	Generic,
	Optional)

from .util import (
	CheckResult,
	TStrPath,
	normalize_file)


class PathSpecVersionError(ValueError):
	"""
	Base class for errors caused by an unavailable or inconsistent pattern
	version.
	"""


class VersionReclaimedError(PathSpecVersionError):
	"""
	Raised when a checkpoint refers to a pattern version that has been reclaimed.
	"""


class VersionNotFoundError(VersionReclaimedError):
	"""
	Raised when a requested pattern version is not known by the path-spec.
	"""


class VersionInUseError(PathSpecVersionError):
	"""
	Raised when reclaiming a pattern version that is still in use by a cursor or
	checkpoint.
	"""


class CheckpointError(ValueError):
	"""
	Base class for errors caused by an unavailable or inconsistent checkpoint.
	"""


class CheckpointReleasedError(CheckpointError):
	"""
	Raised when a checkpoint has already been released.
	"""


class SourceReplacedError(CheckpointError):
	"""
	Raised when a checkpoint is resumed against a different, truncated, or
	modified input source.
	"""


class SourceAdvancedError(SourceReplacedError):
	"""
	Raised when a cursor has consumed input beyond the saved checkpoint.
	"""


class PathSpecVersion(object):
	"""
	An immutable pattern version owned by a :class:`~pathspec.pathspec.PathSpec`.

	A version holds the compiled patterns and matching backend that were active
	when it was published. It does not follow later publications.
	"""

	__slots__ = (
		'_backend',
		'_backend_name',
		'_id',
		'_number',
		'_owner',
		'_patterns',
		'_reclaimed',
		'_refs',
	)

	def __init__(
		self,
		owner: Any,
		number: int,
		patterns: Sequence[Any],
		backend: Any,
		backend_name: str,
	) -> None:
		"""
		Initialize the version.

		*owner* is the path-spec that owns this version.

		*number* (:class:`int`) is the version number.

		*patterns* (:class:`~collections.abc.Sequence`) contains the compiled
		patterns.

		*backend* is the matching backend.

		*backend_name* (:class:`str`) is the name of the backend.
		"""
		import weakref

		self._owner = weakref.ref(owner)
		self._id = number
		self._number = number
		self._patterns = tuple(patterns)
		self._backend = backend
		self._backend_name = backend_name
		self._refs = 0
		self._reclaimed = False

	@property
	def id(self) -> int:
		"""
		The numeric version identifier (:class:`int`).
		"""
		return self._id

	@property
	def number(self) -> int:
		"""
		The numeric version identifier (:class:`int`).
		"""
		return self._number

	@property
	def version(self) -> int:
		"""
		The numeric version identifier (:class:`int`).
		"""
		return self._id

	@property
	def name(self) -> str:
		"""
		The display name of the version (:class:`str`).
		"""
		return f"v{self._id}"

	@property
	def label(self) -> str:
		"""
		The display label of the version (:class:`str`).
		"""
		return self.name

	@property
	def patterns(self) -> tuple[Any, ...]:
		"""
		The frozen patterns of this version (:class:`tuple`).
		"""
		return self._patterns

	@property
	def backend(self) -> Any:
		"""
		The matching backend of this version.
		"""
		return self._backend

	@property
	def backend_name(self) -> str:
		"""
		The name of the matching backend (:class:`str`).
		"""
		return self._backend_name

	@property
	def refs(self) -> int:
		"""
		The number of live cursors and checkpoints using this version
		(:class:`int`).
		"""
		return self._refs

	@property
	def refcount(self) -> int:
		"""
		The number of live cursors and checkpoints using this version
		(:class:`int`).
		"""
		return self._refs

	@property
	def reclaimed(self) -> bool:
		"""
		Whether this version has been reclaimed (:class:`bool`).
		"""
		return self._reclaimed

	@property
	def released(self) -> bool:
		"""
		Whether this version has been reclaimed (:class:`bool`).
		"""
		return self._reclaimed

	@property
	def active(self) -> bool:
		"""
		Whether this version is the active version of its path-spec
		(:class:`bool`).
		"""
		owner = self._owner()
		return bool(owner is not None and owner.version is self)

	def match_file(self, file: str) -> tuple[Optional[bool], Optional[int]]:
		"""
		Match a normalized file against this version.

		*file* (:class:`str`) is the normalized file path.

		Returns the include flag and last matched pattern index (:class:`tuple`).
		"""
		if self._reclaimed:
			raise VersionReclaimedError((
				f"pattern version {self.name} has been reclaimed."
			))

		return self._backend.match_file(file)

	def reclaim(self, force: bool = False) -> None:
		"""
		Reclaim this version.

		*force* (:class:`bool`) is whether to reclaim the version even when
		cursors still use it. Default is :data:`False`.
		"""
		owner = self._owner()
		if owner is not None:
			owner.reclaim_version(self, force=force)
		elif self._refs and not force:
			raise VersionInUseError((
				f"pattern version {self.name} is still in use by "
				f"{self._refs} cursor(s)/checkpoint(s)."
			))
		else:
			self._reclaimed = True

	release = reclaim

	def __int__(self) -> int:
		return self._id

	def __index__(self) -> int:
		return self._id

	def __hash__(self) -> int:
		return hash(self._id)

	def __eq__(self, other: object) -> bool:
		if isinstance(other, PathSpecVersion):
			return self._id == other._id
		if isinstance(other, int):
			return self._id == other
		return NotImplemented

	def __repr__(self) -> str:
		return (
			f"{self.__class__.__name__}(id={self._id!r}, "
			f"patterns={len(self._patterns)!r}, "
			f"backend={self._backend_name!r}, "
			f"reclaimed={self._reclaimed!r})"
		)

	def __str__(self) -> str:
		return self.name


class _SourceCursor(object):
	"""
	Counts items pulled from the original source without prefetching.
	"""

	__slots__ = ('_count', '_iterator', '_source')

	def __init__(self, source: Any, iterator: Iterator[Any]) -> None:
		self._source = source
		self._iterator = iterator
		self._count = 0

	@property
	def count(self) -> int:
		return self._count

	@property
	def source(self) -> Any:
		return self._source

	def __iter__(self) -> _SourceCursor:
		return self

	def __next__(self) -> Any:
		item = next(self._iterator)
		self._count += 1
		return item


def _path_digest_update(hasher: Any, path: Any) -> None:
	"""
	Update a digest with an original path.
	"""
	try:
		path_str = os.fspath(path)
	except TypeError:
		path_str = str(path)
	if isinstance(path_str, bytes):
		data = b'b' + path_str
	else:
		data = b's' + path_str.encode('utf-8', 'surrogatepass')
	hasher.update(str(len(data)).encode('ascii') + b':' + data)


class Checkpoint(object):
	"""
	A resumable position in a versioned pattern check.

	A checkpoint records the original input position and path, the source
	identity, the path normalization options, and the exact pattern version used
	for those checks. It remains usable after the iterator that produced it has
	been closed, provided the checkpoint itself has not been released.
	"""

	__slots__ = (
		'_cursor',
		'_file',
		'_owner',
		'_position',
		'_prefix_digest',
		'_released',
		'_separators',
		'_source',
		'_source_is_iterator',
		'_version')

	def __init__(
		self,
		owner: Any,
		version: PathSpecVersion,
		position: int,
		file: Any,
		separators: Optional[tuple[str, ...]],
		source: Any,
		source_is_iterator: bool,
		prefix_digest: Optional[bytes],
		cursor: Optional[_SourceCursor],
	) -> None:
		self._owner = owner
		self._version = version
		self._position = position
		self._file = file
		self._separators = separators
		self._source = source
		self._source_is_iterator = source_is_iterator
		self._prefix_digest = prefix_digest
		self._cursor = cursor
		self._released = False

	@classmethod
	def _acquire(
		cls,
		owner: Any,
		version: PathSpecVersion,
		position: int,
		file: Any,
		separators: Optional[tuple[str, ...]],
		source: Any,
		source_is_iterator: bool,
		prefix_digest: Optional[bytes],
		cursor: Optional[_SourceCursor],
	) -> Checkpoint:
		checkpoint = cls(
			owner, version, position, file, separators, source,
			source_is_iterator, prefix_digest, cursor)
		owner._acquire_version(version)
		return checkpoint

	@property
	def position(self) -> int:
		"""
		The number of source items already checked (:class:`int`). The next
		resumed check reads the item at this zero-based index.
		"""
		return self._position

	@property
	def offset(self) -> int:
		"""
		The number of source items already checked (:class:`int`).
		"""
		return self._position

	@property
	def next_position(self) -> int:
		"""
		The zero-based position of the next source item (:class:`int`).
		"""
		return self._position

	@property
	def next_index(self) -> int:
		"""
		The zero-based index of the next source item (:class:`int`).
		"""
		return self._position

	@property
	def file(self) -> Any:
		"""
		The original path of the last checked item, or :data:`None` at the
		start of a source.
		"""
		return self._file

	@property
	def original_file(self) -> Any:
		"""
		The original path of the last checked item.
		"""
		return self._file

	@property
	def path(self) -> Any:
		"""
		The original path of the last checked item.
		"""
		return self._file

	@property
	def version(self) -> PathSpecVersion:
		"""
		The fixed pattern version used by this checkpoint.
		"""
		return self._version

	@property
	def version_id(self) -> int:
		"""
		The numeric identifier of the fixed pattern version (:class:`int`).
		"""
		return self._version.id

	@property
	def separators(self) -> Optional[tuple[str, ...]]:
		"""
		The frozen path separators used by this checkpoint.
		"""
		return self._separators

	@property
	def source(self) -> Any:
		"""
		The original input source.
		"""
		return self._source

	@property
	def source_id(self) -> int:
		"""
		The identity of the original input source (:class:`int`).
		"""
		return id(self._source)

	@property
	def source_is_iterator(self) -> bool:
		"""
		Whether the source is a one-pass iterator (:class:`bool`).
		"""
		return self._source_is_iterator

	@property
	def released(self) -> bool:
		"""
		Whether this checkpoint has been released (:class:`bool`).
		"""
		return self._released

	@property
	def is_released(self) -> bool:
		"""
		Whether this checkpoint has been released (:class:`bool`).
		"""
		return self._released

	@property
	def spec(self) -> Any:
		"""
		The path-spec that owns this checkpoint.
		"""
		return self._owner

	@property
	def checkpoint(self) -> Checkpoint:
		"""
		A checkpoint can be used directly as a checkpoint.
		"""
		return self

	snapshot = checkpoint

	def __call__(self) -> Checkpoint:
		"""
		Allow ``checkpoint()`` as well as ``checkpoint`` attribute access.
		"""
		return self

	def resume(
		self,
		source: Any = None,
		separators: Optional[Sequence[str]] = None,
	) -> VersionedCheckIterator:
		"""
		Resume checks from this checkpoint.
		"""
		return self._owner.resume(
			self, source=source, separators=separators)

	def release(self) -> None:
		"""
		Release this checkpoint's reference to its pattern version.
		"""
		if self._released:
			return
		self._released = True
		self._owner._release_version_ref(self._version)

	close = release

	def info(self) -> dict[str, Any]:
		"""
		Return a dictionary cross-referencing the original position, path, and
		pattern version.
		"""
		return {
			'position': self._position,
			'file': self._file,
			'version': self._version.id,
			'version_name': self._version.name,
			'separators': self._separators,
			'source_id': id(self._source),
			'released': self._released,
			'reclaimed': self._version.reclaimed,
		}

	to_dict = info

	def __repr__(self) -> str:
		return (
			f"{self.__class__.__name__}(position={self._position!r}, "
			f"file={self._file!r}, version={self._version.name!r}, "
			f"released={self._released!r})"
		)

	def __del__(self) -> None:
		try:
			self.release()
		except Exception:
			pass


@dataclass(frozen=True, eq=False)
class VersionedCheckResult(CheckResult[TStrPath], Generic[TStrPath]):
	"""
	A check result that also identifies the source position and pattern version
	used for the check.
	"""

	version: PathSpecVersion = field(compare=False)
	"""The fixed pattern version used (:class:`PathSpecVersion`)."""

	position: int = field(default=0, compare=False)
	"""The zero-based source position (:class:`int`)."""

	separators: Optional[tuple[str, ...]] = field(
		default=None, compare=False, repr=False)
	"""The frozen path separators used for the check."""

	source: Any = field(default=None, compare=False, repr=False)
	"""The original input source, when the result came from a file iterator."""

	cursor: Any = field(default=None, compare=False, repr=False)
	"""The internal one-pass source cursor, when available."""

	@property
	def version_id(self) -> int:
		"""
		The numeric identifier of the pattern version (:class:`int`).
		"""
		return self.version.id

	@property
	def version_name(self) -> str:
		"""
		The display name of the pattern version (:class:`str`).
		"""
		return self.version.name

	@property
	def checkpoint(self) -> Checkpoint:
		"""
		Create a checkpoint at this result's source position.

		The checkpoint does not carry an input source; pass the source to
		:meth:`PathSpec.resume` when resuming it.
		"""
		owner = self.version._owner()
		if owner is None:
			raise CheckpointError((
				f"the path-spec owning pattern version {self.version.name} "
				f"is no longer available."
			))
		return Checkpoint._acquire(
			owner,
			self.version,
			self.position,
			self.file,
			self.separators,
			self.source,
			isinstance(self.source, Iterator),
			None,
			self.cursor,
		)

	def checkpoint_at(self) -> Checkpoint:
		"""
		Create a checkpoint at this result's source position.
		"""
		return self.checkpoint

	snapshot = checkpoint

	def __eq__(self, other: object) -> bool:
		if isinstance(other, CheckResult):
			return (
				self.file,
				self.include,
				self.index,
			) == (
				other.file,
				other.include,
				other.index,
			)
		return NotImplemented

	def __hash__(self) -> int:
		return hash((self.file, self.include, self.index))


class VersionedCheckIterator(Iterator[VersionedCheckResult[TStrPath]], Generic[TStrPath]):
	"""
	A lazy iterator over versioned path checks.

	The source is pulled exactly one item at a time. Closing this iterator does
	not close the underlying source, so a previously-created checkpoint can
	continue reading it with the original pattern version.
	"""

	__slots__ = (
		'_closed',
		'_cursor',
		'_expected_digest',
		'_file',
		'_hasher',
		'_position',
		'_ref_held',
		'_separators',
		'_source',
		'_source_is_iterator',
		'_skip',
		'_version')

	def __init__(
		self,
		version: PathSpecVersion,
		source: Any,
		iterator: Iterator[Any],
		separators: Optional[tuple[str, ...]],
		*,
		position: int = 0,
		file: Any = None,
		prefix_digest: Optional[bytes] = None,
		cursor: Optional[_SourceCursor] = None,
		skip: int = 0,
		source_is_iterator: Optional[bool] = None,
	) -> None:
		self._version = version
		self._source = source
		if source_is_iterator is None:
			source_is_iterator = isinstance(source, Iterator)
		self._source_is_iterator = source_is_iterator
		self._cursor = cursor if cursor is not None else _SourceCursor(source, iterator)
		self._separators = separators
		self._position = position
		self._file = file
		self._skip = skip
		self._hasher = hashlib.sha256()
		if prefix_digest is not None and skip == 0:
			self._expected_digest = prefix_digest
		else:
			self._expected_digest = prefix_digest
		self._ref_held = True
		self._closed = False

	def __iter__(self) -> VersionedCheckIterator[TStrPath]:
		return self

	def _skip_to_checkpoint(self) -> None:
		while self._skip:
			try:
				item = next(self._cursor)
			except StopIteration:
				raise SourceReplacedError((
					f"input source {id(self._source)} ended before the saved "
					f"checkpoint position {self._position}."
				)) from None
			_path_digest_update(self._hasher, item)
			self._skip -= 1

		if self._expected_digest is not None:
			digest = self._hasher.digest()
			if digest != self._expected_digest:
				raise SourceReplacedError((
					f"input source {id(self._source)} has been replaced: the "
					f"paths before checkpoint position {self._position} do not "
					f"match the saved source."
				))

	def __next__(self) -> VersionedCheckResult[TStrPath]:
		if self._closed:
			raise StopIteration

		if self._skip:
			try:
				self._skip_to_checkpoint()
			except BaseException:
				self._release_ref()
				raise

		try:
			orig_file = next(self._cursor)
		except StopIteration:
			self._release_ref()
			raise
		except BaseException:
			self._release_ref()
			raise

		norm_file = normalize_file(orig_file, self._separators)
		include, index = self._version.match_file(norm_file)
		self._position += 1
		self._file = orig_file
		_path_digest_update(self._hasher, orig_file)

		return VersionedCheckResult(
			orig_file, include, index, self._version, self._position,
			self._separators, self._source, self._cursor)

	@property
	def version(self) -> PathSpecVersion:
		"""
		The fixed pattern version used by this iterator.
		"""
		return self._version

	@property
	def position(self) -> int:
		"""
		The number of items checked so far (:class:`int`).
		"""
		return self._position

	@property
	def file(self) -> Any:
		"""
		The original path of the last checked item.
		"""
		return self._file

	@property
	def checkpoint(self) -> Checkpoint:
		"""
		Create a checkpoint at the current position.

		The checkpoint acquires its own reference to the pattern version, so it
		outlives this iterator.
		"""
		if self._closed:
			raise CheckpointReleasedError(
				"cannot create a checkpoint from a released cursor.")

		owner = self._version._owner()
		if owner is None:
			raise CheckpointError((
				f"the path-spec owning pattern version {self._version.name} "
				f"is no longer available."
			))
		return Checkpoint._acquire(
			owner,
			self._version,
			self._position,
			self._file,
			self._separators,
			self._source,
			self._source_is_iterator,
			self._hasher.copy().digest(),
			self._cursor if self._source_is_iterator else None,
		)

	snapshot = checkpoint

	def checkpoint_at(self) -> Checkpoint:
		"""
		Create a checkpoint at the current position.
		"""
		return self.checkpoint

	def resume(
		self,
		checkpoint: Optional[Checkpoint] = None,
		source: Any = None,
		separators: Optional[Sequence[str]] = None,
	) -> VersionedCheckIterator[TStrPath]:
		"""
		Resume from *checkpoint*, or from this iterator's current checkpoint.
		"""
		owner = self._version._owner()
		if owner is None:
			raise CheckpointError((
				f"the path-spec owning pattern version {self._version.name} "
				f"is no longer available."
			))
		if checkpoint is None:
			checkpoint = self.checkpoint
		return owner.resume(
			checkpoint,
			source=source,
			separators=separators,
		)

	resume_at = resume

	def close(self) -> None:
		"""
		Release this cursor's pattern version reference.

		The underlying source is intentionally left open so an existing
		checkpoint can continue it.
		"""
		if self._closed:
			return
		self._closed = True
		self._release_ref()

	def _release_ref(self) -> None:
		"""
		Release this cursor's single pattern version reference once.
		"""
		if not self._ref_held:
			return
		self._ref_held = False
		owner = self._version._owner()
		if owner is not None:
			owner._release_version_ref(self._version)

	release = close

	def __enter__(self) -> VersionedCheckIterator[TStrPath]:
		return self

	def __exit__(self, *args: Any) -> None:
		self.close()

	def __del__(self) -> None:
		try:
			self.close()
		except Exception:
			pass


def coerce_checkpoint(value: Any, owner: Any = None) -> Checkpoint:
	"""
	Coerce a checkpoint-like value into a :class:`Checkpoint`.

	This accepts checkpoints, mappings, and ``(version, position, source,
	separators)`` tuples so callers can persist the public data they need.
	"""
	if isinstance(value, Checkpoint):
		return value

	if isinstance(value, Mapping):
		version = value.get('version', value.get('version_id'))
		position = value.get('position', value.get('offset', 0))
		file = value.get('file', value.get('original_file'))
		source = value.get('source')
		separators = value.get('separators')
		if version is None:
			raise CheckpointError("checkpoint mapping is missing a version.")
		owner = value.get('owner', value.get('spec', owner))
		if owner is None:
			raise CheckpointError("checkpoint mapping is missing its path-spec.")
		return owner._checkpoint_from_data(
			version, position, file, separators, source)

	if isinstance(value, tuple):
		if len(value) < 2:
			raise CheckpointError(
				"checkpoint tuple must contain at least (version, position).")
		version, position, *rest = value
		file = rest[0] if len(rest) > 0 else None
		source = rest[1] if len(rest) > 1 else None
		separators = rest[2] if len(rest) > 2 else None
		if len(rest) > 3 and callable(getattr(rest[3], '_checkpoint_from_data', None)):
			tuple_owner = rest[3]
			owner = tuple_owner
		elif owner is None:
			raise CheckpointError(
				"checkpoint tuple must be resumed through its path-spec.")
		return owner._checkpoint_from_data(
			version, position, file, separators, source)

	raise CheckpointError(f"{type(value).__name__} is not a checkpoint.")


# Common aliases used by clients that use different terminology.
PathSpecCheckpoint = Checkpoint
VersionedCheckpoint = Checkpoint
CheckpointToken = Checkpoint
PathSpecRevision = PathSpecVersion
Revision = PathSpecVersion
PathSpecCheckIterator = VersionedCheckIterator
CheckIterator = VersionedCheckIterator
StaleCheckpointError = CheckpointError
SourceChangedError = SourceReplacedError
VersionUnavailableError = VersionReclaimedError
CursorReleasedError = CheckpointReleasedError

__all__ = [
	'CheckIterator',
	'Checkpoint',
	'CheckpointError',
	'CheckpointReleasedError',
	'CheckpointToken',
	'CursorReleasedError',
	'PathSpecCheckIterator',
	'PathSpecCheckpoint',
	'PathSpecRevision',
	'PathSpecVersion',
	'PathSpecVersionError',
	'Revision',
	'SourceAdvancedError',
	'SourceChangedError',
	'SourceReplacedError',
	'StaleCheckpointError',
	'VersionInUseError',
	'VersionNotFoundError',
	'VersionReclaimedError',
	'VersionUnavailableError',
	'VersionedCheckIterator',
	'VersionedCheckResult',
	'VersionedCheckpoint',
]
