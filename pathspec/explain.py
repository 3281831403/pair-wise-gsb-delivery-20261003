"""
Sourced explanations for :class:`pathspec.pathspec.PathSpec` checks.

The normal check API intentionally exposes only a boolean and a compiled
pattern index. That index is useful for a single compilation, but it cannot
identify the manifest and physical line that produced the rule after several
manifests have been combined. This module records that provenance and can
replay the matching decision without changing the original result.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import (
	Iterable,
	Iterator,
	Mapping,
	Sequence)
from typing import (
	Any,
	Callable,
	Optional,
	Union)

from pathspec.pattern import (
	Pattern,
	RegexPattern)
from pathspec.util import (
	normalize_file)

_DIR_MARK = 'ps_d'
"""
The regex group name used by ``GitIgnoreSpecPattern`` for directory matches.
"""

_LINE_TERMINATOR = re.compile(r'\r\n|\r|\n')

WINNER = 'winner'
OVERRIDDEN = 'overridden'
BLOCKED = 'blocked'
MATCHED = 'matched'
UNMATCHED = 'unmatched'
NOOP = 'noop'


def split_physical_lines(text: str) -> tuple[str, ...]:
	"""
	Split manifest *text* into physical lines.

	A final line terminator does not create an extra empty line. Interior blank
	lines are retained so that 1-based line numbers match what a text editor
	shows.
	"""
	parts = _LINE_TERMINATOR.split(text)
	if parts and parts[-1] == '':
		parts.pop()
	return tuple(parts)


def _strip_line_terminator(line: Any) -> str:
	"""Return one raw line without its trailing line terminator."""
	if isinstance(line, bytes):
		line = line.decode('utf-8', errors='replace')
	line = str(line)
	if line.endswith('\r\n'):
		return line[:-2]
	if line.endswith('\n') or line.endswith('\r'):
		return line[:-1]
	return line


def _normalize_prefix(prefix: Optional[str]) -> Optional[str]:
	"""Normalize a source directory prefix to POSIX form without outer slashes."""
	if prefix is None:
		return None
	normalized = str(prefix).replace('\\', '/').strip('/')
	while normalized.startswith('./'):
		normalized = normalized[2:]
	return normalized or None


class RuleSource(object):
	"""
	One immutable rule manifest represented by its physical lines.

	*lines* is an iterable of physical lines. Terminators are removed, but
	blank lines, comments and escape markers are otherwise preserved.

	*name* is the short label used in reports. *location* is an optional file
	path or publication locator. *prefix* is an optional directory that the
	manifest's rules are relative to. *version* is an optional publication
	tag.

	The explainer never reads *location*; it is metadata only.
	"""

	__slots__ = (
		'_locked',
		'name',
		'location',
		'prefix',
		'version',
		'lines')

	def __init__(
		self,
		lines: Iterable[Union[str, bytes]],
		name: Optional[str] = None,
		*,
		label: Optional[str] = None,
		source: Optional[str] = None,
		location: Optional[str] = None,
		filename: Optional[str] = None,
		prefix: Optional[str] = None,
		version: Optional[str] = None,
	) -> None:
		if isinstance(lines, (str, bytes)):
			raise TypeError(
				"RuleSource lines must be an iterable of physical lines, "
				"not a single string."
			)

		object.__setattr__(self, '_locked', False)
		object.__setattr__(self, 'lines', tuple(
			_strip_line_terminator(line) for line in lines
		))
		"""The raw physical lines."""

		object.__setattr__(self, 'name', (
			name if name is not None
			else source if source is not None
			else label
		))
		"""The short source label."""

		object.__setattr__(
			self,
			'location',
			location if location is not None else filename,
		)
		"""The optional file path or publication locator."""

		object.__setattr__(self, 'prefix', _normalize_prefix(prefix))
		"""The optional directory prefix for this manifest."""

		object.__setattr__(self, 'version', version)
		"""The optional publication or version tag."""

		object.__setattr__(self, '_locked', True)

	def __setattr__(self, name: str, value: Any) -> None:
		"""Prevent mutation after initialization."""
		if getattr(self, '_locked', False):
			raise AttributeError(
				f"{self.__class__.__name__} is immutable."
			)
		object.__setattr__(self, name, value)

	@property
	def label(self) -> str:
		"""The display label for this source."""
		return self.name or self.location or 'source'

	def line_text(self, line_number: int) -> str:
		"""Return the 1-based physical line *line_number*."""
		if line_number < 1:
			raise IndexError(line_number)
		return self.lines[line_number - 1]

	def line(self, line_number: int) -> str:
		"""Alias for :meth:`line_text`."""
		return self.line_text(line_number)

	@property
	def physical_lines(self) -> tuple[str, ...]:
		"""Alias for :attr:`lines`."""
		return self.lines

	@classmethod
	def from_text(cls, text: str, **kwargs: Any) -> RuleSource:
		"""Create a source from the complete text of a manifest."""
		return cls(split_physical_lines(text), **kwargs)

	from_string = from_text

	@classmethod
	def from_lines(
		cls,
		lines: Iterable[Union[str, bytes]],
		**kwargs: Any,
	) -> RuleSource:
		"""Create a source from an iterable of physical lines."""
		return cls(lines, **kwargs)

	def __iter__(self) -> Iterator[str]:
		return iter(self.lines)

	def __len__(self) -> int:
		return len(self.lines)

	def __repr__(self) -> str:
		return (
			f"{self.__class__.__name__}(name={self.name!r}, "
			f"location={self.location!r}, lines={len(self.lines)})"
		)

	def __str__(self) -> str:
		return self.label

	def __copy__(self) -> RuleSource:
		"""Return this source because it is immutable."""
		return self

	def __deepcopy__(self, memo: dict[int, Any]) -> RuleSource:
		"""Return this source because it is immutable."""
		return self

	def to_dict(self) -> dict[str, Any]:
		"""Return a JSON-safe snapshot of this source."""
		return {
			'name': self.name,
			'label': self.label,
			'location': self.location,
			'prefix': self.prefix,
			'version': self.version,
			'lines': list(self.lines),
		}


SourceLike = Union[
	RuleSource,
	Mapping[str, Any],
	Sequence[Any],
]


class LineOrigin(object):
	"""The provenance of one compiled pattern."""

	__slots__ = (
		'source',
		'line',
		'text',
		'index')

	def __init__(
		self,
		source: RuleSource,
		line: int,
		text: str,
		index: int,
	) -> None:
		self.source: RuleSource = source
		"""The source manifest."""

		self.line: int = line
		"""The 1-based physical line within the source."""

		self.text: str = text
		"""The raw physical line, without its terminator."""

		self.index: int = index
		"""The compiled pattern index."""

	@property
	def source_name(self) -> str:
		"""The source label."""
		return self.source.label

	@property
	def line_number(self) -> int:
		"""Alias for :attr:`line`."""
		return self.line

	@property
	def lineno(self) -> int:
		"""Alias for :attr:`line`."""
		return self.line

	@property
	def raw_line(self) -> str:
		"""Alias for :attr:`text`."""
		return self.text

	def __repr__(self) -> str:
		return (
			f"{self.__class__.__name__}(source={self.source.label!r}, "
			f"line={self.line}, text={self.text!r}, index={self.index})"
		)

	def to_dict(self) -> dict[str, Any]:
		"""Return a JSON-safe representation of this origin."""
		return {
			'source': self.source.label,
			'source_name': self.source.name,
			'location': self.source.location,
			'prefix': self.source.prefix,
			'version': self.source.version,
			'line': self.line,
			'line_number': self.line,
			'text': self.text,
			'compiled_index': self.index,
		}


class RuleScope(object):
	"""The path condition described by one rule."""

	__slots__ = (
		'prefix',
		'negated',
		'directory_only',
		'root_anchored',
		'any_depth',
		'escaped',
		'raw',
		'regex')

	def __init__(
		self,
		*,
		negated: bool,
		directory_only: bool,
		root_anchored: bool,
		any_depth: bool,
		escaped: bool,
		raw: str,
		regex: Optional[str],
		prefix: Optional[str] = None,
	) -> None:
		self.prefix: Optional[str] = prefix
		"""The optional source-directory prefix for this rule."""

		self.negated: bool = negated
		"""Whether this is a negation rule."""

		self.directory_only: bool = directory_only
		"""Whether the rule applies to directories."""

		self.root_anchored: bool = root_anchored
		"""Whether the rule is relative to its manifest root."""

		self.any_depth: bool = any_depth
		"""Whether a single-segment rule can match at any depth."""

		self.escaped: bool = escaped
		"""Whether the raw line contains escape markers."""

		self.raw: str = raw
		"""The raw physical line."""

		self.regex: Optional[str] = regex
		"""The compiled regular expression, when available."""

	def to_dict(self) -> dict[str, Any]:
		"""Return a JSON-safe representation of this scope."""
		return {
			'prefix': self.prefix,
			'negated': self.negated,
			'directory_only': self.directory_only,
			'root_anchored': self.root_anchored,
			'any_depth': self.any_depth,
			'escaped': self.escaped,
			'raw': self.raw,
			'regex': self.regex,
		}


class RuleTrace(object):
	"""The evaluation of one compiled rule against the explained path."""

	__slots__ = (
		'index',
		'origin',
		'scope',
		'include',
		'matched',
		'role',
		'query_path',
		'status',
		'reason',
		'blocking_index',
		'blocking_origin')

	def __init__(
		self,
		index: int,
		origin: Optional[LineOrigin],
		scope: RuleScope,
		*,
		include: Optional[bool] = None,
		matched: bool = False,
		role: Optional[str] = None,
		query_path: Optional[str] = None,
		status: str = UNMATCHED,
		reason: Optional[str] = None,
		blocking_index: Optional[int] = None,
		blocking_origin: Optional[LineOrigin] = None,
	) -> None:
		self.index: int = index
		self.origin: Optional[LineOrigin] = origin
		self.scope: RuleScope = scope
		self.include: Optional[bool] = include
		self.matched: bool = matched
		self.role: Optional[str] = role
		self.query_path: Optional[str] = query_path
		self.status: str = status
		self.reason: Optional[str] = reason
		self.blocking_index: Optional[int] = blocking_index
		self.blocking_origin: Optional[LineOrigin] = blocking_origin

	@property
	def source(self) -> Optional[RuleSource]:
		"""The source manifest of this rule."""
		return self.origin.source if self.origin is not None else None

	@property
	def source_name(self) -> Optional[str]:
		"""The source label of this rule."""
		return self.origin.source_name if self.origin is not None else None

	@property
	def source_label(self) -> Optional[str]:
		"""Alias for :attr:`source_name`."""
		return self.source_name

	@property
	def source_prefix(self) -> Optional[str]:
		"""The source prefix of this rule."""
		return self.source.prefix if self.source is not None else None

	@property
	def line(self) -> Optional[int]:
		"""The 1-based physical line of this rule."""
		return self.origin.line if self.origin is not None else None

	@property
	def line_number(self) -> Optional[int]:
		"""Alias for :attr:`line`."""
		return self.line

	@property
	def lineno(self) -> Optional[int]:
		"""Alias for :attr:`line`."""
		return self.line

	@property
	def text(self) -> Optional[str]:
		"""The raw physical line text."""
		return self.origin.text if self.origin is not None else None

	@property
	def raw_line(self) -> Optional[str]:
		"""Alias for :attr:`text`."""
		return self.text

	@property
	def source_text(self) -> Optional[str]:
		"""Alias for :attr:`text`."""
		return self.text

	@property
	def physical_line(self) -> Optional[int]:
		"""Alias for :attr:`line`."""
		return self.line

	def to_dict(self) -> dict[str, Any]:
		"""Return a JSON-safe representation of this trace."""
		return {
			'index': self.index,
			'origin': self.origin.to_dict() if self.origin is not None else None,
			'source': self.source_name,
			'source_name': self.source_name,
			'line': self.line,
			'line_number': self.line_number,
			'text': self.text,
			'include': self.include,
			'matched': self.matched,
			'role': self.role,
			'query_path': self.query_path,
			'status': self.status,
			'reason': self.reason,
			'blocking_index': self.blocking_index,
			'blocking_origin': (
				self.blocking_origin.to_dict()
				if self.blocking_origin is not None else None
			),
			'scope': self.scope.to_dict(),
		}


class AncestorTrace(object):
	"""The adjudication of one strict ancestor directory."""

	__slots__ = (
		'path',
		'include',
		'index',
		'origin',
		'excluded',
		'candidates')

	def __init__(
		self,
		path: str,
		include: Optional[bool],
		index: Optional[int],
		origin: Optional[LineOrigin],
		excluded: bool,
		candidates: Sequence[RuleTrace],
	) -> None:
		self.path: str = path
		self.include: Optional[bool] = include
		self.index: Optional[int] = index
		self.origin: Optional[LineOrigin] = origin
		self.excluded: bool = excluded
		self.candidates: tuple[RuleTrace, ...] = tuple(candidates)

	@property
	def source(self) -> Optional[RuleSource]:
		"""The source manifest of the deciding ancestor rule."""
		return self.origin.source if self.origin is not None else None

	@property
	def source_name(self) -> Optional[str]:
		"""The source label of the deciding ancestor rule."""
		return self.origin.source_name if self.origin is not None else None

	@property
	def line(self) -> Optional[int]:
		"""The physical line of the deciding ancestor rule."""
		return self.origin.line if self.origin is not None else None

	def to_dict(self) -> dict[str, Any]:
		"""Return a JSON-safe representation of this ancestor decision."""
		return {
			'path': self.path,
			'include': self.include,
			'index': self.index,
			'origin': self.origin.to_dict() if self.origin is not None else None,
			'source': self.source_name,
			'line': self.line,
			'excluded': self.excluded,
			'candidates': [trace.to_dict() for trace in self.candidates],
		}


class ExplainResult(object):
	"""
	A frozen, source-aware explanation for one ``check_file`` decision.

	The :attr:`include` and :attr:`index` values are exactly the values returned
	by :meth:`PathSpec.check_file <pathspec.pathspec.PathSpec.check_file>`.
	"""

	__slots__ = (
		'_locked',
		'file',
		'normalized_file',
		'include',
		'index',
		'check_result',
		'decision_trace',
		'traces',
		'ancestors',
		'blocked',
		'sources',
		'consistent')

	def __init__(
		self,
		*,
		file: Any,
		normalized_file: str,
		include: Optional[bool],
		index: Optional[int],
		check_result: Any,
		traces: Sequence[RuleTrace],
		ancestors: Sequence[AncestorTrace],
		blocked: Sequence[RuleTrace],
		sources: Sequence[RuleSource],
		consistent: bool,
		decision_trace: Optional[RuleTrace] = None,
	) -> None:
		object.__setattr__(self, '_locked', False)
		object.__setattr__(self, 'file', file)
		object.__setattr__(self, 'normalized_file', normalized_file)
		object.__setattr__(self, 'include', include)
		object.__setattr__(self, 'index', index)
		object.__setattr__(self, 'check_result', check_result)
		object.__setattr__(self, 'decision_trace', decision_trace)
		object.__setattr__(self, 'traces', tuple(traces))
		object.__setattr__(self, 'ancestors', tuple(ancestors))
		object.__setattr__(self, 'blocked', tuple(blocked))
		object.__setattr__(self, 'sources', tuple(sources))
		object.__setattr__(self, 'consistent', consistent)
		object.__setattr__(self, '_locked', True)

	def __setattr__(self, name: str, value: Any) -> None:
		"""Prevent mutation after initialization."""
		if getattr(self, '_locked', False):
			raise AttributeError(
				f"{self.__class__.__name__} is immutable."
			)
		object.__setattr__(self, name, value)

	@property
	def decision(self) -> Optional[RuleTrace]:
		"""The final adopted rule."""
		return self.decision_trace

	@property
	def winner(self) -> Optional[RuleTrace]:
		"""Alias for :attr:`decision`."""
		return self.decision_trace

	@property
	def rules(self) -> tuple[RuleTrace, ...]:
		"""Alias for :attr:`traces`."""
		return self.traces

	@property
	def rule_traces(self) -> tuple[RuleTrace, ...]:
		"""Alias for :attr:`traces`."""
		return self.traces

	@property
	def evidence(self) -> tuple[RuleTrace, ...]:
		"""Alias for :attr:`traces`."""
		return self.traces

	@property
	def matches(self) -> tuple[RuleTrace, ...]:
		"""Rules that matched the explained path."""
		return tuple(trace for trace in self.traces if trace.matched)

	@property
	def overridden(self) -> tuple[RuleTrace, ...]:
		"""Matched rules which were superseded by a later rule."""
		return tuple(
			trace for trace in self.traces if trace.status == OVERRIDDEN
		)

	@property
	def rejected(self) -> tuple[RuleTrace, ...]:
		"""Alias for :attr:`blocked`."""
		return self.blocked

	@property
	def origin(self) -> Optional[LineOrigin]:
		"""The origin of the final rule."""
		return self.decision_trace.origin if self.decision_trace is not None else None

	@property
	def source(self) -> Optional[RuleSource]:
		"""The source manifest of the final rule."""
		return self.decision_trace.source if self.decision_trace is not None else None

	@property
	def source_name(self) -> Optional[str]:
		"""The source label of the final rule."""
		return (
			self.decision_trace.source_name
			if self.decision_trace is not None else None
		)

	@property
	def source_label(self) -> Optional[str]:
		"""Alias for :attr:`source_name`."""
		return self.source_name

	@property
	def line(self) -> Optional[int]:
		"""The 1-based physical line of the final rule."""
		return self.decision_trace.line if self.decision_trace is not None else None

	@property
	def line_number(self) -> Optional[int]:
		"""Alias for :attr:`line`."""
		return self.line

	@property
	def lineno(self) -> Optional[int]:
		"""Alias for :attr:`line`."""
		return self.line

	@property
	def text(self) -> Optional[str]:
		"""The raw physical line of the final rule."""
		return self.decision_trace.text if self.decision_trace is not None else None

	@property
	def raw_line(self) -> Optional[str]:
		"""Alias for :attr:`text`."""
		return self.text

	@property
	def physical_line(self) -> Optional[int]:
		"""Alias for :attr:`line`."""
		return self.line

	@property
	def decision_source(self) -> Optional[str]:
		"""The source label of the final rule."""
		return self.source_name

	@property
	def decision_line(self) -> Optional[int]:
		"""The physical line of the final rule."""
		return self.line

	@property
	def decision_text(self) -> Optional[str]:
		"""The raw line of the final rule."""
		return self.text

	def to_dict(self) -> dict[str, Any]:
		"""Return a JSON-safe snapshot of the complete explanation."""
		return {
			'file': _os_fspath(self.file),
			'normalized_file': self.normalized_file,
			'include': self.include,
			'index': self.index,
			'consistent': self.consistent,
			'sources': [source.to_dict() for source in self.sources],
			'decision': (
				self.decision_trace.to_dict()
				if self.decision_trace is not None else None
			),
			'traces': [trace.to_dict() for trace in self.traces],
			'ancestors': [level.to_dict() for level in self.ancestors],
			'blocked': [trace.to_dict() for trace in self.blocked],
		}

	def to_json(self, indent: Optional[int] = None) -> str:
		"""Return a JSON representation of this frozen explanation."""
		return json.dumps(
			self.to_dict(),
			ensure_ascii=False,
			indent=indent,
			sort_keys=True,
		)

	def render(self) -> str:
		"""Render a human-readable audit report."""
		return render_explanation(self)

	def __str__(self) -> str:
		return self.render()

	def __copy__(self) -> ExplainResult:
		"""Return this explanation because it is an immutable snapshot."""
		return self

	def __deepcopy__(self, memo: dict[int, Any]) -> ExplainResult:
		"""Return this explanation because it is an immutable snapshot."""
		return self


def _os_fspath(value: Any) -> Any:
	"""Convert a path-like value to a string when possible."""
	try:
		return os.fspath(value)
	except (TypeError, AttributeError):
		return value


def _source_from_mapping(mapping: Mapping[str, Any]) -> RuleSource:
	if 'lines' not in mapping:
		raise ValueError("a source mapping must contain a 'lines' key.")
	return RuleSource(
		mapping['lines'],
		name=mapping.get('name'),
		source=mapping.get('source'),
		label=mapping.get('label'),
		location=mapping.get('location'),
		filename=mapping.get('filename'),
		prefix=mapping.get('prefix'),
		version=mapping.get('version'),
	)


def _coerce_source_item(item: Any, position: int) -> RuleSource:
	if isinstance(item, RuleSource):
		return item
	if isinstance(item, Mapping):
		return _source_from_mapping(item)
	if (
		isinstance(item, tuple)
		and len(item) == 2
		and isinstance(item[0], str)
		and not isinstance(item[1], (str, bytes))
		and isinstance(item[1], Iterable)
	):
		return RuleSource(item[1], name=item[0])
	if hasattr(item, 'lines') and hasattr(item, 'label'):
		return RuleSource(
			item.lines,
			name=getattr(item, 'name', None),
			location=getattr(item, 'location', None),
			prefix=getattr(item, 'prefix', None),
			version=getattr(item, 'version', None),
		)
	if isinstance(item, Iterable) and not isinstance(item, (str, bytes)):
		return RuleSource(item, name=f'source-{position}')
	raise TypeError(f"unsupported rule source at position {position}: {item!r}")


def coerce_sources(sources: SourceLike) -> tuple[RuleSource, ...]:
	"""Normalize one or more source specifications into :class:`RuleSource`."""
	if isinstance(sources, RuleSource):
		return (sources,)
	if isinstance(sources, Mapping):
		return (_source_from_mapping(sources),)
	if isinstance(sources, (str, bytes)):
		raise TypeError(
			"sources must be RuleSource objects, mappings, or iterables of "
			"lines; a single string is not a source."
		)
	if (
		isinstance(sources, tuple)
		and len(sources) == 2
		and isinstance(sources[0], str)
		and not isinstance(sources[1], (str, bytes))
		and isinstance(sources[1], Iterable)
	):
		return (RuleSource(sources[1], name=sources[0]),)

	items = list(sources)
	if items and all(
		isinstance(item, (str, bytes)) for item in items
	):
		# A bare list of lines is one source.
		return (RuleSource(items),)
	return tuple(
		_coerce_source_item(item, position)
		for position, item in enumerate(items, 1)
	)


def compile_sources(
	factory: Callable[[Any], Pattern],
	sources: Sequence[RuleSource],
) -> tuple[list[Pattern], tuple[Optional[LineOrigin], ...]]:
	"""
	Compile *sources* in order and build an origin aligned with each pattern.

	Blank physical lines are skipped exactly as in ``PathSpec.from_lines``.
	"""
	patterns: list[Pattern] = []
	origins: list[Optional[LineOrigin]] = []
	for source in sources:
		for line_number, raw_line in enumerate(source.lines, 1):
			if not raw_line:
				continue
			pattern = factory(raw_line)
			index = len(patterns)
			patterns.append(pattern)
			origins.append(LineOrigin(source, line_number, raw_line, index))
	return patterns, tuple(origins)


def merge_origins(
	left: Any,
	right: Any,
) -> Optional[tuple[Optional[LineOrigin], ...]]:
	"""Merge origin tuples aligned with the patterns of two specs."""
	left_origins = getattr(left, '_origins', None)
	right_origins = getattr(right, '_origins', None)
	if left_origins is None and right_origins is None:
		return None
	left_count = len(getattr(left, 'patterns', ()))
	right_count = len(getattr(right, 'patterns', ()))
	return (
		*(left_origins if left_origins is not None else (None,) * left_count),
		*(right_origins if right_origins is not None else (None,) * right_count),
	)


def sources_from_origins(
	origins: Optional[Sequence[Optional[LineOrigin]]],
) -> tuple[RuleSource, ...]:
	"""Return the distinct sources in *origins*, in first-seen order."""
	if not origins:
		return ()
	result: list[RuleSource] = []
	seen: set[int] = set()
	for origin in origins:
		if origin is None:
			continue
		key = id(origin.source)
		if key not in seen:
			seen.add(key)
			result.append(origin.source)
	return tuple(result)


def _is_escaped(text: str, position: int) -> bool:
	"""Whether the character at *position* is escaped by a backslash."""
	backslashes = 0
	position -= 1
	while position >= 0 and text[position] == '\\':
		backslashes += 1
		position -= 1
	return backslashes % 2 == 1


def _build_scope(
	pattern: Pattern,
	raw_text: Optional[str],
	prefix: Optional[str] = None,
) -> RuleScope:
	regex_text: Optional[str] = None
	if isinstance(pattern, RegexPattern) and pattern.regex is not None:
		regex = pattern.regex.pattern
		if isinstance(regex, bytes):
			regex_text = regex.decode('utf-8', errors='replace')
		else:
			regex_text = str(regex)

	if raw_text is None:
		raw = getattr(pattern, 'pattern', None)
		if isinstance(raw, bytes):
			raw = raw.decode('utf-8', errors='replace')
		raw = str(raw or '')
	else:
		raw = raw_text

	body = raw
	negated = pattern.include is False
	if body.startswith('!') and not _is_escaped(body, 0):
		body = body[1:]

	escaped = '\\' in raw
	directory_only = (
		body.endswith('/')
		and not _is_escaped(body, len(body) - 1)
	)
	trimmed = body.rstrip('/')
	root_anchored = trimmed.startswith('/') or '/' in trimmed
	any_depth = not root_anchored and trimmed != ''

	return RuleScope(
		prefix=prefix,
		negated=negated,
		directory_only=directory_only,
		root_anchored=root_anchored,
		any_depth=any_depth,
		escaped=escaped,
		raw=raw,
		regex=regex_text,
	)


def _make_trace(
	index: int,
	pattern: Pattern,
	origin: Optional[LineOrigin],
	query_path: str,
) -> RuleTrace:
	return RuleTrace(
		index,
		origin,
		_build_scope(
			pattern,
			origin.text if origin is not None else None,
			origin.source.prefix if origin is not None else None,
		),
		include=pattern.include,
		query_path=query_path,
	)


def _is_gitignore_spec(spec: Any, backend: Any) -> bool:
	"""Whether *spec* uses Git's ancestor adjudication."""
	if backend is not None:
		module_name = type(backend).__module__ or ''
		if (
			module_name.startswith('pathspec._backends.')
			and module_name.endswith('gitignore')
		):
			return True
	for pattern in getattr(spec, 'patterns', ()):
		if type(pattern).__name__ == 'GitIgnoreSpecPattern':
			return True
	return False


