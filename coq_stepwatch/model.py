from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class StepKind(str, Enum):
    """High-level role of a vernacular sentence."""

    REQUIRE = "require"
    DEFINITION = "definition"
    LEMMA = "lemma"
    PROOF = "proof"
    TACTIC = "tactic"
    QED = "qed"
    OTHER = "other"


class StepStatus(str, Enum):
    """Lifecycle state of a single measured step.

    WAITING: the step is next to execute and has no measurement yet.
    MEASURED: the command finished and a real timing was recorded.
    FAILED: the command itself raised a Coq error.
    MISSING: the file stopped before the step could run (e.g. an earlier
    error or an unclosed proof).
    """

    WAITING = "waiting"
    MEASURED = "measured"
    FAILED = "failed"
    MISSING = "missing"


@dataclass
class StepRecord:
    """One sentence of a ``.v`` file and everything we know about it.

    ``goal_snippet`` is always truncated to ``goal_limit`` characters so a
    report over selected steps never grows with the size of expanded goals.
    """

    index: int
    text: str
    kind: StepKind
    line: int
    char_start: int
    char_end: int
    status: StepStatus = StepStatus.WAITING
    wall_s: float | None = None
    user_s: float | None = None
    system_s: float | None = None
    peak_ws_mb: float | None = None
    goal_snippet: str | None = None
    message: str | None = None

    @property
    def declaration(self) -> str:
        """Stable identifier used to align before/after versions."""
        head = self.text.strip().split("\n", 1)[0].strip()
        return head[:72]

    def alignment_key(self, enclosing: str | None) -> str:
        """Key that locates a step inside its enclosing declaration.

        Bare tactics such as ``vm_compute.`` appear in many proofs, so the
        enclosing lemma name disambiguates them across versions.
        """

        if enclosing is None or self.kind is StepKind.LEMMA:
            return self.declaration
        return f"{enclosing} :: {self.declaration}"


@dataclass
class RunResult:
    """Outcome of one ``coqc`` invocation over a whole file."""

    source: str
    returncode: int
    closed: bool
    steps: list[StepRecord] = field(default_factory=list)
    stderr_tail: str = ""

    def by_declaration(self) -> dict[str, StepRecord]:
        return {step.declaration: step for step in self.steps}

    def measured_steps(self) -> list[StepRecord]:
        return [s for s in self.steps if s.status is StepStatus.MEASURED]
