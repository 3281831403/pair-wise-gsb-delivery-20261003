from dataclasses import dataclass, field
from typing import List, Optional

from coqpyt.lsp.structs import Diagnostic


class CoqChange:
    pass


@dataclass
class CoqAdd(CoqChange):
    step_text: str
    previous_step_index: int


@dataclass
class CoqDelete(CoqChange):
    step_index: int


class ProofChange:
    pass


@dataclass
class ProofAppend(ProofChange):
    step_text: str


@dataclass
class ProofPop(ProofChange):
    pass


@dataclass
class ChangeResult:
    """Outcome of one edit in a transactional batch.

    ``applied`` means the edit was accepted while the candidate file was being
    checked. ``committed`` is only true when the whole transaction succeeded.
    A failed transaction is rolled back, so an applied edit is not necessarily
    committed.
    """

    change: object
    index: int
    status: str
    diagnostics: List[Diagnostic] = field(default_factory=list)
    coq_change: Optional[CoqChange] = None

    @property
    def applied(self) -> bool:
        return self.status in ("applied", "rolled_back", "superseded")

    @property
    def accepted(self) -> bool:
        return self.applied

    @property
    def effective(self) -> bool:
        return self.applied

    @property
    def committed(self) -> bool:
        return self.status == "applied"

    @property
    def valid(self) -> bool:
        return self.status != "failed"

    @property
    def is_valid(self) -> bool:
        return self.valid

    @property
    def failed(self) -> bool:
        return self.status == "failed"

    @property
    def rolled_back(self) -> bool:
        return self.status == "rolled_back"
