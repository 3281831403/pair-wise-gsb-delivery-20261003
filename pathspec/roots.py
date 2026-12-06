"""
This module provides optional *rooted* matching on top of :class:`.PathSpec`.

The ordinary :meth:`.PathSpec.match_file` entry first converts a path to a
relative, POSIX-separated string via :func:`.normalize_file` and then evaluates
it against a single :class:`.PathSpec`. That cannot distinguish two manifest
entries that share the same relative name but live under different build roots,
each with its own :class:`.GitIgnoreSpec`.

:class:`.RootedPathSpec` keeps several :class:`.RootSpec` declarations. Each
root declares:

-	a volume path (e.g., ``"C:/release/pkg"``) or a UNC path (e.g.,
	``"//lab/share/pkg"``);

-	a case convention (case-sensitive or case-insensitive);

-	its own rules, or a request to inherit the rules of an ancestor root.

Matching is purely lexical: the host file-system is never touched, so the same
manifest yields the same result on every platform. The attribution decision is
reported with the original manifest entry, the owning root, and the relative
name actually evaluated.
"""
from __future__ import annotations

import os
import re
from collections.abc import (
	Iterable,
	Iterator,
	Sequence)
from dataclasses import (
	dataclass)
from typing import (
	Generic,
	Optional,  # Replaced by `X | None` in 3.10.
	TypeVar,
	Union,  # Replaced by `X | Y` in 3.10.
	cast)

from .gitignore import (
	GitIgnoreSpec)
from .pathspec import (
	PathSpec)
from .util import (
	StrPath,
	TStrPath,
	_is_iterable)

DRIVE_RE = re.compile(r'^([A-Za-z]:)[/\\](.*)$')
"""
Matches a Windows drive-letter root such as ``"C:/..."`` or ``"C:\\..."``.
Group 1 is the volume (``"C:"``) and group 2 is the remainder.
"""

SEP_SPLIT_RE = re.compile(r'[\\/]+')
"""
Splits a path on either POSIX (``"/"``) or Windows (``"\\"``) separators. Runs
of separators are treated as one, which keeps UNC and repeated separators
lexically stable.
"""

TSpec = TypeVar('TSpec', bound=PathSpec)
"""
Type variable for the specialized :class:`.PathSpec` held by a root.
"""


def _split_segments(value: str) -> list[str]:
	"""
	Splits *value* into meaningful segments. Empty segments (from repeated or
	trailing separators) and current-directory segments (``"."``) are dropped.
	Parent segments (``".."``) are retained because they may escape a root.

	*value* (:class:`str`) is the path remainder to split.

	Returns the segments (:class:`list` of :class:`str`).
	"""
	return [
		segment
		for segment in SEP_SPLIT_RE.split(value)
		if segment and segment != '.'
	]


def _casefold(segments: Sequence[str]) -> tuple[str, ...]:
	"""
	Case-folds *segments* for case-insensitive comparison.

	*segments* (:class:`~collections.abc.Sequence` of :class:`str`) contains the
	segments in their original casing.

	Returns the folded segments (:class:`tuple` of :class:`str`).
	"""
	return tuple(segment.casefold() for segment in segments)


@dataclass(frozen=True)
class LexicalPath:
	"""
	The :class:`LexicalPath` is the host-independent, lexical decomposition of an
	input path.

	-	:attr:`kind` is ``"drive"`` for a volume path, ``"unc"`` for a UNC path,
		or ``"relative"`` for a root-relative path.

	-	:attr:`volume` is the drive (``"C:"``) or UNC share
		(``"//lab/share"``) in original casing, or :data:`None` for relative
		paths.

	-	:attr:`segments` are the meaningful path segments in original casing.
	"""

	__slots__ = ('kind', 'volume', 'segments')

	kind: str
	volume: Optional[str]
	segments: tuple[str, ...]