def _directory_flags(pattern: Pattern, query: str) -> tuple[bool, bool]:
	"""Return ``(matches_ancestor, matches_self)`` for a directory regex."""
	regex = pattern.regex if isinstance(pattern, RegexPattern) else None
	if regex is None:
		return (False, False)

	is_ancestor = False
	is_self = False
	try:
		for dir_match in regex.finditer(query):
			mark = dir_match.group(_DIR_MARK)
			if mark is None:
				continue
			if dir_match.end(_DIR_MARK) < len(query):
				is_ancestor = True
			else:
				is_self = True
	except (IndexError, KeyError, TypeError):
		pass
	return (is_ancestor, is_self)


def _trace_query_gitignore(
	query: str,
	patterns: Sequence[Pattern],
	origins: Optional[Sequence[Optional[LineOrigin]]],
	top_traces: Optional[dict[int, RuleTrace]],
) -> dict[str, Any]:
	"""Match one path or directory query and record the Git bucket results."""
	dir_include: Optional[bool] = None
	dir_index: Optional[int] = None
	file_include: Optional[bool] = None
	file_index: Optional[int] = None
	candidates: list[RuleTrace] = []

	for index, pattern in enumerate(patterns):
		if pattern.include is None:
			continue
		match = pattern.match_file(query)
		if match is None:
			continue

		origin = (
			origins[index]
			if origins is not None and index < len(origins)
			else None
		)
		trace = top_traces.get(index) if top_traces is not None else None
		if trace is None:
			trace = _make_trace(index, pattern, origin, query)
		trace.matched = True
		trace.include = pattern.include
		trace.query_path = query
		trace.status = MATCHED
		candidates.append(trace)

		match_obj = getattr(match, 'match', None)
		has_dir_mark = bool(
			match_obj is not None
			and hasattr(match_obj, 'groupdict')
			and match_obj.groupdict().get(_DIR_MARK)
		)
		if has_dir_mark:
			is_ancestor, is_self = _directory_flags(pattern, query)
			if is_ancestor and is_self:
				trace.role = 'ancestor+directory'
			elif is_ancestor:
				trace.role = 'ancestor'
			else:
				trace.role = 'directory'
			if is_ancestor:
				dir_include = pattern.include
				dir_index = index
			if is_self:
				file_include = pattern.include
				file_index = index
		else:
			trace.role = 'file'
			file_include = pattern.include
			file_index = index

	return {
		'dir_include': dir_include,
		'dir_index': dir_index,
		'file_include': file_include,
		'file_index': file_index,
		'candidates': candidates,
		'has_any': bool(candidates),
	}


