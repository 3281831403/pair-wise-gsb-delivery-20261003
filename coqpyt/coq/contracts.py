"""Proof-ending contracts and reduction-status types for CoqPyt.

A Coq proof segment can be closed in two ways that matter for the
computational behavior of the declared constant:

* ``Qed`` performs a *logical closure*: the declaration is sealed as an
  opaque proof.  The name remains referenceable at the type level and the
  stated property is available through its type, but downstream reduction
  cannot unfold the witness (a ``Compute`` of the projection stays stuck).

* ``Defined`` preserves *reducibility*: the declaration keeps its
  transparent body, so downstream proofs can reduce the returned witness
  to a concrete value (for example ``6``).

This module defines the small, dependency-free vocabulary used by the
ProofFile interaction entry and by the targeted reduction inspector.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union


class ProofContract(str, Enum):
    """The closing contract requested for a proof segment."""

    LOGICAL = "logical"
    """Logical closure via ``Qed`` (opaque after closing)."""

    REDUCIBLE = "reducible"
    """Reducibility-preserving closure via ``Defined`` (transparent)."""

    # Convenient aliases for callers that think in Coq terminators.
    QED = "logical"
    DEFINED = "reducible"

    @classmethod
    def coerce(cls, value: Optional[Union["ProofContract", str]]) -> "ProofContract":
        """Coerce an enum member or a textual contract/terminator name."""
        if value is None:
            return cls.LOGICAL
        if isinstance(value, ProofContract):
            return value
        if isinstance(value, ClosureKind):
            mapped = CONTRACT_BY_CLOSURE.get(value)
            if mapped is None:
                raise ValueError(f"Closure {value!r} does not define a contract")
            return mapped
        text = str(value).strip().lower().rstrip(".")
        aliases = {
            "logical": cls.LOGICAL,
            "qed": cls.LOGICAL,
            "opaque": cls.LOGICAL,
            "closed": cls.LOGICAL,
            "logic": cls.LOGICAL,
            "reducible": cls.REDUCIBLE,
            "defined": cls.REDUCIBLE,
            "transparent": cls.REDUCIBLE,
            "compute": cls.REDUCIBLE,
            "computable": cls.REDUCIBLE,
        }
        if text in aliases:
            return aliases[text]
        raise ValueError(
            f"Unknown proof contract {value!r}. Expected one of: "
            f"logical/qed or reducible/defined."
        )

    @property
    def terminator(self) -> str:
        """The Coq closing command implementing this contract."""
        return "Qed." if self is ProofContract.LOGICAL else "Defined."

    @property
    def closure(self) -> "ClosureKind":
        return ClosureKind.QED if self is ProofContract.LOGICAL else ClosureKind.DEFINED


class ClosureKind(str, Enum):
    """The terminator actually found at the end of a proof segment."""

    QED = "Qed"
    DEFINED = "Defined"
    ADMITTED = "Admitted"
    ABORT = "Abort"
    UNKNOWN = "unknown"


CONTRACT_BY_CLOSURE: Dict[ClosureKind, ProofContract] = {
    ClosureKind.QED: ProofContract.LOGICAL,
    ClosureKind.DEFINED: ProofContract.REDUCIBLE,
}


class ReductionStatus(str, Enum):
    """Explicit outcome of a targeted reduction query."""

    OK = "ok"
    """The query produced a reducible result (possibly a constructor term)."""

    STUCK = "stuck"
    """Reduction ran but an opaque constant/residual match remains."""

    ERROR = "error"
    """Coq rejected the query or the probe failed."""

    BUDGET_EXCEEDED = "budget_exceeded"
    """The Coq/LSP budget (timeout) was exhausted; no value was produced."""

    UNAVAILABLE = "unavailable"
    """The reduction backend/session is not available."""


@dataclass
class ProofEndResult:
    """Result of ending a named proof with a chosen contract."""

    name: str
    requested: Optional[ProofContract]
    closure: ClosureKind
    observed: Optional[ProofContract]
    accepted: bool
    step_index: Optional[int] = None
    text: str = ""
    message: str = ""

    def __bool__(self) -> bool:
        return self.accepted

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "requested": self.requested.value if self.requested else None,
            "closure": self.closure.value,
            "observed": self.observed.value if self.observed else None,
            "accepted": self.accepted,
            "step_index": self.step_index,
            "text": self.text,
            "message": self.message,
        }


@dataclass
class ReductionResult:
    """Result of checking the reduction of one selected declaration."""

    name: str
    status: ReductionStatus
    value: Optional[str] = None
    type_text: Optional[str] = None
    concrete: bool = False
    expected: Optional[str] = None
    matches_expected: Optional[bool] = None
    elapsed: float = 0.0
    budget: Optional[float] = None
    error: Optional[str] = None
    raw: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status.value,
            "value": self.value,
            "type": self.type_text,
            "concrete": self.concrete,
            "expected": self.expected,
            "matches_expected": self.matches_expected,
            "elapsed": round(self.elapsed, 6),
            "budget": self.budget,
            "error": self.error,
        }


@dataclass
class TargetContractCheck:
    """Outcome of checking a downstream target against its required contract."""

    target: str
    required: ProofContract
    accepted: bool
    reason: str
    marker_source: Optional[str] = None
    proof: Optional[ProofEndResult] = None
    reduction: Optional[ReductionResult] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "required": self.required.value,
            "accepted": self.accepted,
            "reason": self.reason,
            "marker_source": self.marker_source,
            "proof": self.proof.to_dict() if self.proof else None,
            "reduction": self.reduction.to_dict() if self.reduction else None,
        }


@dataclass
class BatchReductionReport:
    """Results for a sequence of independently selected declarations."""

    results: List[ReductionResult] = field(default_factory=list)
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return all(result.status in (ReductionStatus.OK, ReductionStatus.STUCK)
                   for result in self.results)

    def by_name(self) -> Dict[str, ReductionResult]:
        return {result.name: result for result in self.results}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "elapsed": round(self.elapsed, 6),
            "results": [result.to_dict() for result in self.results],
        }


_TERMINATOR_RE = re.compile(r"\b(Qed|Defined|Admitted|Abort)\s*\.")
_DECL_NAME_RE = re.compile(
    r"^\s*(?:Local\s+)?(?:Global\s+)?(?:Private\s+)?"
    r"(?:Definition|Lemma|Theorem|Example|Corollary|Remark|Proposition|"
    r"Property|Fact|Function|Fixpoint|CoFixpoint|Program\s+(?:Definition|Lemma))"
    r"\s+([A-Za-z_][A-Za-z0-9_']*)",
)
_MARKER_RE = re.compile(r"coqpyt[-\s]?contract\s*[:=]\s*([A-Za-z]+)", re.IGNORECASE)
_MARKER_RE2 = re.compile(r"@contract\s*\(\s*([A-Za-z]+)\s*\)", re.IGNORECASE)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def closure_kind_from_text(text: Optional[str]) -> ClosureKind:
    """Return the closing command found in a proof-ending step/script."""
    if not text:
        return ClosureKind.UNKNOWN
    matches = list(_TERMINATOR_RE.finditer(text))
    if not matches:
        return ClosureKind.UNKNOWN
    keyword = matches[-1].group(1)
    return ClosureKind(keyword)


def contract_from_closure(kind: ClosureKind) -> Optional[ProofContract]:
    return CONTRACT_BY_CLOSURE.get(kind)


def contract_matches(
    required: ProofContract,
    observed: Optional[ProofContract],
    *,
    strict: bool = True,
) -> bool:
    """Whether an observed ending satisfies a target's required contract.

    In strict mode (the default) the correspondence is one-to-one: a
    ``reducible`` target only accepts a ``Defined`` ending and a
    ``logical`` target only accepts a ``Qed`` ending.  With
    ``strict=False`` a transparent (``Defined``) closure also satisfies a
    logical requirement, since it is still a complete logical proof.
    """
    if observed is None:
        return False
    if strict:
        return required is observed
    if required is ProofContract.LOGICAL:
        return observed in (ProofContract.LOGICAL, ProofContract.REDUCIBLE)
    return observed is ProofContract.REDUCIBLE


def extract_declared_name(text: Optional[str]) -> Optional[str]:
    """Extract the declared name from a declaration step text."""
    if not text:
        return None
    for line in text.splitlines():
        match = _DECL_NAME_RE.match(line)
        if match:
            return match.group(1)
    match = _DECL_NAME_RE.match(text)
    return match.group(1) if match else None


def split_vernac_commands(text: str) -> List[str]:
    """Split a proof/vernac script into individual commands.

    The splitter is aware of Coq nested block comments ``(* ... *)``,
    string literals and qualified identifiers (dots between identifier
    characters are not command terminators).  Each returned command keeps
    its internal text but has surrounding whitespace stripped; callers that
    insert commands into CoqPyt should prepend a newline themselves.
    """
    commands: List[str] = []
    start = 0
    index = 0
    length = len(text)
    comment_depth = 0
    quote: Optional[str] = None
    while index < length:
        char = text[index]
        nxt = text[index + 1] if index + 1 < length else ""
        if quote is not None:
            if char == "\\" and index + 1 < length:
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if comment_depth > 0:
            if char == "(" and nxt == "*":
                comment_depth += 1
                index += 2
                continue
            if char == "*" and nxt == ")":
                comment_depth -= 1
                index += 2
                continue
            index += 1
            continue
        if char == "(" and nxt == "*":
            comment_depth = 1
            index += 2
            continue
        if char == '"':
            quote = '"'
            index += 1
            continue
        if char == "'" and (index + 1 >= length or not (text[index + 1].isspace())):
            # Coq character/quote delimiter; treat as a string-ish region
            # only when it looks like a char literal ('x').
            if index + 2 < length and text[index + 2] == "'":
                index += 3
                continue
        if char == ".":
            after = text[index + 1] if index + 1 < length else ""
            before = text[index - 1] if index > 0 else ""
            # A command terminator is a dot followed by whitespace/end or
            # by another dot/comment boundary.  Dots inside qualified
            # names sit between identifier characters.
            is_qualifier_dot = before.isalnum() or before in "_'"
            if after == "" or after.isspace() or after == "\n" or after == "\r":
                command = text[start : index + 1].strip()
                if command:
                    commands.append(command)
                start = index + 1
            elif not is_qualifier_dot and after in (" ", "\t"):
                command = text[start : index + 1].strip()
                if command:
                    commands.append(command)
                start = index + 1
        index += 1
    tail = text[start:].strip()
    if tail:
        commands.append(tail)
    return commands


def parse_contract_markers(text: str) -> Dict[str, ProofContract]:
    """Map declaration names to the contract required by nearby markers.

    Supported marker spellings (in Coq comments):
      ``(* @coqpyt-contract: reducible *)``
      ``(* coqpyt-contract = logical *)``
      ``(* @contract(reducible) *)``
    The marker must appear on its own line immediately above the
    declaration it constrains.
    """
    markers: Dict[str, ProofContract] = {}
    pending: Optional[ProofContract] = None
    for raw_line in text.splitlines():
        marker_match = _MARKER_RE.search(raw_line) or _MARKER_RE2.search(raw_line)
        if marker_match:
            try:
                pending = ProofContract.coerce(marker_match.group(1))
            except ValueError:
                pending = None
            continue
        name = extract_declared_name(raw_line)
        if name is not None and pending is not None:
            markers[name] = pending
            pending = None
        elif raw_line.strip() == "":
            # A blank line between marker and declaration is tolerated by
            # keeping the pending marker; only a non-declaration code line
            # clears it below.
            continue
        elif not raw_line.strip().startswith("(*"):
            # Any other vernac line breaks the marker association.
            if extract_declared_name(raw_line) is None:
                pending = None
    return markers


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def normalize_value(text: Optional[str]) -> str:
    """Normalize a printed Coq value for literal comparison."""
    if text is None:
        return ""
    text = strip_ansi(text)
    text = text.replace("\r", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_compute_output(
    message: Optional[str],
) -> Tuple[Optional[str], Optional[str], bool]:
    """Parse a coq-lsp/Coq ``Compute`` diagnostic message.

    Returns ``(body, type_text, is_error)``.  The conventional format is
    ``= <body>\\n: <type>`` (the body may span several lines).
    """
    if message is None:
        return None, None, True
    text = normalize_value(message)
    if not text:
        return None, None, True
    lines = [line.strip() for line in strip_ansi(message).replace("\r", "").split("\n")]
    eq_index = None
    for i, line in enumerate(lines):
        if line.startswith("="):
            eq_index = i
            break
    if eq_index is None:
        return None, None, True
    first = lines[eq_index][1:].strip()
    type_text: Optional[str] = None
    body_lines: List[str] = []
    if first:
        body_lines.append(first)
    for line in lines[eq_index + 1 :]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(":") and type_text is None:
            type_text = stripped[1:].strip()
        else:
            body_lines.append(stripped)
    body = normalize_value(" ".join(body_lines))
    is_error = False
    if not body:
        is_error = True
    return body or None, type_text, is_error


_STUCK_PATTERNS = (
    re.compile(r"\blet\s*\("),
    re.compile(r"\blet\b.*\b:=.*\bin\b"),
    re.compile(r"\bmatch\b.*\bwith\b"),
)


def looks_stuck(body: Optional[str], stuck_names: Optional[List[str]] = None) -> bool:
    """Heuristic: a printed result still contains an opaque residual."""
    if not body:
        return True
    if any(pattern.search(body) for pattern in _STUCK_PATTERNS):
        return True
    for name in stuck_names or []:
        pattern = rf"(?<![A-Za-z0-9_']){re.escape(name)}(?![A-Za-z0-9_'])"
        if name and re.search(pattern, body):
            return True
    return False


def build_reduction_result(
    name: str,
    message: Optional[str],
    *,
    elapsed: float = 0.0,
    budget: Optional[float] = None,
    expected: Optional[str] = None,
    stuck_names: Optional[List[str]] = None,
    severity: Optional[int] = None,
) -> ReductionResult:
    """Classify a raw Compute diagnostic into a :class:`ReductionResult`."""
    raw = message
    body, type_text, parse_error = parse_compute_output(message)
    if parse_error or (severity == 1 and body is None):
        return ReductionResult(
            name=name,
            status=ReductionStatus.ERROR,
            error=normalize_value(message)[:1000] or "No Compute output received",
            raw=raw,
            elapsed=elapsed,
            budget=budget,
        )
    matches: Optional[bool] = None
    concrete = not looks_stuck(body, stuck_names)
    if expected is not None:
        matches = normalize_value(body) == normalize_value(expected)
        if matches:
            concrete = True
            status = ReductionStatus.OK
        elif looks_stuck(body, stuck_names):
            status = ReductionStatus.STUCK
        else:
            status = ReductionStatus.OK
    else:
        status = (
            ReductionStatus.STUCK
            if looks_stuck(body, stuck_names)
            else ReductionStatus.OK
        )
    return ReductionResult(
        name=name,
        status=status,
        value=body,
        type_text=type_text,
        concrete=concrete,
        expected=expected,
        matches_expected=matches,
        elapsed=elapsed,
        budget=budget,
        raw=raw,
    )