def lex_path(path: StrPath) -> LexicalPath:
	"""
	Lexically decomposes *path* without consulting the host file-system.

	Both POSIX (``"/"``) and Windows (``"\\"``) separators are recognized, so a
	UNC entry written with either separator decomposes identically. Drive
	volumes are reported as written (e.g., ``"C:"``); UNC shares are reported
	with a leading double slash and POSIX separators (e.g.,
	``"//lab/share"``).

	*path* (:class:`str` or :class:`os.PathLike`) is the path to decompose.

	Raises :exc:`TypeError` if *path* is not a :class:`str` or
	:class:`os.PathLike`.

	Raises :exc:`ValueError` if a UNC path does not name both a host and a
	share.

	Returns the lexical decomposition (:class:`LexicalPath`).
	"""
	text = os.fspath(path)
	if not isinstance(text, str):
		raise TypeError(f"{path=!r} is not a unicode path.")

	if text.startswith(('//', '\\\\')):
		segments = _split_segments(text)
		if len(segments) < 2:
			raise ValueError(f"UNC path {path!r} requires a host and a share.")
		volume = f"//{segments[0]}/{segments[1]}"
		return LexicalPath('unc', volume, tuple(segments[2:]))

	drive_match = DRIVE_RE.match(text)
	if drive_match is not None:
		volume = drive_match.group(1)
		segments = _split_segments(drive_match.group(2))
		return LexicalPath('drive', volume, tuple(segments))

	return LexicalPath('relative', None, tuple(_split_segments(text)))


def _join_posix(segments: Sequence[str]) -> str:
	"""
	Joins *segments* with the POSIX separator.

	*segments* (:class:`~collections.abc.Sequence` of :class:`str`) contains the
	path segments.

	Returns the POSIX path (:class:`str`). An empty sequence yields an empty
	string, which represents the root itself.
	"""
	return '/'.join(segments)


