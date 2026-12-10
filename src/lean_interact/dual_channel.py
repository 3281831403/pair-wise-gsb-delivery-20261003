"""Context-isolated dual-channel partitioning with Lean kernel evidence.

The module keeps the data partition, condition identity, accepted Lean
declarations, and persisted evidence in one append-only session ledger.  The
pure-Python partition logic is independent of Lean; the optional
:class:`LeanProofVerifier` turns each decidable condition into a small Lean
check that proves the two ordered channels, their exact sequences, and the
complementary length invariant.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from lean_interact.interface import Command, LeanError


SCHEMA_VERSION = 1
EVIDENCE_LIMIT_BYTES = 12 * 1024 * 1024


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def namespace_for(session_id: str, context_id: str) -> str:
    return "DualChannel_N" + digest_text(f"{session_id}\0{context_id}")[:16]


def render_lean_scalar(value: Any, lean_type: str) -> str:
    if lean_type == "Nat":
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"Expected a Nat value, got {value!r}")
        return str(value)
    if lean_type == "Bool":
        if isinstance(value, bool):
            return "true" if value else "false"
        raise TypeError(f"Expected a Bool value, got {value!r}")
    if lean_type == "String":
        return json.dumps(str(value), ensure_ascii=False)
    raise ValueError(f"Unsupported Lean type: {lean_type}")


def lean_list_literal(values: Sequence[Any], lean_type: str) -> str:
    return "[" + ", ".join(render_lean_scalar(value, lean_type) for value in values) + "]"


class SampleRecord(BaseModel):
    position: int = Field(ge=0)
    value: Any
    occurrence: int = Field(ge=0, default=0)
    value_digest: str


class ChannelResult(BaseModel):
    channel: Literal["left", "right"]
    predicate_side: Literal["true", "false"]
    label: str
    samples: list[SampleRecord] = Field(default_factory=list)
    values: list[Any] = Field(default_factory=list)
    positions: list[int] = Field(default_factory=list)
    count: int = 0

    @property
    def is_empty(self) -> bool:
        return self.count == 0


class ItemFailure(BaseModel):
    position: int
    value: Any
    error: str


class ConditionRecord(BaseModel):
    name: str
    predicate_id: str
    expression: str
    lean_type: str = "Nat"
    lean_expression: str | None = None
    decidable: bool = False
    decidability_reason: str | None = None
    origin: str = "custom"


class PartitionCondition:
    """A named partitioning predicate with optional Lean verification text."""

    def __init__(
        self,
        name: str,
        predicate: Callable[[Any], bool],
        *,
        expression: str | None = None,
        lean_expression: str | None = None,
        lean_type: str = "Nat",
        predicate_id: str | None = None,
        decidable: bool | None = None,
        decidability_reason: str | None = None,
        origin: str = "custom",
    ) -> None:
        self.name = name
        self.predicate = predicate
        self.lean_expression = lean_expression
        self.lean_type = lean_type
        self.expression = expression or lean_expression or name
        identity = canonical_json(
            {
                "lean_type": lean_type,
                "lean_expression": lean_expression,
                "expression": self.expression,
            }
        )
        self.predicate_id = predicate_id or "pred_" + digest_text(identity)[:16]
        if decidable is None:
            decidable = lean_expression is not None and callable(predicate)
        self.decidable = bool(decidable)
        self.decidability_reason = decidability_reason
        if self.decidable and lean_expression is None:
            self.decidable = False
            self.decidability_reason = "A Python predicate is available, but no decidable Lean expression was supplied."
        self.origin = origin

    def evaluate(self, value: Any) -> bool:
        return bool(self.predicate(value))

    def record(self) -> ConditionRecord:
        return ConditionRecord(
            name=self.name,
            predicate_id=self.predicate_id,
            expression=self.expression,
            lean_type=self.lean_type,
            lean_expression=self.lean_expression,
            decidable=self.decidable,
            decidability_reason=self.decidability_reason,
            origin=self.origin,
        )


class PredicateSpec(BaseModel):
    """Serializable small predicate DSL used by the demo and CLI."""

    model_config = ConfigDict(extra="forbid")

    name: str = "condition"
    kind: Literal[
        "always_true",
        "always_false",
        "eq",
        "ne",
        "lt",
        "le",
        "gt",
        "ge",
        "starts_with",
        "ends_with",
        "contains",
        "length_eq",
        "and",
        "or",
        "not",
    ] = "always_true"
    value: Any = None
    children: list["PredicateSpec"] = Field(default_factory=list)
    lean_type: Literal["Nat", "String", "Bool"] = "Nat"

    def fingerprint(self) -> str:
        return "pred_" + digest_text(canonical_json(self.model_dump(exclude={"name"}, mode="json")))[:16]

    def describe(self) -> str:
        if self.kind in {"always_true", "always_false"}:
            return self.kind
        if self.kind in {"and", "or", "not"}:
            if self.kind == "not":
                return f"not({self.children[0].describe()})"
            joiner = " && " if self.kind == "and" else " || "
            return "(" + joiner.join(child.describe() for child in self.children) + ")"
        if self.kind == "length_eq":
            return f"length(x) == {self.value!r}"
        if self.kind in {"starts_with", "ends_with", "contains"}:
            return f"x.{self.kind}({self.value!r})"
        operators = {
            "eq": "==",
            "ne": "!=",
            "lt": "<",
            "le": "<=",
            "gt": ">",
            "ge": ">=",
        }
        return f"x {operators[self.kind]} {self.value!r}"

    def _compile_body(self) -> tuple[Callable[[Any], bool], str]:
        kind = self.kind
        lean_type = self.lean_type

        if kind == "always_true":
            return (lambda _value: True, "true")
        if kind == "always_false":
            return (lambda _value: False, "false")

        literal = render_lean_scalar(self.value, lean_type)

        if kind == "eq":
            expected = self.value
            return (lambda value, expected=expected: value == expected, f"x == {literal}")
        if kind == "ne":
            expected = self.value
            return (lambda value, expected=expected: value != expected, f"!(x == {literal})")
        if kind in {"lt", "le", "gt", "ge"}:
            operators = {"lt": "<", "le": "<=", "gt": ">", "ge": ">="}
            python_operators = {
                "lt": lambda left, right: left < right,
                "le": lambda left, right: left <= right,
                "gt": lambda left, right: left > right,
                "ge": lambda left, right: left >= right,
            }
            operator = operators[kind]
            compare = python_operators[kind]
            expected = self.value
            return (
                lambda value, expected=expected, compare=compare: compare(value, expected),
                f"decide (x {operator} {literal})",
            )
        if kind == "starts_with":
            needle = str(self.value)
            return (
                lambda value, needle=needle: isinstance(value, str) and value.startswith(needle),
                f"strStartsWith x {json.dumps(needle, ensure_ascii=False)}",
            )
        if kind == "ends_with":
            needle = str(self.value)
            return (
                lambda value, needle=needle: isinstance(value, str) and value.endswith(needle),
                f"strEndsWith x {json.dumps(needle, ensure_ascii=False)}",
            )
        if kind == "contains":
            needle = str(self.value)
            return (
                lambda value, needle=needle: isinstance(value, str) and needle in value,
                f"strContains x {json.dumps(needle, ensure_ascii=False)}",
            )
        if kind == "length_eq":
            length = int(self.value)
            return (
                lambda value, length=length: isinstance(value, str) and len(value) == length,
                f"x.toList.length == {length}",
            )
        if kind in {"and", "or"}:
            compiled = [child._compile_body() for child in self.children]
            if kind == "and":
                return (
                    lambda value, compiled=compiled: all(python(value) for python, _body in compiled),
                    "(" + " && ".join(body for _python, body in compiled) + ")",
                )
            return (
                lambda value, compiled=compiled: any(python(value) for python, _body in compiled),
                "(" + " || ".join(body for _python, body in compiled) + ")",
            )
        if kind == "not":
            python_child, body_child = self.children[0]._compile_body()
            return (lambda value, python_child=python_child: not python_child(value), f"!({body_child})")
        raise ValueError(f"Unsupported predicate kind: {kind}")

    def to_condition(self) -> PartitionCondition:
        predicate, lean_body = self._compile_body()
        return PartitionCondition(
            name=self.name,
            predicate=predicate,
            expression=self.describe(),
            lean_expression=f"fun (x : {self.lean_type}) => {lean_body}",
            lean_type=self.lean_type,
            predicate_id=self.fingerprint(),
            origin="predicate_spec",
        )


PredicateSpec.model_rebuild()


ConditionLike = PartitionCondition | PredicateSpec | Callable[[Any], bool] | dict[str, Any]


def coerce_condition(condition: ConditionLike) -> PartitionCondition:
    if isinstance(condition, PartitionCondition):
        return condition
    if isinstance(condition, PredicateSpec):
        return condition.to_condition()
    if isinstance(condition, dict):
        return PredicateSpec.model_validate(condition).to_condition()
    if callable(condition):
        name = getattr(condition, "__name__", "custom_condition")
        return PartitionCondition(
            name=name,
            predicate=condition,
            expression=getattr(condition, "__qualname__", repr(condition)),
            decidable=False,
            decidability_reason="A raw Python callable has no serializable decidable Lean expression.",
            origin="callable",
        )
    raise TypeError(f"Unsupported condition type: {type(condition).__name__}")


class PartitionOutcome(BaseModel):
    input_count: int
    samples: list[SampleRecord]
    left: ChannelResult
    right: ChannelResult
    failures: list[ItemFailure]
    invariant_complete: bool


def _make_channel(
    channel: Literal["left", "right"],
    side: Literal["true", "false"],
    samples: list[SampleRecord],
) -> ChannelResult:
    return ChannelResult(
        channel=channel,
        predicate_side=side,
        label="predicate accepted" if side == "true" else "predicate rejected",
        samples=samples,
        values=[sample.value for sample in samples],
        positions=[sample.position for sample in samples],
        count=len(samples),
    )


def partition_samples(inputs: Iterable[Any], condition: PartitionCondition) -> PartitionOutcome:
    samples: list[SampleRecord] = []
    occurrence_counts: dict[str, int] = {}
    left_samples: list[SampleRecord] = []
    right_samples: list[SampleRecord] = []
    failures: list[ItemFailure] = []
    input_count = 0

    for position, value in enumerate(inputs):
        input_count += 1
        value_digest = digest_text(canonical_json(value))
        occurrence = occurrence_counts.get(value_digest, 0)
        occurrence_counts[value_digest] = occurrence + 1
        sample = SampleRecord(
            position=position,
            value=value,
            occurrence=occurrence,
            value_digest=value_digest,
        )
        samples.append(sample)
        try:
            accepted = condition.evaluate(value)
        except Exception as exc:  # keep the other channel readings alive
            failures.append(
                ItemFailure(
                    position=position,
                    value=value,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            continue
        if accepted:
            left_samples.append(sample)
        else:
            right_samples.append(sample)

    left = _make_channel("left", "true", left_samples)
    right = _make_channel("right", "false", right_samples)
    invariant_complete = not failures and left.count + right.count == input_count
    return PartitionOutcome(
        input_count=input_count,
        samples=samples,
        left=left,
        right=right,
        failures=failures,
        invariant_complete=invariant_complete,
    )


class ProofCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class ProofRecord(BaseModel):
    backend: str
    source: str
    verified_at: str = Field(default_factory=now_iso)
    lean_version: str | None = None
    namespace: str | None = None
    env_id: int | None = None
    declaration_names: list[str] = Field(default_factory=list)
    checks: list[ProofCheck] = Field(default_factory=list)
    messages: list[dict[str, Any]] = Field(default_factory=list)
    duration_seconds: float = 0.0
    response_bytes: int = 0
    kernel_clean: bool = False
    error: str | None = None


class ProofVerifier(Protocol):
    def verify_source(
        self,
        source: str,
        *,
        expected_names: Sequence[str] = (),
        expected_counts: tuple[int, int, int] | None = None,
        timeout: float | None = None,
    ) -> ProofRecord: ...

    def close(self) -> None: ...


class RecordingProofVerifier:
    """Deterministic verifier used by unit tests and offline ledger checks."""

    def __init__(self, *, clean: bool = True, backend: str = "recording-stub") -> None:
        self.clean = clean
        self.backend = backend
        self.sources: list[str] = []
        self.calls = 0

    def verify_source(
        self,
        source: str,
        *,
        expected_names: Sequence[str] = (),
        expected_counts: tuple[int, int, int] | None = None,
        timeout: float | None = None,
    ) -> ProofRecord:
        self.calls += 1
        self.sources.append(source)
        checks = [
            ProofCheck(
                name="stub_kernel_check",
                passed=self.clean,
                detail="Recording verifier did not spawn Lean.",
            )
        ]
        if expected_counts is not None:
            checks.append(ProofCheck(name="stub_counts", passed=self.clean, detail=str(expected_counts)))
        return ProofRecord(
            backend=self.backend,
            source=source,
            declaration_names=list(expected_names),
            checks=checks,
            duration_seconds=0.001,
            response_bytes=len(source.encode("utf-8")),
            kernel_clean=self.clean,
        )

    def close(self) -> None:
        return None


_COMPLEMENT_LENGTH_LEMMA = """
theorem complement_length_sum {α : Type} (xs : List α) (p : α → Bool) :
    (xs.filter p).length + (xs.filter (fun x => !p x)).length = xs.length := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    cases hp : p x with
    | true => simp [hp, ih] <;> omega
    | false => simp [hp, ih] <;> omega