def _resolve_gitignore_query(result: Mapping[str, Any]) -> tuple[Optional[bool], Optional[int]]:
	"""Resolve one Git query exactly like the simple GitIgnore backend."""
	if result['file_include'] is not None:
		return result['file_include'], result['file_index']
	elif result['dir_include']:
		return None, None
	else:
		return result['dir_include'], result['dir_index']


def _walk_ancestors_gitignore(
	file: str,
	patterns: Sequence[Pattern],
	origins: Optional[Sequence[Optional[LineOrigin]]],
	levels: list[AncestorTrace],
) -> Optional[int]:
	"""Walk strict ancestors outermost first and stop at the first exclusion."""
	slash = file.find('/')
	while slash != -1 and slash + 1 < len(file):
		ancestor_query = file[:slash + 1]
		result = _trace_query_gitignore(
			ancestor_query, patterns, origins, None,
		)
		include, index = _resolve_gitignore_query(result)
		origin = (
			origins[index]
			if origins is not None and index is not None and index < len(origins)
			else None
		)
		excluded = include is True
		levels.append(AncestorTrace(
			ancestor_query,
			include,
			index,
			origin,
			excluded,
			result['candidates'],
		))
		if excluded:
			assert index is not None, (ancestor_query, result)
			return index
		slash = file.find('/', slash + 1)
	return None