class RootSpec(Generic[TSpec]):
	"""
	The :class:`RootSpec` class declares a single matching root: its location,
	case convention, and the rules that apply beneath it.
	"""

	# Make the class dict-less.
	__slots__ = (
		'_case_sensitive',
		'_inherit',
		'_lexical',
		'_name',
		'_root',
		'_spec',
	)

	def __init__(
		self,
		root: StrPath,
		spec: Optional[TSpec] = None,
		*,
		lines: Optional[Iterable[str]] = None,
		inherit: Optional[bool] = None,
		case_sensitive: Optional[bool] = None,
		name: Optional[str] = None,
		spec_factory: Optional[type[TSpec]] = None,
	) -> None:
		"""
		Initializes the :class:`RootSpec` instance.

		*root* (:class:`str` or :class:`os.PathLike`) is the root location. It may
		be a volume path (``"C:/release/pkg"``), a UNC path
		(``"//lab/share/pkg"``), or a relative name used as an explicit base for
		root-relative inputs.

		*spec* (:class:`.PathSpec` or :data:`None`) is the compiled rules for this
		root. Default is :data:`None`.

		*lines* (:class:`~collections.abc.Iterable` of :class:`str` or
		:data:`None`) optionally yields uncompiled gitignore lines used to build the
		rules when *spec* is not supplied. Default is :data:`None`.

		*inherit* (:class:`bool` or :data:`None`) is whether this root inherits the
		rules of its nearest declared ancestor in addition to its own rules.
		Default is :data:`None` for :data:`False` (independent root).

		*case_sensitive* (:class:`bool` or :data:`None`) declares the case
		convention. Default is :data:`None`, which is case-sensitive for UNC and
		relative roots and case-insensitive for drive-letter (Windows) roots.

		*name* (:class:`str` or :data:`None`) is an optional label used when
		reporting which root and which rule owned a match. Default is :data:`None`
		to use the normalized root string.

		*spec_factory* (:class:`type` or :data:`None`) is the :class:`.PathSpec`
		subclass used to compile *lines*. Default is :data:`None` for
		:class:`.GitIgnoreSpec`.

		Raises :exc:`ValueError` if both *spec* and *lines* are provided, or if the
		root is a malformed UNC path.
		"""
		if spec is not None and lines is not None:
			raise ValueError("Provide either `spec` or `lines`, not both.")

		self._root: str = os.fspath(root)
		self._lexical: LexicalPath = lex_path(self._root)
		self._name: str = name if name is not None else self._root
		self._inherit: bool = bool(inherit)

		if case_sensitive is None:
			case_sensitive = self._lexical.kind != 'drive'
		self._case_sensitive: bool = case_sensitive

		if spec is not None:
			self._spec: TSpec = spec
		else:
			factory = (
				spec_factory
				if spec_factory is not None
				else cast(type[TSpec], GitIgnoreSpec)
			)
			self._spec = cast(TSpec, factory.from_lines(lines if lines is not None else ()))

	def __repr__(self) -> str:
		"""
		Returns a debug representation of this root-spec.
		"""
		return (
			f"{self.__class__.__name__}(root={self._root!r}, name={self._name!r}, "
			f"case_sensitive={self._case_sensitive!r}, inherit={self._inherit!r})"
		)

	@property
	def case_sensitive(self) -> bool:
		"""
		*case_sensitive* (:class:`bool`) is whether this root distinguishes case.
		"""
		return self._case_sensitive

	@property
	def inherit(self) -> bool:
		"""
		*inherit* (:class:`bool`) is whether ancestor rules are inherited.
		"""
		return self._inherit

	@property
	def lexical(self) -> LexicalPath:
		"""
		*lexical* (:class:`LexicalPath`) is the decomposed root location.
		"""
		return self._lexical

	@property
	def name(self) -> str:
		"""
		*name* (:class:`str`) is the label reported for this root.
		"""
		return self._name

	@property
	def root(self) -> str:
		"""
		*root* (:class:`str`) is the root location as originally given.
		"""
		return self._root

	@property
	def spec(self) -> TSpec:
		"""
		*spec* (:class:`.PathSpec`) is this root's own rules.
		"""
		return self._spec

	def _folded_volume(self, volume: Optional[str]) -> Optional[str]:
		"""
		Applies this root's case convention to a volume.

		*volume* (:class:`str` or :data:`None`) is the input volume.

		Returns the comparable volume (:class:`str` or :data:`None`).
		"""
		if self._case_sensitive or volume is None:
			return volume
		return volume.casefold()

	def _folded_segments(self, segments: Sequence[str]) -> tuple[str, ...]:
		"""
		Applies this root's case convention to path segments.

		*segments* (:class:`~collections.abc.Sequence` of :class:`str`) contains
		the input segments.

		Returns the comparable segments (:class:`tuple` of :class:`str`).
		"""
		if self._case_sensitive:
			return tuple(segments)
		return _casefold(segments)

	def contains(self, lexical: LexicalPath) -> Optional[tuple[str, ...]]:
		"""
		Determines whether *lexical* falls beneath this root.

		The volume must agree under the root's case convention, and the root's
		segments must be a segment prefix of the input. A segment boundary is
		always required, so a root ``"C:/release/pkg"`` never claims
		``"C:/release/pkg2"``.

		*lexical* (:class:`LexicalPath`) is the decomposed input path.

		Returns the remaining input segments relative to this root in their
		original casing (:class:`tuple` of :class:`str`), or :data:`None` if the
		input is outside the root.
		"""
		if lexical.kind != self._lexical.kind:
			return None

		if self._folded_volume(lexical.volume) != self._folded_volume(self._lexical.volume):
			return None

		root_segments = self._folded_segments(self._lexical.segments)
		input_segments = self._folded_segments(lexical.segments)

		if len(input_segments) < len(root_segments):
			return None

		if input_segments[:len(root_segments)] != root_segments:
			return None

		# Return the original-casing remainder, not the folded copy, so callers
		# see the relative name that was actually evaluated.
		return tuple(lexical.segments[len(root_segments):])


