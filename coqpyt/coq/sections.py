"""Section-aware contract inspection for CoqPyt.

Coq discharges a section variable into a declaration only when the proof
actually references it. The inspector therefore keeps two views of the same
declaration: the goal visible inside the open section and the signature Coq
exposes at the current navigation state. Every exported binder is mapped back
to the stable identity of the section declaration (or lemma binder) that
produced it, so identical local names in nested or sibling sections, and the
same declaration name in an independent module, never collapse into one
flat global entry.

The auxiliary bookkeeping is frame-scoped: each :class:`SectionFrame` stores
only its own declarations and query batches are coalesced per snapshot, so the
overhead stays proportional to the selected section instead of accumulating
a copy of every step environment.
"""

import re
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from coqpyt.coq.lsp.structs import GoalAnswer
from coqpyt.coq.structs import SectionDeclaration, SectionFrame, Step

if TYPE_CHECKING:
    from coqpyt.coq.proof_file import ProofFile


class SectionContractNotFound(RuntimeError):
    """Raised when a named declaration is not present in the executed prefix."""


class SectionContractQueryError(RuntimeError):
    """Raised when Coq does not return a usable contract query message."""


@dataclass
class SectionArgument:
    name: str
    type: str = ""
    kind: str = "declaration-binder"
    scope: str = ""
    source_name: Optional[str] = None
    referenced: bool = True
    index: int = -1
    identity: str = ""
    declaration_step: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SectionContract:
    name: str
    state: str
    section_path: List[str]
    step_index: int
    visible_type: str
    printed: str
    arguments: List[SectionArgument]
    used_section_variables: List[str]
    pending_section_arguments: List[SectionArgument] = field(default_factory=list)
    goal: Optional[GoalAnswer] = None
    query_error: Optional[str] = None
    arguments_line: str = ""

    @property
    def callable_names(self) -> List[str]:
        return [
            argument.name
            for argument in self.arguments
            if argument.name not in ("", "_")
        ]

    @property
    def callable_identities(self) -> List[str]:
        return [
            argument.identity
            for argument in self.arguments
            if argument.name not in ("", "_")
        ]

    @property
    def exported_type(self) -> Optional[str]:
        if self.state in ("section-closed", "all-sections-closed", "top-level"):
            return self.visible_type
        return None

    @property
    def internal_goal(self) -> Optional[GoalAnswer]:
        """Alias emphasizing the proof-internal goal."""
        return self.goal

    @property
    def exported_conclusion(self) -> Optional[str]:
        """Alias for the currently visible exported signature."""
        return self.exported_type

    @property
    def required_section_variables(self) -> List[str]:
        """Names of section declarations present in the exported arguments."""
        names = [
            argument.name
            for argument in self.arguments
            if argument.kind.startswith("section-")
        ]
        names += [
            argument.name for argument in self.pending_section_arguments
        ]
        return names

    def argument(self, name: str) -> Optional[SectionArgument]:
        for argument in self.arguments:
            if argument.name == name:
                return argument
        return None

    def goal_summary(self) -> Optional[Dict[str, Any]]:
        if self.goal is None or self.goal.goals is None:
            return None
        if not self.goal.goals.goals:
            return {"goals": []}
        goal = self.goal.goals.goals[0]
        return {
            "ty": _compact(pp_to_text(goal.ty)),
            "hyps": [
                {
                    "names": [pp_to_text(name) for name in hypothesis.names],
                    "ty": _compact(pp_to_text(hypothesis.ty)),
                }
                for hypothesis in goal.hyps
            ],
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "section_path": self.section_path,
            "step_index": self.step_index,
            "visible_type": self.visible_type,
            "exported_type": self.exported_type,
            "exported_conclusion": self.exported_conclusion,
            "printed": self.printed,
            "arguments": [argument.to_dict() for argument in self.arguments],
            "callable_names": self.callable_names,
            "used_section_variables": self.used_section_variables,
            "required_section_variables": self.required_section_variables,
            "pending_section_arguments": [
                argument.to_dict() for argument in self.pending_section_arguments
            ],
            "goal": self.goal_summary(),
            "query_error": self.query_error,
        }