def _trace_gitignore(
	norm_file: str,
	patterns: Sequence[Pattern],
	origins: Optional[Sequence[Optional[LineOrigin]]],
	trace_by_index: dict[int, RuleTrace],
	levels: list[AncestorTrace],
) -> tuple[Optional[bool], Optional[int], str, Optional[int]]:
	top = _trace_query_gitignore(norm_file, patterns, origins, trace_by_index)
	blocking_index: Optional[int] = None
	if (
		top['dir_include'] is not None
		or top['file_include'] is not None
	):
		blocking_index = _walk_ancestors_gitignore(
			norm_file, patterns, origins, levels,
		)
	if blocking_index is not None:
		return True, blocking_index, 'ancestor', blocking_index

	include, index = _resolve_gitignore_query(top)
	if top['file_include'] is not None:
		kind = 'file'
	elif top['dir_include']:
		kind = 'directory'
	else:
		kind = 'directory-negation'
	return include, index, kind, None


def _trace_generic(
	norm_file: str,
	patterns: Sequence[Pattern],
	trace_by_index: dict[int, RuleTrace],
) -> tuple[Optional[bool], Optional[int]]:
	"""Trace a plain path-spec; the last matching rule wins."""
	winner_include: Optional[bool] = None
	winner_index: Optional[int] = None
	for index, pattern in enumerate(patterns):
		if pattern.include is None or pattern.match_file(norm_file) is None:
			continue
		trace = trace_by_index[index]
		trace.matched = True
		trace.include = pattern.include
		trace.role = 'file'
		trace.query_path = norm_file
		winner_include = pattern.include
		winner_index = index
	return winner_include, winner_index