@dataclass(frozen=True)
class RootedCheckResult(Generic[TStrPath]):
	"""
	The :class:`RootedCheckResult` contains the attribution and rule decision for
	a single manifest entry.

	An entry that no declared root contains is reported with :attr:`assigned`
	:data:`False`; such an entry is never evaluated against any rule. An entry
	that *is* owned by a root always has :attr:`assigned` :data:`True`, even when
	no rule accepts it (in that case :attr:`include` and :attr:`rule_index` are
	both :data:`None`).
	"""

	__slots__ = (
		'file',
		'assigned',
		'root',
		'volume',
		'relative',
		'evaluated',
		'include',
		'rule',
		'rule_index',
		'pattern',
	)

	file: TStrPath
	"""
	*file* (:class:`str` or :class:`os.PathLike`) is the original manifest entry
	as it was supplied.
	"""

	assigned: bool
	"""
	*assigned* (:class:`bool`) is whether a declared root claimed the entry.
	"""

	root: Optional[str]
	"""
	*root* (:class:`str` or :data:`None`) is the :attr:`.RootSpec.name` of the
	owning root, or :data:`None` when the entry was not assigned to any root.
	"""

	volume: Optional[str]
	"""
	*volume* (:class:`str` or :data:`None`) is the declared volume (e.g.,
	``"C:"`` or ``"//lab/share"``) of the owning root, or :data:`None`.
	"""

	relative: Optional[str]
	"""
	*relative* (:class:`str` or :data:`None`) is the entry's POSIX-separated
	path relative to the owning root. It is :data:`None` when the entry was not
	assigned to any root.
	"""

	evaluated: Optional[str]
	"""
	*evaluated* (:class:`str` or :data:`None`) is the relative name that was
	actually handed to the rules. It equals :attr:`relative` for an independent
	root, but is relative to the outermost inherited root when ancestor rules
	were combined. It is :data:`None` when the entry was not assigned.
	"""

	include: Optional[bool]
	"""
	*include* (:class:`bool` or :data:`None`) is the rule decision. :data:`True`
	means the entry is ignored (excluded), :data:`False` means a negation rule
	re-included it, and :data:`None` means no rule matched. It is :data:`None`
	for unassigned entries.
	"""

	rule: Optional[str]
	"""
	*rule* (:class:`str` or :data:`None`) is the :attr:`.RootSpec.name` of the
	root whose rule decided the entry, or :data:`None` when no rule matched or
	the entry was not assigned.
	"""

	rule_index: Optional[int]
	"""
	*rule_index* (:class:`int` or :data:`None`) is the index of the deciding
	pattern within its owning root's :attr:`.RootSpec.spec`, or :data:`None`.
	"""

	pattern: Optional[str]
	"""
	*pattern* (:class:`str` or :data:`None`) is the original, uncompiled text of
	the deciding pattern when available, or :data:`None`.
	"""

	@property
	def ignored(self) -> bool:
		"""
		*ignored* (:class:`bool`) is whether the assigned entry was excluded by a
		rule. Unassigned entries and entries without a deciding rule are not
		ignored.
		"""
		return self.include is True

	@property
	def visible(self) -> bool:
		"""
		*visible* (:class:`bool`) is whether the entry should be published. An
		entry is visible when it was assigned to a root and no rule excluded it
		(an explicit negation or no rule match both leave it visible).
		"""
		return self.assigned and self.include is not True