""".strip()

_STRING_PRELUDE = """
def listContains {α : Type} [DecidableEq α] : List α → List α → Bool
  | _, [] => true
  | [], _ :: _ => false
  | x :: xs, needle@(_ :: _) =>
      if (x :: xs).take needle.length == needle then true else listContains xs needle

def strStartsWith (s needle : String) : Bool :=
  s.toList.take needle.toList.length == needle.toList

def strEndsWith (s needle : String) : Bool :=
  s.toList.drop (s.toList.length - needle.toList.length) == needle.toList

def strContains (s needle : String) : Bool :=
  listContains s.toList needle.toList
""".strip()


def expected_declaration_names(namespace: str) -> list[str]:
    return [
        f"{namespace}.inputItems",
        f"{namespace}.conditionPredicate",
        f"{namespace}.leftChannel",
        f"{namespace}.rightChannel",
        f"{namespace}.expectedLeft",
        f"{namespace}.expectedRight",
        f"{namespace}.left_sequence",
        f"{namespace}.right_sequence",
        f"{namespace}.total_length",
        f"{namespace}.left_membership",
        f"{namespace}.right_membership",
    ]


def build_partition_source(
    *,
    namespace: str,
    condition: PartitionCondition,
    samples: Sequence[SampleRecord],
    left: ChannelResult,
    right: ChannelResult,
    input_count: int,
) -> str:
    all_values = [sample.value for sample in samples]
    lines = [
        "set_option maxRecDepth 100000",
        f"namespace {namespace}",
        "",
        _COMPLEMENT_LENGTH_LEMMA,
    ]
    if condition.lean_type == "String":
        lines.extend(["", _STRING_PRELUDE])
    lines.extend(
        [
            "",
            f"def inputItems : List {condition.lean_type} := "
            + lean_list_literal(all_values, condition.lean_type),
            f"def conditionPredicate : {condition.lean_type} → Bool := {condition.lean_expression}",
            "def leftChannel : List "
            + condition.lean_type
            + " := inputItems.filter conditionPredicate",
            "def rightChannel : List "
            + condition.lean_type
            + " := inputItems.filter (fun x => !conditionPredicate x)",
            "def expectedLeft : List "
            + condition.lean_type
            + " := "
            + lean_list_literal(left.values, condition.lean_type),
            "def expectedRight : List "
            + condition.lean_type
            + " := "
            + lean_list_literal(right.values, condition.lean_type),
            "",
            "theorem left_sequence : leftChannel = expectedLeft := by decide",
            "theorem right_sequence : rightChannel = expectedRight := by decide",
            "",
            "theorem total_length : "
            "leftChannel.length + rightChannel.length = inputItems.length := "
            "complement_length_sum inputItems conditionPredicate",
            "",
            "theorem left_membership : ∀ x ∈ leftChannel, conditionPredicate x = true := by",
            "  intro x hx",
            "  exact (List.mem_filter.mp hx).2",
            "",
            "theorem right_membership : ∀ x ∈ rightChannel, conditionPredicate x = false := by",
            "  intro x hx",
            "  have h := (List.mem_filter.mp hx).2",
            "  cases hb : conditionPredicate x <;> simp [hb] at h ⊢",
            "",
            f"#eval (leftChannel.length, rightChannel.length, inputItems.length)",
            f"end {namespace}",
        ]
    )
    return "\n".join(lines) + "\n"


def create_default_lean_config() -> Any:
    """Locate the prebuilt REPL advertised by the assigned checkout/environment."""
    repl_path = os.environ.get("LEAN_INTERACT_REPL_PATH")
    lake_path = os.environ.get("LEAN_INTERACT_LAKE_PATH")
    environment_file: Path | None = None
    for base in (Path.cwd(), Path(__file__).resolve().parents[2]):
        candidate = base / ".gsb-environment.json"
        if candidate.is_file():
            environment_file = candidate
            break

    gsb_data: dict[str, Any] = {}
    if environment_file is not None:
        try:
            gsb_data = json.loads(environment_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            gsb_data = {}

    repl_candidates = [
        repl_path,
        gsb_data.get("compiled_lean_interact_repl"),
        r"E:\GSB\lowlevel-formal-20261209\tools\lean-interact-repl",
        r"F:\GSB\batches\lowlevel-formal-20261209\tools\lean-interact-repl",
    ]
    lake_candidates = [
        lake_path,
        gsb_data.get("lake_executable"),
        r"E:\GSB\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lake.exe",
        r"F:\GSB\batches\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lake.exe",
        "lake",
    ]

    selected_repl: Path | None = None
    for candidate in repl_candidates:
        if not candidate:
            continue
        path = Path(candidate)
        bin_dir = path / ".lake" / "build" / "bin"
        if path.is_dir() and bin_dir.is_dir() and any(bin_dir.glob("repl*")):
            selected_repl = path
            break

    selected_lake = "lake"
    for candidate in lake_candidates:
        if not candidate:
            continue
        if candidate == "lake":
            selected_lake = "lake"
            break
        path = Path(candidate)
        if path.is_file():
            selected_lake = str(path)
            break

    from lean_interact.config import LeanREPLConfig

    if selected_repl is None:
        return LeanREPLConfig(lake_path=selected_lake)
    return LeanREPLConfig(
        local_repl_path=selected_repl,
        build_repl=False,
        lake_path=selected_lake,
        verbose=False,
    )


class LeanProofVerifier:
    """Run generated Lean source through the local LeanInteract REPL."""

    def __init__(
        self,
        server: Any | None = None,
        config: Any | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._server = server
        self._config = config
        self.timeout = timeout
        self._owns_server = server is None

    def _get_server(self) -> Any:
        if self._server is None:
            from lean_interact.server import LeanServer

            config = self._config or create_default_lean_config()
            self._server = LeanServer(config)
        return self._server

    def verify_source(
        self,
        source: str,
        *,
        expected_names: Sequence[str] = (),
        expected_counts: tuple[int, int, int] | None = None,
        timeout: float | None = None,
    ) -> ProofRecord:
        started = time.perf_counter()
        try:
            server = self._get_server()
            result = server.run(
                Command(cmd=source, declarations=True),
                timeout=timeout if timeout is not None else self.timeout,
            )
        except Exception as exc:  # A failed query must not erase ledger data.
            duration = time.perf_counter() - started
            if self._owns_server and self._server is not None:
                try:
                    self._server.kill()
                except Exception:
                    pass
                self._server = None
            return ProofRecord(
                backend="lean-interact",
                source=source,
                duration_seconds=duration,
                kernel_clean=False,
                error=f"{type(exc).__name__}: {exc}",
                checks=[ProofCheck(name="lean_query", passed=False, detail=str(exc)[:1000])],
            )

        duration = time.perf_counter() - started
        response_bytes = len(result.model_dump_json().encode("utf-8"))
        if isinstance(result, LeanError):
            return ProofRecord(
                backend="lean-interact",
                source=source,
                duration_seconds=duration,
                response_bytes=response_bytes,
                kernel_clean=False,
                error=result.message,
                checks=[ProofCheck(name="lean_protocol", passed=False, detail=result.message[:1000])],
            )

        errors = result.get_errors()
        has_sorry = bool(result.sorries) or any(
            "sorry" in message.data.lower() for message in result.messages
        )
        declaration_names = [declaration.full_name for declaration in result.declarations]
        missing_names = [name for name in expected_names if name not in declaration_names]
        eval_counts: tuple[int, int, int] | None = None
        for message in result.messages:
            if message.severity != "info":
                continue
            matches = re.findall(r"\((\d+),\s*(\d+),\s*(\d+)\)", message.data)
            if matches:
                eval_counts = tuple(int(value) for value in matches[-1])  # type: ignore[assignment]

        checks = [
            ProofCheck(
                name="lean_elaboration_clean",
                passed=not errors,
                detail="; ".join(error.data[:300] for error in errors),
            ),
            ProofCheck(name="no_sorry", passed=not has_sorry, detail="No sorry or admitted proof."),
            ProofCheck(
                name="expected_declarations",
                passed=not missing_names,
                detail=f"declarations={len(declaration_names)}; missing={missing_names}",
            ),
        ]
        if expected_counts is not None:
            checks.append(
                ProofCheck(
                    name="kernel_eval_counts",
                    passed=eval_counts == expected_counts,
                    detail=f"lean_eval={eval_counts}; python_partition={expected_counts}",
                )
            )

        return ProofRecord(
            backend="lean-interact",
            source=source,
            lean_version=getattr(server, "lean_version", None),
            env_id=result.env,
            declaration_names=declaration_names,
            checks=checks,
            messages=[
                {
                    "severity": message.severity,
                    "data": message.data[:2000],
                    "line": message.start_pos.line,
                    "column": message.start_pos.column,
                }
                for message in result.messages
            ],
            duration_seconds=duration,
            response_bytes=response_bytes,
            kernel_clean=all(check.passed for check in checks),
            error=None if not errors else "; ".join(error.data[:500] for error in errors),
        )

    def close(self) -> None:
        if self._owns_server and self._server is not None:
            try:
                self._server.kill()
            finally:
                self._server = None

    def __enter__(self) -> "LeanProofVerifier":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


class FollowupDeclaration(BaseModel):
    declaration_id: str
    context_id: str
    name: str
    code: str
    references: list[str] = Field(default_factory=list)
    status: Literal["pending", "accepted", "rejected"] = "pending"
    proof: ProofRecord | None = None
    created_at: str = Field(default_factory=now_iso)


class PartitionContext(BaseModel):
    context_id: str
    sequence: int
    session_id: str
    created_at: str
    label: str | None = None
    namespace: str
    condition: ConditionRecord
    input_digest: str
    input_count: int
    samples: list[SampleRecord]
    left: ChannelResult
    right: ChannelResult
    failures: list[ItemFailure]
    invariant_complete: bool
    claim_status: Literal["accepted", "not_formable", "unverified", "failed"]
    status: Literal[
        "verified",
        "partitioned",
        "undecidable",
        "verification_failed",
        "partial_failure",
    ]
    lean_source: str
    duration_seconds: float = 0.0
    proof: ProofRecord | None = None
    followups: list[FollowupDeclaration] = Field(default_factory=list)

    @property
    def accepted_declaration_names(self) -> list[str]:
        if self.proof is None or not self.proof.kernel_clean:
            return []
        return [name for name in self.proof.declaration_names if name.startswith(self.namespace + ".")]

    @property
    def predicate_id(self) -> str:
        return self.condition.predicate_id

    @property
    def condition_name(self) -> str:
        return self.condition.name


class DualChannelSession(BaseModel):
    model_config = ConfigDict(extra="allow")

    session_id: str = Field(default_factory=lambda: new_id("ses"))
    schema_version: int = SCHEMA_VERSION
    name: str | None = None
    created_at: str = Field(default_factory=now_iso)
    contexts: list[PartitionContext] = Field(default_factory=list)
    current_context_id: str | None = None
    storage_path: str | None = Field(default=None, exclude=True)

    def get_context(self, context_id: str | None = None) -> PartitionContext:
        wanted = context_id or self.current_context_id
        if wanted is None and self.contexts:
            return self.contexts[-1]
        for context in self.contexts:
            if context.context_id == wanted:
                return context
        raise KeyError(f"Unknown dual-channel context: {wanted!r}")

    @property
    def current(self) -> PartitionContext:
        return self.get_context()

    def switch_context(self, context_id: str) -> PartitionContext:
        context = self.get_context(context_id)
        self.current_context_id = context.context_id
        return context

    def contexts_for_condition_name(self, name: str) -> list[PartitionContext]:
        return [context for context in self.contexts if context.condition.name == name]

    def evaluate(
        self,
        inputs: Iterable[Any],
        condition: ConditionLike,
        *,
        label: str | None = None,
        verifier: ProofVerifier | None = None,
        timeout: float | None = None,
        persist_path: str | Path | None = None,
    ) -> PartitionContext:
        resolved = coerce_condition(condition)
        input_values = list(inputs)
        outcome = partition_samples(input_values, resolved)
        context_id = new_id("ctx")
        sequence = len(self.contexts) + 1
        namespace = namespace_for(self.session_id, context_id)
        source = build_partition_source(
            namespace=namespace,
            condition=resolved,
            samples=outcome.samples,
            left=outcome.left,
            right=outcome.right,
            input_count=outcome.input_count,
        )
        expected_names = expected_declaration_names(namespace)
        proof: ProofRecord | None = None
        if resolved.decidable and verifier is not None:
            proof = verifier.verify_source(
                source,
                expected_names=expected_names,
                expected_counts=(outcome.left.count, outcome.right.count, outcome.input_count),
                timeout=timeout,
            )

        if proof is not None and not proof.kernel_clean:
            claim_status: Literal["accepted", "not_formable", "unverified", "failed"] = "failed"
            status: Literal[
                "verified",
                "partitioned",
                "undecidable",
                "verification_failed",
                "partial_failure",
            ] = "verification_failed"
        elif not resolved.decidable or resolved.lean_expression is None:
            claim_status = "not_formable"
            status = "undecidable"
        elif proof is None:
            claim_status = "unverified"
            status = "partitioned"
        else:
            claim_status = "accepted"
            status = "verified"

        if outcome.failures and status != "verification_failed":
            status = "partial_failure"

        context = PartitionContext(
            context_id=context_id,
            sequence=sequence,
            session_id=self.session_id,
            created_at=now_iso(),
            label=label,
            namespace=namespace,
            condition=resolved.record(),
            input_digest=digest_text(canonical_json(input_values)),
            input_count=outcome.input_count,
            samples=outcome.samples,
            left=outcome.left,
            right=outcome.right,
            failures=outcome.failures,
            invariant_complete=outcome.invariant_complete,
            claim_status=claim_status,
            status=status,
            lean_source=source,
            duration_seconds=proof.duration_seconds if proof is not None else 0.0,
            proof=proof,
        )
        self.contexts.append(context)
        self.current_context_id = context.context_id
        if persist_path is not None:
            self.save(persist_path)
        return context

    def add_followup(
        self,
        context_id: str,
        code: str,
        *,
        name: str | None = None,
        references: Sequence[str] = (),
        verifier: ProofVerifier | None = None,
        timeout: float | None = None,
        persist_path: str | Path | None = None,
    ) -> FollowupDeclaration:
        context = self.get_context(context_id)
        followup = FollowupDeclaration(
            declaration_id=new_id("follow"),
            context_id=context.context_id,
            name=name or f"followup_{len(context.followups) + 1}",
            code=code,
            references=list(references),
        )
        context.followups.append(followup)
        if verifier is not None:
            replay_source = context.lean_source + "\n\n" + code
            proof = verifier.verify_source(
                replay_source,
                expected_names=context.proof.declaration_names if context.proof else expected_declaration_names(context.namespace),
                timeout=timeout,
            )
            followup.proof = proof
            followup.status = "accepted" if proof.kernel_clean else "rejected"
        if persist_path is not None:
            self.save(persist_path)
        return followup

    def add_accepted_reference(
        self,
        context_id: str,
        *,
        declaration_name: str = "same_named_condition_claim",
        target: str = "total_length",
        verifier: ProofVerifier | None = None,
        timeout: float | None = None,
        persist_path: str | Path | None = None,
    ) -> FollowupDeclaration:
        context = self.get_context(context_id)
        target_full_name = f"{context.namespace}.{target}"
        full_declaration_name = f"{context.namespace}.{declaration_name}_{len(context.followups) + 1}"
        code = (
            f"theorem {full_declaration_name} :\n"
            f"  {context.namespace}.leftChannel.length + {context.namespace}.rightChannel.length = "
            f"{context.namespace}.inputItems.length :=\n"
            f"  {target_full_name}\n"
        )
        return self.add_followup(
            context.context_id,
            code,
            name=declaration_name,
            references=[target_full_name],
            verifier=verifier,
            timeout=timeout,
            persist_path=persist_path,
        )

    def save(self, path: str | Path | None = None) -> "EvidenceBundle":
        target = Path(path or self.storage_path or "dual-channel-evidence")
        return save_evidence(self, target)

    @classmethod
    def load(cls, path: str | Path) -> "DualChannelSession":
        return load_evidence(path)


class EvidenceBundle(BaseModel):
    path: str
    session_file: str
    lean_directory: str | None = None
    total_bytes: int
    file_count: int
    limit_bytes: int = EVIDENCE_LIMIT_BYTES


class EvidenceTooLarge(RuntimeError):
    pass


def directory_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _atomic_write_json(path: Path, payload: BaseModel | dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def save_evidence(session: DualChannelSession, output: str | Path) -> EvidenceBundle:
    output_path = Path(output)
    if output_path.suffix.lower() == ".json":
        _atomic_write_json(output_path, session)
        session.storage_path = str(output_path)
        total_bytes = output_path.stat().st_size
        if total_bytes > EVIDENCE_LIMIT_BYTES:
            raise EvidenceTooLarge(f"Evidence is {total_bytes} bytes; limit is {EVIDENCE_LIMIT_BYTES}.")
        return EvidenceBundle(
            path=str(output_path),
            session_file=str(output_path),
            total_bytes=total_bytes,
            file_count=1,
        )

    output_path.mkdir(parents=True, exist_ok=True)
    session_file = output_path / "session.json"
    lean_directory = output_path / "lean"
    lean_directory.mkdir(exist_ok=True)
    _atomic_write_json(session_file, session)

    manifest_files: list[dict[str, Any]] = []
    for context in session.contexts:
        lean_file = lean_directory / f"{context.sequence:03d}-{context.context_id}.lean"
        lean_file.write_text(context.lean_source, encoding="utf-8")
        manifest_files.append(
            {
                "path": str(lean_file.relative_to(output_path)),
                "bytes": lean_file.stat().st_size,
                    "sha256": digest_text(lean_file.read_text(encoding="utf-8")),
            }
        )
        if context.followups:
            followup_file = lean_directory / f"{context.sequence:03d}-{context.context_id}.followups.lean"
            followup_file.write_text("\n\n".join(followup.code for followup in context.followups), encoding="utf-8")
            manifest_files.append(
                {
                    "path": str(followup_file.relative_to(output_path)),
                    "bytes": followup_file.stat().st_size,
                    "sha256": digest_text(followup_file.read_text(encoding="utf-8")),
                }
            )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "session_id": session.session_id,
        "created_at": now_iso(),
        "session_file": "session.json",
        "files": manifest_files,
    }
    _atomic_write_json(output_path / "manifest.json", manifest)
    session.storage_path = str(session_file)
    total_bytes = directory_size(output_path)
    file_count = sum(1 for item in output_path.rglob("*") if item.is_file())
    if total_bytes > EVIDENCE_LIMIT_BYTES:
        raise EvidenceTooLarge(f"Evidence directory is {total_bytes} bytes; limit is {EVIDENCE_LIMIT_BYTES}.")
    return EvidenceBundle(
        path=str(output_path),
        session_file=str(session_file),
        lean_directory=str(lean_directory),
        total_bytes=total_bytes,
        file_count=file_count,
    )


def load_evidence(path: str | Path) -> DualChannelSession:
    evidence_path = Path(path)
    session_file = evidence_path if evidence_path.is_file() else evidence_path / "session.json"
    if not session_file.is_file():
        raise FileNotFoundError(f"Could not find session evidence at {session_file}")
    session = DualChannelSession.model_validate_json(session_file.read_text(encoding="utf-8"))
    session.storage_path = str(session_file)
    return session


class PanelView(BaseModel):
    context_id: str
    sequence: int
    condition_name: str
    predicate_id: str
    expression: str
    namespace: str
    status: str
    claim_status: str
    input_count: int
    left_count: int
    right_count: int
    left_empty: bool
    right_empty: bool
    accepted_declarations: list[str]
    notes: list[str] = Field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"[DualChannel panel] context #{self.sequence} {self.context_id}",
            f"condition name : {self.condition_name}",
            f"predicate id   : {self.predicate_id}",
            f"expression     : {self.expression}",
            f"Lean namespace : {self.namespace}",
            f"status         : {self.status} / claim={self.claim_status}",
            f"left  (true)   : {self.left_count}  empty={self.left_empty}",
            f"right (false)  : {self.right_count}  empty={self.right_empty}",
            f"input total    : {self.input_count}  sum={self.left_count + self.right_count}",
            "accepted claims:",
        ]
        if self.accepted_declarations:
            lines.extend(f"  - {name}" for name in self.accepted_declarations)
        else:
            lines.append("  - none")
        if self.notes:
            lines.append("notes:")
            lines.extend(f"  - {note}" for note in self.notes)
        return "\n".join(lines)


def context_panel(context: PartitionContext) -> PanelView:
    notes: list[str] = []
    if context.claim_status == "not_formable":
        notes.append(
            "无法形成通用声明: condition lacks a decidable Lean premise; "
            "this is not the same as an empty channel."
        )
    if context.left.is_empty:
        notes.append("Left channel is empty by current condition; this is verified data emptiness.")
    if context.right.is_empty:
        notes.append("Right channel is empty by current condition; this is verified data emptiness.")
    if context.claim_status == "failed":
        notes.append("Lean verification failed; channel readings and earlier accepted proofs are retained.")
    if context.failures:
        notes.append(f"{len(context.failures)} sample query failures were isolated; other readings remain available.")
    if not context.invariant_complete:
        notes.append("The complete length invariant is not satisfied because some sample queries failed.")
    return PanelView(
        context_id=context.context_id,
        sequence=context.sequence,
        condition_name=context.condition.name,
        predicate_id=context.condition.predicate_id,
        expression=context.condition.expression,
        namespace=context.namespace,
        status=context.status,
        claim_status=context.claim_status,
        input_count=context.input_count,
        left_count=context.left.count,
        right_count=context.right.count,
        left_empty=context.left.is_empty,
        right_empty=context.right.is_empty,
        accepted_declarations=context.accepted_declaration_names,
        notes=notes,
    )


def render_panel(session: DualChannelSession, context_id: str | None = None) -> str:
    context = session.get_context(context_id)
    current = context_panel(context).render()
    index_lines = ["", "All contexts in this session:"]
    for item in session.contexts:
        marker = "*" if item.context_id == context.context_id else " "
        index_lines.append(
            f" {marker} #{item.sequence} {item.context_id} "
            f"name={item.condition.name!r} predicate={item.condition.predicate_id} "
            f"left={item.left.count} right={item.right.count} status={item.status}"
        )
    return current + "\n" + "\n".join(index_lines)


class ContextVerification(BaseModel):
    context_id: str
    sequence: int
    condition_name: str
    predicate_id: str
    verification_status: Literal["verified", "failed", "skipped"]
    passed: bool
    duration_seconds: float
    declaration_names: list[str] = Field(default_factory=list)
    checks: list[ProofCheck] = Field(default_factory=list)
    error: str | None = None


class EvidenceVerificationReport(BaseModel):
    evidence_path: str
    verified_at: str = Field(default_factory=now_iso)
    passed: bool
    context_count: int
    verified_count: int
    failed_count: int
    skipped_count: int
    duration_seconds: float
    evidence_bytes: int
    contexts: list[ContextVerification]


def verify_evidence(
    path: str | Path,
    verifier: ProofVerifier | None = None,
    *,
    timeout: float = 60.0,
    write_report: bool = True,
) -> EvidenceVerificationReport:
    evidence_path = Path(path)
    session = load_evidence(evidence_path)
    owns_verifier = verifier is None
    active_verifier: ProofVerifier = verifier or LeanProofVerifier(timeout=timeout)
    started = time.perf_counter()
    verifications: list[ContextVerification] = []

    try:
        for context in session.contexts:
            context_started = time.perf_counter()
            if context.claim_status == "not_formable" and context.proof is None:
                verifications.append(
                    ContextVerification(
                        context_id=context.context_id,
                        sequence=context.sequence,
                        condition_name=context.condition.name,
                        predicate_id=context.condition.predicate_id,
                        verification_status="skipped",
                        passed=True,
                        duration_seconds=0.0,
                        checks=[ProofCheck(name="decidable_premise", passed=True, detail="No universal Lean claim was stored.")],
                    )
                )
                continue

            source = context.lean_source
            if context.followups:
                source += "\n\n" + "\n\n".join(followup.code for followup in context.followups)
            expected_names = (
                context.proof.declaration_names
                if context.proof is not None and context.proof.declaration_names
                else expected_declaration_names(context.namespace)
            )
            proof = active_verifier.verify_source(
                source,
                expected_names=expected_names,
                expected_counts=(context.left.count, context.right.count, context.input_count),
                timeout=timeout,
            )
            verifications.append(
                ContextVerification(
                    context_id=context.context_id,
                    sequence=context.sequence,
                    condition_name=context.condition.name,
                    predicate_id=context.condition.predicate_id,
                    verification_status="verified" if proof.kernel_clean else "failed",
                    passed=proof.kernel_clean,
                    duration_seconds=time.perf_counter() - context_started,
                    declaration_names=proof.declaration_names,
                    checks=proof.checks,
                    error=proof.error,
                )
            )
    finally:
        if owns_verifier:
            active_verifier.close()

    verified_count = sum(item.verification_status == "verified" for item in verifications)
    failed_count = sum(item.verification_status == "failed" for item in verifications)
    skipped_count = sum(item.verification_status == "skipped" for item in verifications)
    report = EvidenceVerificationReport(
        evidence_path=str(evidence_path),
        passed=failed_count == 0,
        context_count=len(session.contexts),
        verified_count=verified_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        duration_seconds=time.perf_counter() - started,
        evidence_bytes=directory_size(evidence_path if evidence_path.is_dir() else evidence_path),
        contexts=verifications,
    )
    if write_report:
        session_file = Path(session.storage_path or evidence_path)
        report_path = session_file.parent / "verification-report.json"
        _atomic_write_json(report_path, report)
    return report


def build_demo_inputs(count: int = 200) -> list[int]:
    return [position % 20 for position in range(count)]


def run_demo(
    output: str | Path = "dual-channel-evidence",
    *,
    count: int = 200,
    use_lean: bool = True,
    verifier: ProofVerifier | None = None,
) -> tuple[EvidenceBundle, DualChannelSession]:
    inputs = build_demo_inputs(count)
    session = DualChannelSession(name="Dual-channel complementary partition demo")
    active_verifier = verifier or (LeanProofVerifier() if use_lean else None)
    conditions = [
        PartitionCondition(
            name="matched_size",
            predicate=lambda value: value < 10,
            expression="position value modulo 20 is less than 10",
            lean_expression="fun (x : Nat) => decide (x < 10)",
            lean_type="Nat",
        ),
        PartitionCondition(
            name="matched_size",
            predicate=lambda value: value >= 10,
            expression="position value modulo 20 is at least 10",
            lean_expression="fun (x : Nat) => decide (x >= 10)",
            lean_type="Nat",
        ),
    ]
    try:
        for index, condition in enumerate(conditions):
            session.evaluate(
                inputs,
                condition,
                label=f"same-size predicate {index + 1}",
                verifier=active_verifier,
            )
        if len(session.contexts) >= 2:
            session.add_accepted_reference(
                session.contexts[0].context_id,
                declaration_name="same_named_condition_claim",
                verifier=active_verifier,
            )
            session.add_accepted_reference(
                session.contexts[1].context_id,
                declaration_name="same_named_condition_claim",
                verifier=active_verifier,
            )
        bundle = save_evidence(session, output)
        return bundle, session
    finally:
        if verifier is None and active_verifier is not None and hasattr(active_verifier, "close"):
            active_verifier.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m lean_interact.dual_channel",
        description="Run and verify context-isolated dual-channel Lean partitions.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    demo = subparsers.add_parser("demo", help="Create a 200-sample two-context evidence session.")
    demo.add_argument("--output", default="dual-channel-evidence", help="Evidence directory or session JSON path.")
    demo.add_argument("--count", type=int, default=200, help="Number of short inputs.")
    demo.add_argument("--no-lean", action="store_true", help="Use the offline recording verifier.")

    verify = subparsers.add_parser("verify", help="Reload evidence in a fresh process/session and rerun Lean checks.")
    verify.add_argument("--evidence", required=True, help="Evidence directory or session.json path.")
    verify.add_argument("--timeout", type=float, default=60.0)

    panel = subparsers.add_parser("panel", help="Print the persisted panel for one context.")
    panel.add_argument("--evidence", required=True, help="Evidence directory or session.json path.")
    panel.add_argument("--context", default=None, help="Context id; defaults to the current context.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "demo":
        bundle, session = run_demo(args.output, count=args.count, use_lean=not args.no_lean)
        print(f"Wrote evidence: {bundle.path} ({bundle.total_bytes} bytes, {bundle.file_count} files)")
        for context in session.contexts:
            print(context_panel(context).render())
            print()
        print("Verify in an independent process with:")
        print(f"  python -m lean_interact.dual_channel verify --evidence {bundle.path}")
        return 0

    if args.command == "verify":
        report = verify_evidence(args.evidence, timeout=args.timeout)
        print(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2))
        return 0 if report.passed else 1

    if args.command == "panel":
        session = load_evidence(args.evidence)
        print(render_panel(session, args.context))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