def _replay_origins(
	spec: Any,
	sources: Sequence[RuleSource],
) -> Optional[tuple[Optional[LineOrigin], ...]]:
	"""Replay compilation for explicit sources when attached origins are absent."""
	factory = getattr(spec, '_line_factory', None)
	if factory is None and _is_gitignore_spec(
		spec, getattr(spec, '_backend', None),
	):
		try:
			from pathspec.patterns.gitignore.spec import GitIgnoreSpecPattern
			factory = GitIgnoreSpecPattern
		except Exception:  # noqa: BLE001
			factory = None
	if factory is None:
		return None
	try:
		_, origins = compile_sources(factory, sources)
	except Exception:  # noqa: BLE001
		return None
	if len(origins) != len(getattr(spec, 'patterns', ())):
		return None
	return origins


def explain_pathspec(
	spec: Any,
	file: Any,
	separators: Optional[Sequence[str]] = None,
	*,
	sources: Optional[SourceLike] = None,
) -> ExplainResult:
	"""
	Build a source-aware explanation for *file* against *spec*.

	*sources* can supply the original manifests for a spec which was compiled
	from one concatenated line list. It is not needed for specs built with
	``from_sources`` or from a :class:`RuleSource`.
	"""
	norm_file = normalize_file(file, separators)
	check_result = spec.check_file(file, separators)

	attached_origins = getattr(spec, '_origins', None)
	attached_sources = tuple(getattr(spec, '_sources', ()) or ())
	explicit_sources = coerce_sources(sources) if sources is not None else ()

	if explicit_sources:
		report_sources = explicit_sources
		replayed_origins = _replay_origins(spec, explicit_sources)
		origins = (
			replayed_origins
			if replayed_origins is not None else attached_origins
		)
	else:
		report_sources = (
			attached_sources or sources_from_origins(attached_origins)
		)
		origins = attached_origins

	patterns = list(getattr(spec, 'patterns', ()))
	traces: list[RuleTrace] = []
	for index, pattern in enumerate(patterns):
		origin = (
			origins[index]
			if origins is not None and index < len(origins)
			else None
		)
		traces.append(_make_trace(index, pattern, origin, norm_file))
	trace_by_index = {trace.index: trace for trace in traces}

	backend = getattr(spec, '_backend', None)
	ancestor_levels: list[AncestorTrace] = []
	blocking_index: Optional[int] = None

	if _is_gitignore_spec(spec, backend):
		trace_include, trace_index, kind, blocking_index = _trace_gitignore(
			norm_file, patterns, origins, trace_by_index, ancestor_levels,
		)
	else:
		trace_include, trace_index = _trace_generic(
			norm_file, patterns, trace_by_index,
		)
		kind = 'generic'

	decision_trace = (
		trace_by_index.get(check_result.index)
		if check_result.index is not None else None
	)

	for trace in traces:
		if not trace.matched:
			trace.status = NOOP if trace.include is None else UNMATCHED
			continue
		if decision_trace is not None and trace.index == decision_trace.index:
			trace.status = WINNER
			continue
		if kind == 'ancestor' and blocking_index is not None:
			trace.status = BLOCKED
			trace.reason = (
				"Matched this path, but an excluded ancestor directory was "
				"adjudicated first, so the rule was not adopted."
			)
			trace.blocking_index = blocking_index
			blocking_trace = trace_by_index.get(blocking_index)
			trace.blocking_origin = (
				blocking_trace.origin if blocking_trace is not None else None
			)
		else:
			trace.status = OVERRIDDEN
			trace.reason = (
				"Matched this path, but a later rule in the merged compilation "
				"order took precedence."
			)

	blocked_traces = tuple(
		trace for trace in traces if trace.status == BLOCKED
	)
	consistent = (
		trace_include == check_result.include
		and trace_index == check_result.index
	)

	return ExplainResult(
		file=file,
		normalized_file=norm_file,
		include=check_result.include,
		index=check_result.index,
		check_result=check_result,
		traces=traces,
		ancestors=ancestor_levels,
		blocked=blocked_traces,
		sources=report_sources,
		consistent=consistent,
		decision_trace=decision_trace,
	)