class RootedPathSpec(Generic[TSpec]):
	"""
	The :class:`RootedPathSpec` holds several :class:`.RootSpec` declarations and
	attributes manifest entries to the deepest matching root before evaluating the
	appropriate rules.
	"""

	# Make the class dict-less.
	__slots__ = (
		'_roots',
	)

	def __init__(
		self,
		roots: Union[RootSpec, Iterable[RootSpec]],
		*,
		base: Union[RootSpec, StrPath, None] = None,
	) -> None:
		"""
		Initializes the :class:`RootedPathSpec` instance.

		*roots* (:class:`.RootSpec` or :class:`~collections.abc.Iterable` of
		:class:`.RootSpec`) contains the declared roots. A single root may be
		passed directly.

		*base* (:class:`.RootSpec`, :class:`str`, :class:`os.PathLike`, or
		:data:`None`) is an optional base that claims root-relative (no volume, no
		UNC prefix) inputs. A :class:`.RootSpec` is used directly; a path is
		wrapped in a case-insensitive relative :class:`.RootSpec` with no rules.
		An empty base (the workspace root) claims every relative input. Default
		is :data:`None`, leaving relative inputs unassigned unless a relative
		:class:`.RootSpec` was included in *roots*.

		Raises :exc:`TypeError` if *roots* is not an iterable of roots.
		"""
		if isinstance(roots, RootSpec):
			root_list = [roots]
		elif _is_iterable(roots):
			root_list = list(roots)
		else:
			raise TypeError(f"roots:{roots!r} is not an iterable of RootSpec.")

		base_root: Optional[RootSpec] = None
		if base is not None:
			if isinstance(base, RootSpec):
				base_root = base
			else:
				base_root = RootSpec(base, case_sensitive=False, name="base")
			if base_root.lexical.kind != 'relative':
				raise ValueError(f"base:{base!r} must be a relative root.")
			root_list.append(base_root)

		for root in root_list:
			if not isinstance(root, RootSpec):
				raise TypeError(f"{root!r} is not a RootSpec.")

		self._roots: tuple[RootSpec, ...] = tuple(root_list)

	def __repr__(self) -> str:
		"""
		Returns a debug representation of this rooted path-spec.
		"""
		return f"{self.__class__.__name__}(roots={list(self._roots)!r})"

	@property
	def roots(self) -> tuple[RootSpec, ...]:
		"""
		*roots* (:class:`tuple` of :class:`.RootSpec`) are the declared roots.
		"""
		return self._roots

	def _ancestors(self, target: RootSpec) -> list[RootSpec]:
		"""
		Collects the declared ancestors of *target*, outermost first.

		An ancestor is a declared root whose location is a strict segment prefix
		of *target*'s location under a compatible case convention.

		*target* (:class:`.RootSpec`) is the root whose ancestors are requested.

		Returns the ancestor roots (:class:`list` of :class:`.RootSpec`), ordered
		from outermost to innermost and excluding *target* itself.
		"""
		ancestors = [
			root
			for root in self._roots
			if root is not target and root.contains(target.lexical) is not None
		]
		ancestors.sort(key=lambda root: len(root.lexical.segments))
		return ancestors

	def _rule_chain(self, target: RootSpec) -> list[RootSpec]:
		"""
		Builds the ordered chain of roots whose rules apply to *target*.

		When :attr:`.RootSpec.inherit` is :data:`False`, only *target*
		contributes. When it is :data:`True`, the outermost ancestors contribute
		first and *target* contributes last, so an inherited rule that excludes a
		directory still shields descendants while the target's own rules remain
		closest to the entry.

		*target* (:class:`.RootSpec`) is the owning root.

		Returns the contributing roots (:class:`list` of :class:`.RootSpec`).
		"""
		if not target.inherit:
			return [target]

		chain = self._ancestors(target)
		chain.append(target)
		return chain

	def _effective(
		self,
		chain: Sequence[RootSpec],
	) -> tuple[PathSpec, list[tuple[RootSpec, int]]]:
		"""
		Combines the rule chains into a single spec while retaining ownership.

		*chain* (:class:`~collections.abc.Sequence` of :class:`.RootSpec`) is the
		ordered, contributing roots.

		Returns a :class:`tuple` containing the combined :class:`.PathSpec` and a
		map from each combined-pattern index to its owning :class:`.RootSpec` and
		root-local pattern index.
		"""
		combined: Optional[PathSpec] = None
		ownership: list[tuple[RootSpec, int]] = []

		for root in chain:
			spec = root.spec
			for local_index, pattern in enumerate(spec.patterns):
				ownership.append((root, local_index))
			combined = spec if combined is None else combined + spec

		if combined is None:
			combined = GitIgnoreSpec.from_lines(())

		return combined, ownership

	def assign(self, file: StrPath) -> Optional[tuple[RootSpec, tuple[str, ...]]]:
		"""
		Selects the deepest declared root containing *file*.

		Root selection is purely lexical. The deepest match wins so a nested
		root (e.g., ``"C:/release/pkg/vendor"``) claims its own entries before
		its parent (``"C:/release/pkg"``). Ties resolve to the first declared
		root.

		*file* (:class:`str` or :class:`os.PathLike`) is the manifest entry.

		Returns the owning :class:`.RootSpec` and the original-casing relative
		segments (:class:`tuple` of :class:`str`), or :data:`None` when no root
		contains the entry.
		"""
		lexical = lex_path(file)

		best: Optional[tuple[RootSpec, tuple[str, ...]]] = None
		for root in self._roots:
			remainder = root.contains(lexical)
			if remainder is None:
				continue
			if best is None or len(root.lexical.segments) > len(best[0].lexical.segments):
				best = (root, remainder)

		return best

	def check_file(self, file: TStrPath) -> RootedCheckResult[TStrPath]:
		"""
		Attributes *file* to a root, normalizes its relative name, and evaluates
		the applicable rules.

		The host file-system is never consulted; only lexical normalization and
		rule evaluation are performed.

		*file* (:class:`str` or :class:`os.PathLike`) is the manifest entry.

		Returns the :class:`RootedCheckResult` describing the owning root, the
		relative names, and the rule decision.
		"""
		assignment = self.assign(file)
		if assignment is None:
			return RootedCheckResult(
				file=file,
				assigned=False,
				root=None,
				volume=None,
				relative=None,
				evaluated=None,
				include=None,
				rule=None,
				rule_index=None,
				pattern=None,
			)

		owner, relative_segments = assignment
		relative_name = _join_posix(relative_segments)

		chain = self._rule_chain(owner)
		outermost = chain[0]

		# Inherited rules are written relative to the root that declares them,
		# so evaluate against the path relative to the outermost contributing
		# root. An independent chain has outermost == owner and this reduces to
		# the root-relative name.
		owner_prefix = outermost.contains(owner.lexical)
		prefix_segments = owner_prefix if owner_prefix is not None else ()
		evaluated_name = _join_posix([*prefix_segments, *relative_segments])

		effective, ownership = self._effective(chain)
		include, global_index = effective._backend.match_file(evaluated_name)

		rule_root: Optional[RootSpec] = None
		rule_index: Optional[int] = None
		pattern_text: Optional[str] = None
		if global_index is not None:
			rule_root, rule_index = ownership[global_index]
			patterns = rule_root.spec.patterns
			if rule_index < len(patterns):
				pattern = patterns[rule_index]
				pattern_text = getattr(pattern, 'pattern', None)

		return RootedCheckResult(
			file=file,
			assigned=True,
			root=owner.name,
			volume=owner.lexical.volume,
			relative=relative_name,
			evaluated=evaluated_name,
			include=include,
			rule=rule_root.name if rule_root is not None else None,
			rule_index=rule_index,
			pattern=pattern_text,
		)

	def check_files(
		self,
		files: Iterable[TStrPath],
	) -> Iterator[RootedCheckResult[TStrPath]]:
		"""
		Lazily checks *files*, yielding one :class:`RootedCheckResult` per entry.

		Because this is a generator, a manifest can be consumed in batches; entries
		are not buffered or reordered.

		*files* (:class:`~collections.abc.Iterable` of :class:`str` or
		:class:`os.PathLike`) contains the manifest entries in any order.

		Raises :exc:`TypeError` if *files* is not an iterable.

		Returns an :class:`~collections.abc.Iterator` of
		:class:`RootedCheckResult`.
		"""
		if not _is_iterable(files):
			raise TypeError(f"files:{files!r} is not an iterable.")

		for entry in files:
			yield self.check_file(entry)
