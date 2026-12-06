"""
This module provides the hybrid backend which splits patterns between a native
backend and the simple backend.

WARNING: The *pathspec._backends* package is not part of the public API. Its
contents and structure are likely to change.
"""

import warnings
from collections.abc import (
	Sequence)
from typing import (
	Callable,  # Replaced by `collections.abc.Callable` in 3.9.2.
	Optional,  # Replaced by `X | None` in 3.10.
	Protocol,
	TypeVar,
	cast)

from pathspec.backend import (
	_Backend,
	_PatternRejectedError)
from pathspec.pattern import (
	Pattern,
	RegexPattern)
from pathspec._typing import (
	override)  # Added in 3.12.

from ._utils import (
	native_incompatibility_reason)
from .simple.gitignore import (
	SimpleGiBackend)
from .simple.pathspec import (
	SimplePsBackend)

_NULL_PATTERN = RegexPattern(None)
"""
The placeholder used to keep the original pattern indices when a pattern is
assigned to the other backend.
"""

_TBackend = TypeVar("_TBackend")


class _GiGroupsBackend(Protocol):
	"""
	Structural type for the gitignore backends which resolve the directory and
	file matches separately.
	"""

	def _match_groups(
		self, file: str,
	) -> tuple[Optional[bool], Optional[int], Optional[bool], Optional[int]]:
		...


class HybridPsBackend(_Backend):
	"""
	The :class:`HybridPsBackend` class is used by
	:class:`~pathspec.pathspec.PathSpec` to match the patterns a native backend
	supports with that backend, and the remaining patterns with the simple
	backend, without changing the match results.
	"""

	def __init__(
		self,
		native_backend: _Backend,
		simple_backend: _Backend,
		fallback_reasons: dict[int, str],
	) -> None:
		"""
		Initialize the :class:`HybridPsBackend` instance.

		*native_backend* (:class:`._Backend`) matches the native-compatible
		patterns.

		*simple_backend* (:class:`._Backend`) matches the remaining patterns.

		*fallback_reasons* (:class:`dict` of :class:`int` to :class:`str`)
		explains why each pattern index is matched by the simple backend.
		"""
		self._native: _Backend = native_backend
		"""
		*_native* (:class:`._Backend`) matches the native-compatible patterns.
		"""

		self._simple: _Backend = simple_backend
		"""
		*_simple* (:class:`._Backend`) matches the remaining patterns.
		"""

		self.fallback_reasons: dict[int, str] = fallback_reasons
		"""
		*fallback_reasons* (:class:`dict` of :class:`int` to :class:`str`)
		explains why each pattern index is matched by the simple backend.
		"""

	@override
	def match_file(self, file: str) -> tuple[Optional[bool], Optional[int]]:
		"""
		Check the file against the patterns.

		*file* (:class:`str`) is the normalized file path to check.

		Returns a :class:`tuple` containing whether to include *file* (:class:`bool`
		or :data:`None`), and the index of the last matched pattern (:class:`int` or
		:data:`None`).
		"""
		# The last matched pattern takes precedence. Each backend reports the
		# last pattern it matched, so the higher index wins.
		native_include, native_index = self._native.match_file(file)
		simple_include, simple_index = self._simple.match_file(file)
		if native_index is None:
			return (simple_include, simple_index)
		elif simple_index is None or native_index > simple_index:
			return (native_include, native_index)
		else:
			return (simple_include, simple_index)