def render_explanation(result: ExplainResult) -> str:
	"""Render *result* as a plain-text audit report."""
	lines: list[str] = []
	lines.append(
		f"PathSpec explanation for {_os_fspath(result.file)!r} "
		f"(normalized {result.normalized_file!r})"
	)
	decision = result.decision_trace
	if decision is not None:
		origin = decision.origin
		location = ''
		if origin is not None:
			location = f" [{origin.source.label}]"
			if origin.source.location:
				location += f" {origin.source.location}"
		lines.append(
			f"Decision: include={result.include!r} index={result.index} "
			f"-> compiled #{decision.index}"
			f"{location}:{decision.line if origin is not None else '?'}"
			f"  raw={decision.text!r}"
			f"  role={decision.role} status={decision.status}"
		)
	else:
		lines.append(
			f"Decision: include={result.include!r} index={result.index} "
			"(no rule matched)"
		)
	lines.append(f"Trace consistency with check_file: {result.consistent}")

	if result.sources:
		lines.append("")
		lines.append("Sources (physical lines, 1-based):")
		for source in result.sources:
			header = f"  - {source.label}"
			if source.location:
				header += f" ({source.location})"
			if source.prefix:
				header += f" prefix={source.prefix!r}"
			if source.version is not None:
				header += f" version={source.version!r}"
			lines.append(header)
			width = len(str(len(source.lines)))
			for line_number, text in enumerate(source.lines, 1):
				lines.append(f"      {line_number:>{width}}: {text}")

	lines.append("")
	lines.append("Rule evaluation (compiled index order):")
	for trace in result.traces:
		origin = trace.origin
		if origin is not None:
			location = f"{origin.source.label}:{origin.line}"
			raw = origin.text
		else:
			location = '-'
			raw = trace.scope.raw
		flag = {
			WINNER: 'WIN ',
			BLOCKED: 'BLK ',
			OVERRIDDEN: 'OVR ',
			MATCHED: 'MAT ',
			UNMATCHED: '   ',
			NOOP: 'NOOP',
		}.get(trace.status, '    ')
		role = f" [{trace.role}]" if trace.role else ""
		lines.append(
			f"  #{trace.index:<3} {flag} {location:<16} {role:<22} "
			f"include={trace.include!r:<5} {raw!r}"
		)
		if trace.status == BLOCKED and trace.blocking_index is not None:
			blocking = trace.blocking_origin
			where = (
				f"{blocking.source.label}:{blocking.line} {blocking.text!r}"
				if blocking is not None
				else f"compiled #{trace.blocking_index}"
			)
			lines.append(
				f"        -> not adopted; blocked by ancestor rule "
				f"#{trace.blocking_index} ({where})"
			)

	if result.ancestors:
		lines.append("")
		lines.append("Ancestor adjudication (outermost first):")
		for level in result.ancestors:
			origin = level.origin
			where = (
				f"{origin.source.label}:{origin.line} {origin.text!r}"
				if origin is not None else f"index={level.index}"
			)
			state = (
				'EXCLUDED (descent stops)'
				if level.excluded else 'not excluded'
			)
			lines.append(
				f"  - {level.path!r}: include={level.include!r} "
				f"index={level.index} -> {where} :: {state}"
			)

	if result.blocked:
		lines.append("")
		lines.append(
			"Conditions matched but not adopted due to ancestor adjudication:"
		)
		for trace in result.blocked:
			lines.append(
				f"  - #{trace.index} {trace.source_name}:{trace.line} "
				f"{trace.text!r} blocked by #{trace.blocking_index}"
			)

	return "\n".join(lines)


# Common descriptive aliases.
RuleLine = LineOrigin
SourceLine = LineOrigin
RuleDecision = RuleTrace
DecisionTrace = RuleTrace
CheckExplanation = ExplainResult
SourceManifest = RuleSource
Explanation = ExplainResult
ExplanationResult = ExplainResult
Source = RuleSource
SourceRules = RuleSource
def explain(
	spec: Any,
	file: Any,
	separators: Optional[Sequence[str]] = None,
	*,
	sources: Optional[SourceLike] = None,
) -> ExplainResult:
	"""Alias for :func:`explain_pathspec`."""
	return explain_pathspec(spec, file, separators, sources=sources)


def explain_file(
	spec: Any,
	file: Any,
	separators: Optional[Sequence[str]] = None,
	*,
	sources: Optional[SourceLike] = None,
) -> ExplainResult:
	"""Alias for :func:`explain_pathspec`."""
	return explain_pathspec(spec, file, separators, sources=sources)