@dataclass
class SectionClosureComparison:
    name: str
    section: str
    closed: SectionContract
    before_close: SectionContract
    replayed: SectionContract

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "section": self.section,
            "closed": self.closed.to_dict(),
            "before_close": self.before_close.to_dict(),
            "replayed": self.replayed.to_dict(),
        }


@dataclass
class ContractCompatibility:
    candidate: str
    compatible: bool
    provided: List[str]
    missing_arguments: List[str]
    unused_provided: List[str]
    added_arguments: List[str] = field(default_factory=list)
    removed_arguments: List[str] = field(default_factory=list)
    added_identities: List[str] = field(default_factory=list)
    removed_identities: List[str] = field(default_factory=list)
    type_changes: List[Dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_']*"
_SECTION_KEYWORDS = (
    "Variables",
    "Variable",
    "Hypotheses",
    "Hypothesis",
    "Contexts",
    "Context",
    "Let",
    "Parameters",
    "Parameter",
    "Axioms",
    "Axiom",
    "Conjectures",
    "Conjecture",
)


@dataclass
class ParsedSectionDeclaration:
    name: str
    kind: str
    type_text: str
    raw_text: str
    definition: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _normalize_coq_text(text: str) -> str:
    return (
        text.replace("∀", "forall")
        .replace("λ", "fun")
        .replace("→", "->")
        .replace("⇒", "=>")
    )


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def pp_to_text(value: Any) -> str:
    """Best-effort conversion of a Coq Pp value (string or rich JSON) to text.

    coq-lsp normally renders diagnostic messages as plain strings, while
    ``proof/goals`` may return rich Pp structures depending on the server
    printing mode. The contract summaries only need comparable text.
    """

    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "".join(pp_to_text(item) for item in value)
    if isinstance(value, dict):
        for key in ("text", "str", "string", "msg", "message"):
            candidate = value.get(key)
            if isinstance(candidate, str):
                return candidate
        parts = [
            pp_to_text(item)
            for key, item in value.items()
            if key not in ("tag", "annotations", "annotation")
        ]
        return " ".join(part for part in parts if part)
    return str(value)


def _matching_bracket(text: str, start: int) -> int:
    opening = text[start]
    closing = {"(": ")", "[": "]", "{": "}"}[opening]
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return len(text) - 1


def _find_top_level(text: str, token: str) -> int:
    depth = 0
    index = 0
    while index <= len(text) - len(token):
        char = text[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and text.startswith(token, index):
            return index
        index += 1
    return -1


def _parse_binder_raw(raw: str) -> Tuple[List[str], str]:
    colon = _find_top_level(raw, ":")
    if colon < 0:
        return re.findall(_IDENTIFIER, raw), ""
    names = re.findall(_IDENTIFIER, raw[:colon])
    binder_type = _compact(_normalize_coq_text(raw[colon + 1 :]))
    return names, binder_type


def _parse_context_groups(rest: str) -> List[Tuple[List[str], str]]:
    groups = []
    index = 0
    while index < len(rest):
        while index < len(rest) and rest[index].isspace():
            index += 1
        if index >= len(rest):
            break
        if rest[index] not in "([{":
            return []
        end = _matching_bracket(rest, index)
        names, binder_type = _parse_binder_raw(rest[index + 1 : end])
        if names:
            groups.append((names, binder_type))
        index = end + 1
    return groups


def parse_section_declarations(text: str) -> List[ParsedSectionDeclaration]:
    """Parse a Coq section-local declaration command.

    It handles ``Variable``/``Variables``, ``Hypothesis``/``Hypotheses``,
    ``Context``/``Contexts``, ``Let``, and the axiom-like spellings that Coq
    accepts inside sections.
    """

    compact_text = _compact(_normalize_coq_text(text)).rstrip(".")
    while compact_text.startswith("#["):
        end = compact_text.find("]")
        if end < 0:
            return []
        compact_text = compact_text[end + 1 :].lstrip()
    if compact_text.startswith("Local "):
        compact_text = compact_text[len("Local ") :].lstrip()

    match = re.match(
        r"^(?P<keyword>" + "|".join(_SECTION_KEYWORDS) + r")\b(?P<rest>.*)$",
        compact_text,
    )
    if match is None:
        return []

    keyword = match.group("keyword")
    rest = match.group("rest").strip()
    kind = {
        "Variable": "variable",
        "Variables": "variable",
        "Hypothesis": "hypothesis",
        "Hypotheses": "hypothesis",
        "Context": "context",
        "Contexts": "context",
        "Let": "let",
        "Parameter": "variable",
        "Parameters": "variable",
        "Axiom": "hypothesis",
        "Axioms": "hypothesis",
        "Conjecture": "hypothesis",
        "Conjectures": "hypothesis",
    }[keyword]
    raw_text = _compact(text).rstrip(".")

    if keyword in ("Context", "Contexts") and rest.startswith("("):
        groups = _parse_context_groups(rest)
        if groups:
            return [
                ParsedSectionDeclaration(
                    name=name,
                    kind=kind,
                    type_text=binder_type,
                    raw_text=raw_text,
                )
                for names, binder_type in groups
                for name in names
            ]

    definition_index = _find_top_level(rest, ":=")
    if definition_index >= 0:
        declaration = rest[:definition_index].strip()
        definition = _compact(rest[definition_index + 2 :])
    else:
        declaration, definition = rest, None

    colon = _find_top_level(declaration, ":")
    if colon >= 0:
        name_part = declaration[:colon]
        type_text = _compact(declaration[colon + 1 :])
    else:
        name_part = declaration
        type_text = ""

    names = re.findall(_IDENTIFIER, name_part)
    return [
        ParsedSectionDeclaration(
            name=name,
            kind=kind,
            type_text=type_text,
            raw_text=raw_text,
            definition=definition,
        )
        for name in names
    ]


def parse_binder_groups(type_text: str) -> List[Tuple[List[str], str, str]]:
    """Parse leading ``forall`` binder groups from a printed Coq type."""

    text = _compact(_normalize_coq_text(type_text))
    if text.startswith("forall "):
        text = text[len("forall ") :].lstrip()

    groups: List[Tuple[List[str], str, str]] = []
    index = 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text) or text[index] == ",":
            break

        if text[index] in "([{":
            end = _matching_bracket(text, index)
            names, binder_type = _parse_binder_raw(text[index + 1 : end])
            groups.append((names, binder_type, text[index]))
            index = end + 1
        else:
            end = index
            depth = 0
            while end < len(text):
                char = text[end]
                if char in "([{":
                    depth += 1
                elif char in ")]}":
                    depth = max(0, depth - 1)
                elif char == "," and depth == 0:
                    break
                end += 1
            raw = text[index:end].strip()
            if raw:
                names, binder_type = _parse_binder_raw(raw)
                groups.append((names, binder_type, ""))
            index = end

        while index < len(text) and text[index].isspace():
            index += 1
        if index < len(text) and text[index] == ",":
            break

    return groups


def _type_tail(message_tail: str) -> str:
    stop = re.search(
        r"(?m)^\s*Arguments\s|^\s*Expands to:|^\s*.+\buses section variables?",
        message_tail,
    )
    if stop is not None:
        message_tail = message_tail[: stop.start()]
    return _compact(_normalize_coq_text(message_tail))


def parse_printed_type(message: Optional[str], name: str) -> str:
    """Extract the printed type from a ``Check`` or ``Print`` message."""

    if not message:
        return ""
    escaped = re.escape(name)
    check_match = re.search(
        r"(?m)^\s*" + escaped + r"\s*(?:\n\s*)?:\s*", message
    )
    if check_match is not None:
        return _type_tail(message[check_match.end() :])

    inline_match = re.search(r"\b" + escaped + r"\b\s*:\s*", message)
    if inline_match is not None and not message.lstrip().startswith("Arguments"):
        return _type_tail(message[inline_match.end() :])

    print_match = re.search(r"(?m)^\s*:\s*", message)
    if print_match is not None:
        return _type_tail(message[print_match.end() :])
    return ""


def parse_used_section_variables(printed: str) -> List[str]:
    lines = printed.splitlines()
    for index, line in enumerate(lines):
        match = re.search(r"\buses section variables?\s*(.*)", line)
        if match is None:
            continue
        parts = [match.group(1).strip()]
        for continuation in lines[index + 1 :]:
            candidate = continuation.strip()
            if not candidate:
                break
            tokens = [
                token
                for token in re.split(r"[,\s]+", candidate.rstrip("."))
                if token
            ]
            if not all(re.fullmatch(_IDENTIFIER, token) for token in tokens):
                break
            parts.append(candidate)
        text = " ".join(parts).strip().rstrip(".")
        variables = re.split(r"[,\s]+", text)
        return [
            variable
            for variable in variables
            if re.fullmatch(_IDENTIFIER, variable)
        ]
    return []


def parse_lambda_binders(printed: str, name: str) -> List[Tuple[str, str]]:
    assignment = re.search(r"\b" + re.escape(name) + r"\b\s*=\s*", printed)
    if assignment is None:
        return []
    tail = printed[assignment.end() :]
    fun_match = re.search(r"\bfun\b", tail)
    if fun_match is None:
        return []

    start = fun_match.end()
    depth = 0
    arrow_index: Optional[int] = None
    for index in range(start, len(tail) - 1):
        char = tail[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and tail[index : index + 2] == "=>":
            arrow_index = index
            break
    if arrow_index is None:
        return []

    binder_text = tail[start:arrow_index]
    result: List[Tuple[str, str]] = []
    for names, binder_type, _bracket in parse_binder_groups(
        "forall " + binder_text
    ):
        for binder_name in names:
            result.append((binder_name, binder_type))
    return result


def parse_arguments_line(printed: str, name: str) -> str:
    match = re.search(r"(?m)^\s*Arguments\s+" + re.escape(name) + r"\b", printed)
    if match is None:
        return ""
    tail = printed[match.start() :]
    stop = re.search(r"\buses section variables?|^\s*Expands to:", tail, re.M)
    if stop is not None:
        line_start = tail.rfind("\n", 0, stop.start()) + 1
        tail = tail[:line_start]
    return _compact(tail)


def parse_arguments_names(printed: str, name: str) -> List[str]:
    arguments_line = parse_arguments_line(printed, name)
    if not arguments_line:
        return []
    block = re.sub(r"^\s*Arguments\s+" + re.escape(name) + r"\b", "", arguments_line)
    block = re.sub(r"%[A-Za-z0-9_]+", " ", block)
    return re.findall(_IDENTIFIER + r"|_", block)


class SectionContractInspector:
    """Inspect internal goals and section-exported signatures."""

    def __init__(self, proof_file: "ProofFile"):
        self.proof_file = proof_file
        self.context = proof_file.context
        self._step_index_cache: Dict[int, int] = {}
        self.query_batches = 0
        self.query_commands = 0

    def bookkeeping(self) -> Dict[str, Any]:
        """Return bounded section-aware bookkeeping counters.

        The inspector never stores a copy of every step environment. Its
        auxiliary state is the set of section frames (each holding only its
        own declarations) plus the number of query batches actually sent.
        """

        frames = self.context.section_frames
        terms = getattr(self.context, "terms", {})
        return {
            "steps": len(self.proof_file.steps),
            "section_frames": len(frames),
            "section_declarations": sum(len(frame.declarations) for frame in frames),
            "frames": [
                {
                    "name": frame.name,
                    "path": list(frame.path),
                    "declarations": len(frame.declarations),
                }
                for frame in frames
            ],
            "query_batches": self.query_batches,
            "query_commands": self.query_commands,
            "context_terms": len(terms) if hasattr(terms, "__len__") else 0,
        }

    def _step_index(self, step: Step) -> int:
        key = id(step)
        if key in self._step_index_cache:
            return self._step_index_cache[key]
        for index, current in enumerate(self.proof_file.steps):
            same_range = (
                current.ast is not None
                and step.ast is not None
                and current.ast.range == step.ast.range
            )
            if current is step or same_range:
                self._step_index_cache[key] = index
                return index
        raise SectionContractNotFound("step for section declaration")

    def _frame_bounds(self, frame: SectionFrame) -> Tuple[int, Optional[int]]:
        begin = self._step_index(frame.begin_step)
        end = None if frame.end_step is None else self._step_index(frame.end_step)
        return begin, end

    def _target_frame(self, step_index: int) -> Optional[SectionFrame]:
        target = None
        for frame in self.context.section_frames:
            begin, end = self._frame_bounds(frame)
            if begin <= step_index and (end is None or step_index < end):
                if target is None or len(frame.path) >= len(target.path):
                    target = frame
        return target

    def _visible_declaration(
        self, name: str, step_index: int
    ) -> Optional[SectionDeclaration]:
        candidates = []
        for frame in self.context.section_frames:
            begin, end = self._frame_bounds(frame)
            if begin > step_index or (end is not None and step_index >= end):
                continue
            for declaration in frame.declarations:
                declaration_index = self._step_index(declaration.step)
                if declaration_index < step_index and declaration.name == name:
                    candidates.append(
                        (declaration_index, len(frame.path), declaration)
                    )
        if not candidates:
            return None
        return max(candidates, key=lambda candidate: candidate[:2])[2]

    def find_step_index(self, name: str) -> int:
        term = self.context.get_term(name)
        if term is not None:
            for index, step in enumerate(self.proof_file.steps):
                if self._same_step(step, term.step):
                    return index

        short_name = name.rsplit(".", 1)[-1]
        for index, step in enumerate(self.proof_file.steps):
            if short_name in self.context.declared_names(step):
                return index
            match = re.match(
                r"^(?:Lemma|Theorem|Fact|Remark|Corollary|Proposition|Property)\s+("
                + _IDENTIFIER
                + r")\b",
                step.short_text,
            )
            if match and match.group(1) == short_name:
                return index
        raise SectionContractNotFound(name)

    @staticmethod
    def _same_step(left: Step, right: Step) -> bool:
        if left is right:
            return True
        if left.ast is None or right.ast is None:
            return False
        return left.ast.range == right.ast.range

    def find_section_end_index(self, section_name: str) -> int:
        for frame in self.context.section_frames:
            if frame.name == section_name and frame.end_step is not None:
                return self._step_index(frame.end_step)
        for index, step in enumerate(self.proof_file.steps):
            expression = self.context.expr(step)
            if expression[0] != "VernacEndSegment":
                continue
            try:
                name = expression[1]["v"][1]
            except (IndexError, KeyError, TypeError):
                continue
            if name == section_name:
                return index
        raise SectionContractNotFound(f"section {section_name}")

    def _coq_query_name(self, name: str) -> str:
        if "." in name:
            return name
        term = self.context.get_term(name)
        module = getattr(term, "module", None)
        if module:
            return ".".join([*module, name])
        candidates = [
            key
            for key in self.context.terms
            if key == name or key.endswith("." + name)
        ]
        if len(candidates) == 1:
            return candidates[0]
        return name

    def _internal_goal(
        self, step_index: int, name: str
    ) -> Optional[GoalAnswer]:
        try:
            step = self.proof_file.steps[step_index]
            proofs = getattr(self.proof_file, "proofs", [])
            open_proofs = getattr(self.proof_file, "open_proofs", [])
            for proof in proofs + open_proofs:
                if proof.ast.range != step.ast.range:
                    continue
                if proof.steps:
                    goals = proof.steps[0].goals
                    if goals is not None and goals.goals is not None:
                        return goals
            return self.proof_file.get_goals_at(step.ast.range.end)
        except Exception:
            return None

    def _state(
        self, target: Optional[SectionFrame], active_frames: List[SectionFrame]
    ) -> str:
        if target is None:
            return "top-level"
        if any(frame.frame_id == target.frame_id for frame in active_frames):
            return "section-open"
        if active_frames:
            return "section-closed"
        return "all-sections-closed"

    def snapshots(
        self, names: List[str], include_goal: bool = True
    ) -> List[SectionContract]:
        if not names:
            return []

        query_names = {name: self._coq_query_name(name) for name in names}
        queries = [("Print", query_names[name]) for name in names]
        queries += [("Check", query_names[name]) for name in names]
        self.query_batches += 1
        self.query_commands += len(queries)
        query_failure: Optional[str] = None
        try:
            messages = self.proof_file.query_coq_messages(queries)
        except Exception as exc:
            messages = {}
            query_failure = f"{type(exc).__name__}: {exc}"

        active_frames = self.context.active_section_frames
        active_path = list(active_frames[-1].path) if active_frames else []
        contracts: List[SectionContract] = []
        for name in names:
            step_index = self.find_step_index(name)
            query_name = query_names[name]
            printed = messages.get(("Print", query_name)) or ""
            checked = messages.get(("Check", query_name)) or ""
            query_error = query_failure
            if query_error is None and not printed and not checked:
                query_error = f"Coq returned no Print/Check message for {query_name}"
            elif checked.lstrip().startswith("Error") or printed.lstrip().startswith(
                "Error"
            ):
                query_error = checked or printed

            visible_type = parse_printed_type(checked, query_name)
            if not visible_type:
                visible_type = parse_printed_type(printed, query_name)
            binders = parse_lambda_binders(printed, query_name)
            if not binders and visible_type:
                binders = [
                    (binder_name, binder_type)
                    for names_in_group, binder_type, _bracket in parse_binder_groups(
                        visible_type
                    )
                    for binder_name in names_in_group
                ]

            used_variables = parse_used_section_variables(printed)
            arguments_line = parse_arguments_line(printed, query_name)
            target = self._target_frame(step_index)
            target_path = list(target.path) if target is not None else []
            state = self._state(target, active_frames)

            arguments: List[SectionArgument] = []
            for argument_index, (argument_name, binder_type) in enumerate(binders):
                declaration = self._visible_declaration(argument_name, step_index)
                if declaration is not None:
                    arguments.append(
                        SectionArgument(
                            name=argument_name,
                            type=binder_type or declaration.type_text,
                            kind=f"section-{declaration.kind}",
                            scope=".".join(declaration.section_path),
                            source_name=declaration.name,
                            referenced=True,
                            index=argument_index,
                            identity=declaration.identity,
                            declaration_step=self._step_index(declaration.step),
                        )
                    )
                else:
                    arguments.append(
                        SectionArgument(
                            name=argument_name,
                            type=binder_type,
                            kind="declaration-binder",
                            scope=".".join(target_path),
                            source_name=argument_name,
                            referenced=True,
                            index=argument_index,
                            identity=(
                                f"declaration:{name}:step-{step_index}:"
                                f"{argument_index}:{argument_name}"
                            ),
                            declaration_step=step_index,
                        )
                    )

            pending: List[SectionArgument] = []
            argument_names = {argument.name for argument in arguments}
            for variable_name in used_variables:
                if variable_name in argument_names:
                    continue
                declaration = self._visible_declaration(variable_name, step_index)
                pending.append(
                    SectionArgument(
                        name=variable_name,
                        type=declaration.type_text if declaration else "",
                        kind=(
                            f"section-{declaration.kind}"
                            if declaration is not None
                            else "section-variable"
                        ),
                        scope=".".join(declaration.section_path)
                        if declaration is not None
                        else "",
                        source_name=variable_name,
                        referenced=True,
                        index=len(pending),
                        identity=declaration.identity
                        if declaration is not None
                        else f"section-variable:{variable_name}",
                        declaration_step=self._step_index(declaration.step)
                        if declaration is not None
                        else None,
                    )
                )

            goal = self._internal_goal(step_index, name) if include_goal else None
            contracts.append(
                SectionContract(
                    name=name,
                    state=state,
                    section_path=active_path,
                    step_index=step_index,
                    visible_type=visible_type,
                    printed=printed,
                    arguments=arguments,
                    used_section_variables=used_variables,
                    pending_section_arguments=pending,
                    goal=goal,
                    query_error=query_error,
                    arguments_line=arguments_line,
                )
            )
        return contracts

    def snapshot(self, name: str, include_goal: bool = True) -> SectionContract:
        return self.snapshots([name], include_goal=include_goal)[0]

    def compare_closure(
        self, names: List[str], section_name: str
    ) -> List[SectionClosureComparison]:
        """Compare the closed, pre-close, and replayed states of a section.

        The navigation pointer is left at the replayed closed state.
        """

        end_index = self.find_section_end_index(section_name)
        target_taken = end_index + 1
        self.proof_file.exec(target_taken - self.proof_file.steps_taken)
        closed = self.snapshots(names)

        self.proof_file.exec(-1)
        before_close = self.snapshots(names)

        self.proof_file.exec(1)
        replayed = self.snapshots(names)

        return [
            SectionClosureComparison(
                name=name,
                section=section_name,
                closed=closed[index],
                before_close=before_close[index],
                replayed=replayed[index],
            )
            for index, name in enumerate(names)
        ]


def _argument_key(argument: SectionArgument) -> str:
    if argument.kind.startswith("section-") and argument.identity:
        return argument.identity
    return f"declaration-binder:{argument.name}:{argument.type}"


def compare_contracts(
    primary: SectionContract, candidate: SectionContract
) -> ContractCompatibility:
    primary_by_identity = {
        _argument_key(argument): argument for argument in primary.arguments
    }
    candidate_by_identity = {
        _argument_key(argument): argument for argument in candidate.arguments
    }
    added_identities = [
        identity
        for identity in candidate_by_identity
        if identity not in primary_by_identity
    ]
    removed_identities = [
        identity
        for identity in primary_by_identity
        if identity not in candidate_by_identity
    ]
    type_changes = [
        {
            "identity": identity,
            "primary": primary_by_identity[identity].type,
            "candidate": candidate_by_identity[identity].type,
        }
        for identity in primary_by_identity
        if identity in candidate_by_identity
        and primary_by_identity[identity].type != candidate_by_identity[identity].type
    ]
    added = [candidate_by_identity[identity].name for identity in added_identities]
    removed = [primary_by_identity[identity].name for identity in removed_identities]
    return ContractCompatibility(
        candidate=candidate.name,
        compatible=not added_identities
        and not removed_identities
        and not type_changes,
        provided=primary.callable_names,
        missing_arguments=removed,
        unused_provided=[],
        added_arguments=added,
        removed_arguments=removed,
        added_identities=added_identities,
        removed_identities=removed_identities,
        type_changes=type_changes,
    )


def check_contract_arguments(
    contract: SectionContract,
    provided_names: List[str],
    aliases: Optional[Dict[str, str]] = None,
) -> ContractCompatibility:
    aliases = aliases or {}
    provided = list(provided_names)
    required = contract.callable_names
    resolved_required = {
        name: aliases.get(name, name) for name in required
    }
    missing = [
        name
        for name, external_name in resolved_required.items()
        if external_name not in provided
    ]
    accepted = set(resolved_required.values()) | set(required)
    unused = [name for name in provided if name not in accepted]
    return ContractCompatibility(
        candidate=contract.name,
        compatible=not missing,
        provided=provided,
        missing_arguments=missing,
        unused_provided=unused,
    )