class HybridGiBackend(_Backend):
	"""
	The :class:`HybridGiBackend` class is used by
	:class:`~pathspec.gitignore.GitIgnoreSpec` to match the patterns a native
	backend supports with that backend, and the remaining patterns with the
	simple backend, without changing the match results. The directory and file
	matches are resolved across both backends so that one backend can decide an
	ancestor directory while the other decides the file.
	"""

	def __init__(
		self,
		native_backend: _GiGroupsBackend,
		simple_backend: SimpleGiBackend,
		fallback_reasons: dict[int, str],
	) -> None:
		"""
		Initialize the :class:`HybridGiBackend` instance.

		*native_backend* matches the native-compatible patterns. It must
		implement :meth:`_match_groups` like :class:`.SimpleGiBackend`.

		*simple_backend* (:class:`.SimpleGiBackend`) matches the remaining
		patterns.

		*fallback_reasons* (:class:`dict` of :class:`int` to :class:`str`)
		explains why each pattern index is matched by the simple backend.
		"""
		self._native: _GiGroupsBackend = native_backend
		"""
		*_native* matches the native-compatible patterns.
		"""

		self._simple: SimpleGiBackend = simple_backend
		"""
		*_simple* (:class:`.SimpleGiBackend`) matches the remaining patterns.
		"""

		self.fallback_reasons: dict[int, str] = fallback_reasons
		"""
		*fallback_reasons* (:class:`dict` of :class:`int` to :class:`str`)
		explains why each pattern index is matched by the simple backend.
		"""

	@override
	def match_file(self, file: str) -> tuple[Optional[bool], Optional[int]]:
		"""
		Check the file against the patterns.

		*file* (:class:`str`) is the normalized file path to check.

		Returns a :class:`tuple` containing whether to include *file* (:class:`bool`
		or :data:`None`), and the index of the last matched pattern (:class:`int` or
		:data:`None`).
		"""
		return self._match(file, check_ancestors=True)

	def _match(
		self, file: str, check_ancestors: bool,
	) -> tuple[Optional[bool], Optional[int]]:
		"""
		Implements :meth:`match_file`. *check_ancestors* (:class:`bool`) is
		whether to ask if an ancestor directory of *file* is excluded; see
		:meth:`_match_ancestor` for why it can be skipped.
		"""
		dir_include, dir_index, file_include, file_index = self._match_groups(file)

		if check_ancestors and (dir_include is not None or file_include is not None):
			# Neither file nor directory negations override an excluded ancestor.
			# Some patterns (e.g. "a/**") match without a directory marker.
			ancestor_index = self._match_ancestor(file)
			if ancestor_index is not None:
				return (True, ancestor_index)

		if file_include is not None:
			return (file_include, file_index)
		elif dir_include:
			# An ancestor matched an exclude pattern, but the spec as a whole
			# re-includes that ancestor, so the rule does not apply.
			return (None, None)
		else:
			return (dir_include, dir_index)

	def _match_groups(
		self, file: str,
	) -> tuple[Optional[bool], Optional[int], Optional[bool], Optional[int]]:
		"""
		Resolve the directory and file matches of *file* separately, combining
		the matches of both backends. The last matched pattern takes precedence
		within each group, so the higher index wins.

		*file* (:class:`str`) is the normalized file path to check.

		Returns a :class:`tuple` containing whether to include *file* by a
		directory pattern (:class:`bool` or :data:`None`), the directory pattern
		index (:class:`int` or :data:`None`), whether to include *file* by a file
		pattern (:class:`bool` or :data:`None`), and the file pattern index
		(:class:`int` or :data:`None`).
		"""
		native_groups = self._native._match_groups(file)
		simple_groups = self._simple._match_groups(file)
		dir_include, dir_index = _merge_groups(
			native_groups[0], native_groups[1],
			simple_groups[0], simple_groups[1],
		)
		file_include, file_index = _merge_groups(
			native_groups[2], native_groups[3],
			simple_groups[2], simple_groups[3],
		)
		return (dir_include, dir_index, file_include, file_index)

	def _match_ancestor(self, file: str) -> Optional[int]:
		"""
		Return the excluding pattern index for a strict ancestor, or :data:`None`.
		Git stops descending at the first excluded directory, so the ancestors are
		asked outermost first, each as a directory query (trailing slash included).
		By the time an ancestor is asked, every ancestor above it is known not to
		be excluded, so it is matched without checking its own ancestors again;
		otherwise each level re-asks all the levels above it and the work grows
		exponentially with depth.
		"""
		index = file.find('/')
		while index != -1 and index + 1 < len(file):
			ancestor_include, ancestor_index = self._match(
				file[:index + 1], check_ancestors=False,
			)
			if ancestor_include:
				return ancestor_index
			index = file.find('/', index + 1)

		return None


def _merge_groups(
	a_include: Optional[bool],
	a_index: Optional[int],
	b_include: Optional[bool],
	b_index: Optional[int],
) -> tuple[Optional[bool], Optional[int]]:
	"""
	Merge the same match group resolved by two backends. The last matched
	pattern takes precedence, so the higher index wins.
	"""
	if a_index is None:
		return (b_include, b_index)
	elif b_index is None or a_index > b_index:
		return (a_include, a_index)
	else:
		return (b_include, b_index)


