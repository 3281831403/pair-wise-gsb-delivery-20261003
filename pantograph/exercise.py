"""
Position-aware collection of individual Lean exercise goals.

The regular ``frontend.distil`` entry point is declaration-oriented: when a
file contains several ``sorry`` holes, PyPantograph receives one distilled
state for the containing declaration and the goals may be transformed together.
This module keeps the source identity of every hole and returns one ordinary,
continuable :class:`~pantograph.expr.GoalState` for a selected location.

The collector first uses the existing file-based tactic invocation view to
record the real Lean premises at each ``sorry``.  It then builds a small
isolated source unit containing the selected declaration and its active
namespace/import context.  Other holes in that unit are replaced by a
polymorphic placeholder so that they cannot contribute extra goals or branch
contexts.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Union

from .data import TacticInvocation
from .expr import Goal, GoalState, Variable
from .message import Position

if TYPE_CHECKING:
    from .server import Server

__all__ = [
    "ExerciseError",
    "SourceSpan",
    "ExerciseLocation",
    "ExerciseCatalog",
    "GoalExercise",
    "ExerciseCollector",
]

DEFAULT_PLACEHOLDER = "gsbExercisePlaceholder"

_IDENTIFIER_BYTES = re.compile(rb"[A-Za-z_][A-Za-z0-9_']*")
_DECLARATION_RE = re.compile(
    r"^\s*(?:@\[[^\n]*\]\s*)*"
    r"(?:(?:public|private|protected|noncomputable|unsafe|partial|opaque|"
    r"irreducible|semireducible|reducible|instance)\s+)*"
    r"(?P<kind>theorem|lemma|def|example|abbrev|axiom|instance|structure|"
    r"class|inductive)\b"
    r"(?:\s+(?P<name>[A-Za-z_][A-Za-z0-9_'.]*))?",
    re.MULTILINE,
)
_TOP_COMMAND_RE = re.compile(
    r"^(?:@\[[^\n]*\]\s*)*"
    r"(?:(?:public|private|protected|noncomputable|unsafe|partial|opaque|"
    r"irreducible|semireducible|reducible)\s+)*"
    r"(?:theorem|lemma|def|example|abbrev|axiom|instance|structure|class|"
    r"inductive|namespace|end|import|open|variable|section|noncomputable)\b"
)
_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([A-Za-z_][A-Za-z0-9_.']*)")
_END_RE = re.compile(r"^\s*end\b(?:\s+([A-Za-z_][A-Za-z0-9_.']*))?")
_HAVE_RE = re.compile(r"\bhave\s+([A-Za-z_][A-Za-z0-9_']*)")
_TARGET_RE = re.compile(r"⊢\s*(.*)$")


class ExerciseError(RuntimeError):
    """Raised when an exercise location cannot be collected uniquely."""


@dataclass(frozen=True)
class SourceSpan:
    """A byte range and 1-based line/column positions in the source file."""

    start_byte: int
    end_byte: int
    start: Position
    end: Position

    def to_dict(self) -> dict[str, Any]:
        return {
            "startByte": self.start_byte,
            "endByte": self.end_byte,
            "start": {"line": self.start.line, "column": self.start.column},
            "end": {"line": self.end.line, "column": self.end.column},
        }


@dataclass(frozen=True)
class ExerciseLocation:
    """Stable identity and observed evidence for one ``sorry`` location."""

    index: int
    display_name: str
    span: SourceSpan
    file_name: Optional[str] = None
    qualified_name: Optional[str] = None
    namespace: tuple[str, ...] = ()
    branch_path: tuple[str, ...] = ()
    goal_before: Optional[str] = None
    goal_after: Optional[str] = None
    tactic: Optional[str] = None
    used_constants: tuple[str, ...] = ()
    declaration_start_byte: int = 0
    declaration_end_byte: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "displayName": self.display_name,
            "qualifiedName": self.qualified_name,
            "fileName": self.file_name,
            "namespace": list(self.namespace),
            "branchPath": list(self.branch_path),
            "span": self.span.to_dict(),
            "goalBefore": self.goal_before,
            "goalAfter": self.goal_after,
            "tactic": self.tactic,
            "usedConstants": list(self.used_constants),
        }


@dataclass(frozen=True)
class ExerciseCatalog:
    """All indexed locations in one source input."""

    source: str
    file_name: Optional[str]
    locations: tuple[ExerciseLocation, ...]
    invocations: tuple[TacticInvocation, ...] = ()


@dataclass(frozen=True)
class GoalExercise:
    """A selected hole turned into a real, continuable PyPantograph goal."""

    location: ExerciseLocation
    state: GoalState
    goal: Goal
    isolated_source: str

    @property
    def target(self) -> str:
        return self.goal.target

    @property
    def premises(self) -> list[Variable]:
        return list(self.goal.variables)

    def render(self) -> str:
        return str(self.goal)

    def evidence(self) -> dict[str, Any]:
        return {
            "location": self.location.to_dict(),
            "target": self.target,
            "premises": [
                {"name": variable.name, "type": variable.t, "value": variable.v}
                for variable in self.premises
            ],
            "isolatedSource": self.isolated_source,
        }


@dataclass(frozen=True)
class _Hole:
    index: int
    start: int
    end: int
    line: int
    column: int
    tactic_position: bool


def _line_starts(data: bytes) -> list[int]:
    starts = [0]
    for index, byte in enumerate(data):
        if byte == 0x0A:
            starts.append(index + 1)
    return starts


def _position_at(data: bytes, offset: int) -> Position:
    line = data.count(b"\n", 0, offset) + 1
    last_newline = data.rfind(b"\n", 0, offset)
    column = offset - last_newline
    return Position(line=line, column=column)


def _identifier_boundary(data: bytes, start: int, end: int) -> bool:
    if start > 0 and _IDENTIFIER_BYTES.fullmatch(data[start - 1:start]):
        return False
    if end < len(data) and _IDENTIFIER_BYTES.fullmatch(data[end:end + 1]):
        return False
    return True


def _is_tactic_position(data: bytes, start: int) -> bool:
    line_start = data.rfind(b"\n", 0, start) + 1
    prefix = data[line_start:start].strip()
    if not prefix:
        return True
    if prefix.endswith(b"by") or prefix.endswith(b"=>") or prefix == b"\xc2\xb7":
        return True
    if b":=" in prefix:
        return False
    return True


def scan_sorry_holes(source: str) -> list[_Hole]:
    """Scan Lean source for ``sorry`` tokens outside comments and strings."""

    data = source.encode("utf-8")
    holes: list[_Hole] = []
    index = 0
    state = "normal"
    block_depth = 0

    while index < len(data):
        byte = data[index]

        if state == "normal":
            if data.startswith(b"--", index):
                state = "line_comment"
                index += 2
                continue
            if data.startswith(b"/-", index):
                state = "block_comment"
                block_depth = 1
                index += 2
                continue
            if byte == 0x22:
                state = "string"
                index += 1
                continue
            if byte == 0x27:
                state = "char"
                index += 1
                continue
            if data.startswith(b"sorry", index):
                end = index + 5
                if _identifier_boundary(data, index, end):
                    holes.append(_Hole(
                        index=len(holes),
                        start=index,
                        end=end,
                        line=_position_at(data, index).line,
                        column=_position_at(data, index).column,
                        tactic_position=_is_tactic_position(data, index),
                    ))
                    index = end
                    continue
            index += 1

        elif state == "line_comment":
            if byte == 0x0A:
                state = "normal"
            index += 1

        elif state == "block_comment":
            if data.startswith(b"/-", index):
                block_depth += 1
                index += 2
            elif data.startswith(b"-/", index):
                block_depth -= 1
                index += 2
                if block_depth == 0:
                    state = "normal"
            else:
                index += 1

        elif state == "string":
            if byte == 0x5C:
                index += 2
            elif byte == 0x22:
                state = "normal"
                index += 1
            else:
                index += 1

        else:  # char literal
            if byte == 0x5C:
                index += 2
            elif byte == 0x27:
                state = "normal"
                index += 1
            else:
                index += 1

    return holes


def _active_namespaces(source_lines: list[str], line_number: int) -> tuple[str, ...]:
    stack: list[str] = []
    for line in source_lines[:line_number - 1]:
        namespace_match = _NAMESPACE_RE.match(line)
        if namespace_match:
            stack.extend(
                part for part in namespace_match.group(1).split(".") if part
            )
            continue
        end_match = _END_RE.match(line)
        if end_match:
            name = end_match.group(1)
            remove_count = len(name.split(".")) if name else 1
            for _ in range(min(remove_count, len(stack))):
                stack.pop()
    return tuple(stack)


def _declaration_span(
    data: bytes,
    lines: list[bytes],
    hole: _Hole,
) -> tuple[str, int, int]:
    hole_line_index = hole.line - 1
    declaration_index: Optional[int] = None
    declaration_name = "sorry"

    for line_index in range(hole_line_index - 1, -1, -1):
        line = lines[line_index].decode("utf-8", errors="replace")
        match = _DECLARATION_RE.match(line)
        if match:
            declaration_index = line_index
            declaration_name = match.group("name") or match.group("kind")
            break

    if declaration_index is None:
        return "sorry", hole.start, min(len(data), hole.end + 1)

    start_index = declaration_index
    while start_index > 0:
        previous = lines[start_index - 1].decode("utf-8", errors="replace").strip()
        if previous.startswith("@[") or re.match(
            r"^(?:public|private|protected|noncomputable|unsafe|partial)\b",
            previous,
        ):
            start_index -= 1
        else:
            break

    line_starts = _line_starts(data)
    start_byte = line_starts[start_index]
    end_byte = len(data)
    for line_index in range(hole_line_index + 1, len(lines)):
        line = lines[line_index].decode("utf-8", errors="replace")
        if _TOP_COMMAND_RE.match(line) and not line[:1].isspace():
            end_byte = line_starts[line_index]
            break

    return declaration_name, start_byte, end_byte


def _branch_path(lines: list[bytes], hole: _Hole) -> tuple[str, ...]:
    stack: list[tuple[int, str]] = []
    for line_index in range(hole.line - 1):
        raw_line = lines[line_index]
        indent = len(raw_line) - len(raw_line.lstrip(b" \t"))
        while stack and indent <= stack[-1][0]:
            stack.pop()
        line = raw_line.decode("utf-8", errors="replace")
        match = _HAVE_RE.search(line)
        if match and ":=" in line:
            stack.append((indent, match.group(1)))
    return tuple(name for _, name in stack)


def _target_from_goal_before(goal_before: Optional[str]) -> Optional[str]:
    if not goal_before:
        return None
    for line in reversed(goal_before.splitlines()):
        match = _TARGET_RE.search(line)
        if match:
            return re.sub(r"\s+", " ", match.group(1)).strip()
    return None


class ExerciseCollector:
    """Index source holes and collect one isolated continuable exercise."""

    def __init__(self, server: "Server", placeholder_name: str = DEFAULT_PLACEHOLDER):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", placeholder_name):
            raise ExerciseError("placeholder name must be a Lean identifier")
        self.server = server
        self.placeholder_name = placeholder_name

    def index_file(
            self,
            file_name: Union[str, Path],
            *,
            with_invocations: bool = True) -> ExerciseCatalog:
        path = Path(file_name)
        source = path.read_text(encoding="utf-8")
        invocations: tuple[TacticInvocation, ...] = ()
        if with_invocations:
            units = self.server.tactic_invocations(path)
            invocations = tuple(
                invocation
                for unit in units
                for invocation in (unit.invocations or [])
            )
        return self._build_catalog(source, str(path), invocations)

    def index_source(
        self,
        source: str,
        file_name: str = "<exercise-source>",
        *,
        with_invocations: bool = True,
    ) -> ExerciseCatalog:
        if not with_invocations:
            return self._build_catalog(source, file_name, ())
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".lean",
            delete=False,
        ) as temporary:
            temporary.write(source)
            temporary_path = Path(temporary.name)
        try:
            units = self.server.tactic_invocations(temporary_path)
        finally:
            temporary_path.unlink(missing_ok=True)
        invocations = tuple(
            invocation
            for unit in units
            for invocation in (unit.invocations or [])
        )
        return self._build_catalog(source, file_name, invocations)

    def _build_catalog(
        self,
        source: str,
        file_name: Optional[str],
        invocations: tuple[TacticInvocation, ...],
    ) -> ExerciseCatalog:
        data = source.encode("utf-8")
        lines = data.splitlines(keepends=True)
        source_lines = source.splitlines()
        holes = scan_sorry_holes(source)
        sorry_invocations = [
            invocation for invocation in invocations
            if invocation.tactic.strip() == "sorry"
        ]

        locations: list[ExerciseLocation] = []
        tactic_ordinal = 0
        for hole in holes:
            if hole.tactic_position:
                invocation = (
                    sorry_invocations[tactic_ordinal]
                    if tactic_ordinal < len(sorry_invocations)
                    else None
                )
                tactic_ordinal += 1
            else:
                invocation = None

            display_name, declaration_start, declaration_end = _declaration_span(
                data, lines, hole,
            )
            namespace = _active_namespaces(source_lines, hole.line)
            branch_path = _branch_path(lines, hole)
            start_position = _position_at(data, hole.start)
            end_position = _position_at(data, hole.end)

            qualified_name = ".".join([*namespace, display_name])
            if display_name == "example" and not namespace:
                qualified_name = None

            locations.append(ExerciseLocation(
                index=hole.index,
                display_name=display_name,
                span=SourceSpan(
                    start_byte=hole.start,
                    end_byte=hole.end,
                    start=start_position,
                    end=end_position,
                ),
                file_name=file_name,
                qualified_name=qualified_name,
                namespace=namespace,
                branch_path=branch_path,
                goal_before=invocation.before if invocation else None,
                goal_after=invocation.after if invocation else None,
                tactic=invocation.tactic if invocation else None,
                used_constants=tuple(invocation.used_constants) if invocation else (),
                declaration_start_byte=declaration_start,
                declaration_end_byte=declaration_end,
            ))

        return ExerciseCatalog(
            source=source,
            file_name=file_name,
            locations=tuple(locations),
            invocations=invocations,
        )

    @staticmethod
    def select(
        catalog: ExerciseCatalog,
        *,
        index: Optional[int] = None,
        display_name: Optional[str] = None,
        occurrence: int = 0,
        qualified_name: Optional[str] = None,
        position: Optional[Position] = None,
        byte_offset: Optional[int] = None,
    ) -> ExerciseLocation:
        candidates = list(catalog.locations)
        if index is not None:
            candidates = [location for location in candidates if location.index == index]
        if display_name is not None:
            candidates = [
                location for location in candidates
                if location.display_name == display_name
            ]
        if qualified_name is not None:
            candidates = [
                location for location in candidates
                if location.qualified_name == qualified_name
            ]
        if position is not None:
            candidates = [
                location for location in candidates
                if location.span.start.line == position.line
                and location.span.start.column == position.column
            ]
        if byte_offset is not None:
            candidates = [
                location for location in candidates
                if location.span.start_byte <= byte_offset < location.span.end_byte
            ]

        if not candidates:
            available = ", ".join(
                f"#{location.index}:{location.display_name}"
                f"@{location.span.start.line}:{location.span.start.column}"
                for location in catalog.locations
            )
            raise ExerciseError(f"No exercise location matches selector; found: {available}")
        if occurrence < 0 or occurrence >= len(candidates):
            raise ExerciseError(
                f"occurrence {occurrence} is out of range for {len(candidates)} matches"
            )
        return candidates[occurrence]

    def collect(
        self,
        catalog: ExerciseCatalog,
        location: ExerciseLocation,
    ) -> GoalExercise:
        isolated_source = self._isolated_source(catalog, location)
        targets = self.server.load_sorry(isolated_source, ignore_values=False)
        if not targets:
            raise ExerciseError(f"Lean did not produce a goal for location #{location.index}")

        state: Optional[GoalState] = None
        goal: Optional[Goal] = None
        for target in targets:
            candidate_goal = self._matching_goal(target.goal_state, location)
            if candidate_goal is not None:
                state = target.goal_state
                goal = candidate_goal
                break

        if state is None or goal is None:
            state = targets[0].goal_state
            if not state.goals:
                raise ExerciseError(f"Location #{location.index} produced no open goal")
            goal = self._matching_goal(state, location) or state.goals[0]

        return GoalExercise(
            location=location,
            state=state,
            goal=goal,
            isolated_source=isolated_source,
        )

    def collect_one(
        self,
        *,
        source: Optional[str] = None,
        file_name: Union[str, Path, None] = None,
        index: Optional[int] = None,
        display_name: Optional[str] = None,
        occurrence: int = 0,
        qualified_name: Optional[str] = None,
        position: Optional[Position] = None,
        byte_offset: Optional[int] = None,
        with_invocations: bool = True,
    ) -> GoalExercise:
        if source is not None:
            catalog = self.index_source(
                source,
                str(file_name) if file_name else "<exercise-source>",
                with_invocations=with_invocations,
            )
        elif file_name is not None:
            catalog = self.index_file(
                file_name,
                with_invocations=with_invocations,
            )
        else:
            raise ExerciseError("Either source or file_name is required")
        location = self.select(
            catalog,
            index=index,
            display_name=display_name,
            occurrence=occurrence,
            qualified_name=qualified_name,
            position=position,
            byte_offset=byte_offset,
        )
        return self.collect(catalog, location)

    def collect_many(
        self,
        catalog: ExerciseCatalog,
        locations: Optional[list[ExerciseLocation]] = None,
    ) -> list[GoalExercise]:
        selected = list(catalog.locations if locations is None else locations)
        return [self.collect(catalog, location) for location in selected]

    def _matching_goal(
        self,
        state: GoalState,
        location: ExerciseLocation,
    ) -> Optional[Goal]:
        if len(state.goals) == 1:
            return state.goals[0]
        expected_target = _target_from_goal_before(location.goal_before)
        if expected_target:
            normalized_expected = re.sub(r"\s+", " ", expected_target)
            for goal in state.goals:
                if re.sub(r"\s+", " ", goal.target) == normalized_expected:
                    return goal
        return None

    def _isolated_source(
        self,
        catalog: ExerciseCatalog,
        location: ExerciseLocation,
    ) -> str:
        data = catalog.source.encode("utf-8")
        start = location.declaration_start_byte or location.span.start_byte
        end = location.declaration_end_byte or len(data)
        snippet = bytearray(data[start:end])

        local_holes = [
            hole for hole in scan_sorry_holes(catalog.source)
            if start <= hole.start < end
        ]
        for hole in sorted(local_holes, key=lambda item: item.start, reverse=True):
            if hole.index == location.index:
                continue
            local_start = hole.start - start
            local_end = hole.end - start
            replacement = (
                b"exact " + self.placeholder_name.encode("ascii")
                if hole.tactic_position
                else self.placeholder_name.encode("ascii")
            )
            snippet[local_start:local_end] = replacement

        header = self._context_header(catalog.source, start)
        namespace_prefix, namespace_suffix = self._namespace_wrapper(location)
        placeholder = (
            f"axiom {self.placeholder_name} {{α : Sort u}} : α\n\n"
        )
        return (
            placeholder
            + header
            + namespace_prefix
            + snippet.decode("utf-8", errors="replace")
            + namespace_suffix
        )

    @staticmethod
    def _context_header(source: str, declaration_start: int) -> str:
        header_lines: list[str] = []
        offset = 0
        for line in source.splitlines(keepends=True):
            line_end = offset + len(line.encode("utf-8"))
            if offset >= declaration_start:
                break
            stripped = line.strip()
            if stripped.startswith("import ") or stripped.startswith("open "):
                header_lines.append(line if line.endswith("\n") else line + "\n")
            offset = line_end
        return "".join(header_lines)

    @staticmethod
    def _namespace_wrapper(location: ExerciseLocation) -> tuple[str, str]:
        if not location.namespace:
            return "", ""
        prefix = "".join(f"namespace {name}\n" for name in location.namespace)
        suffix = "".join(f"end {name}\n" for name in reversed(location.namespace))
        return prefix, suffix