def make_hybrid_ps_backend(
	backend_name: str,
	native_backend_type: Callable[[Sequence[RegexPattern]], _Backend],
	patterns: Sequence[Pattern],
) -> _Backend:
	"""
	Create the hybrid backend for :class:`~pathspec.pathspec.PathSpec`.

	*backend_name* (:class:`str`) is the name of the native backend, used for
	diagnostics.

	*native_backend_type* (:class:`~collections.abc.Callable`) creates the
	native backend from the patterns.

	*patterns* (:class:`~collections.abc.Sequence` of :class:`.Pattern`)
	contains the compiled patterns.

	Returns the backend (:class:`._Backend`).
	"""
	return _make_hybrid_backend(
		backend_name, native_backend_type, SimplePsBackend, HybridPsBackend, patterns,
	)


def make_hybrid_gi_backend(
	backend_name: str,
	native_backend_type: Callable[[Sequence[RegexPattern]], _GiGroupsBackend],
	patterns: Sequence[Pattern],
) -> _Backend:
	"""
	Create the hybrid backend for :class:`~pathspec.gitignore.GitIgnoreSpec`.

	*backend_name* (:class:`str`) is the name of the native backend, used for
	diagnostics.

	*native_backend_type* (:class:`~collections.abc.Callable`) creates the
	native backend from the patterns.

	*patterns* (:class:`~collections.abc.Sequence` of :class:`.Pattern`)
	contains the compiled patterns.

	Returns the backend (:class:`._Backend`).
	"""
	return _make_hybrid_backend(
		backend_name,
		native_backend_type,
		cast(Callable[[Sequence[Pattern]], _Backend], SimpleGiBackend),
		cast(Callable[[_GiGroupsBackend, _Backend, dict[int, str]], _Backend], HybridGiBackend),
		patterns,
	)


def _make_hybrid_backend(
	backend_name: str,
	native_backend_type: Callable[[Sequence[RegexPattern]], _TBackend],
	simple_backend_type: Callable[[Sequence[Pattern]], _Backend],
	hybrid_backend_type: Callable[[_TBackend, _Backend, dict[int, str]], _Backend],
	patterns: Sequence[Pattern],
) -> _Backend:
	"""
	Create the hybrid backend. Patterns the native backend cannot match
	faithfully are matched by the simple backend. The original pattern indices
	are preserved by padding each group with null patterns.
	"""
	native_patterns: list[Pattern] = []
	simple_patterns: list[Pattern] = []
	reasons: dict[int, str] = {}
	for index, pattern in enumerate(patterns):
		reason = native_incompatibility_reason(pattern)
		if reason is None:
			native_patterns.append(pattern)
			simple_patterns.append(_NULL_PATTERN)
		else:
			native_patterns.append(_NULL_PATTERN)
			simple_patterns.append(pattern)
			reasons[index] = reason

	while True:
		if not any(__pat.include is not None for __pat in native_patterns):
			# Nothing is left for the native backend.
			_warn_fallback(backend_name, patterns, reasons)
			return simple_backend_type(patterns)

		try:
			native_backend = native_backend_type(
				cast(Sequence[RegexPattern], native_patterns),
			)
		except _PatternRejectedError as e:
			# A pattern that was expected to compile failed. Demote only that
			# pattern to the simple backend and retry.
			index = e.pattern_index
			if not 0 <= index < len(patterns) or native_patterns[index].include is None:
				# The rejection does not identify an active pattern.
				_warn_fallback(backend_name, patterns, reasons)
				return simple_backend_type(patterns)

			native_patterns[index] = _NULL_PATTERN
			simple_patterns[index] = patterns[index]
			reasons[index] = str(e)
		except Exception:
			# The native backend failed entirely. The simple backend can match
			# every pattern, so no rule is lost.
			_warn_fallback(backend_name, patterns, reasons)
			return simple_backend_type(patterns)
		else:
			break

	_warn_fallback(backend_name, patterns, reasons)
	simple_backend = simple_backend_type(simple_patterns)
	return hybrid_backend_type(native_backend, simple_backend, reasons)


def _warn_fallback(
	backend_name: str,
	patterns: Sequence[Pattern],
	reasons: dict[int, str],
) -> None:
	"""
	Warn about the patterns the native backend cannot match faithfully.
	"""
	if not reasons:
		return

	details = "; ".join(
		f"patterns[{__index}]={patterns[__index]!r} ({__reason})"
		for __index, __reason in sorted(reasons.items())
	)
	warnings.warn((
		f"The {backend_name!r} backend cannot match every pattern; the simple "
		f"backend will be used for: {details}."
	))
