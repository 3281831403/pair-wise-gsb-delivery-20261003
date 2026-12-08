from typing import List, Optional
from coqpyt.coq.structs import Diagnostic


class InvalidChangeException(Exception):
    def __init__(self):
        self.diagnostics: List[Diagnostic] = []

    @property
    def errors(self) -> List[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == 1]


class InvalidAddException(InvalidChangeException):
    def __init__(self, step: str):
        self.step: str = step

    def __str__(self):
        return "Adding the step {} is not valid.".format(repr(self.step))


class InvalidDeleteException(InvalidChangeException):
    def __init__(self, step: str):
        self.step: str = step

    def __str__(self):
        return "Deleting the step {} is not valid.".format(repr(self.step))


class InvalidFileException(Exception):
    def __init__(self, file: str):
        self.file: str = file

    def __str__(self):
        return "The file {} is not valid.".format(self.file)


class NotationNotFoundException(Exception):
    def __init__(self, notation: str):
        self.notation: str = notation

    def __str__(self):
        return 'Notation "{}" not found in context.'.format(self.notation)


class ProofClosureError(Exception):
    """Raised when a proof cannot be ended with the requested contract."""

    def __init__(self, message: str, name: Optional[str] = None):
        super().__init__(message)
        self.name = name


class ContractMismatchError(ProofClosureError):
    """A target declaration requires a closing contract that the producer
    proof did not provide (for example a reducible target fed a ``Qed``
    logical closure)."""

    def __init__(
        self,
        required: object,
        observed: object = None,
        name: Optional[str] = None,
        reason: Optional[str] = None,
    ):
        self.required = required
        self.observed = observed
        self.name = name
        detail = reason or (
            f"target {name!r} requires contract {getattr(required, 'value', required)!r} "
            f"but the producer ended with {getattr(observed, 'value', observed)!r}"
        )
        super().__init__(detail, name=name)


class ReductionBudgetExceeded(Exception):
    """Raised by callers that prefer exceptions over the explicit
    ``ReductionStatus.BUDGET_EXCEEDED`` result status."""

    def __init__(self, name: str, budget: Optional[float] = None):
        self.name = name
        self.budget = budget
        super().__init__(
            f"Reduction of {name!r} exceeded the Coq budget "
            f"({budget}s)" if budget is not None else
            f"Reduction of {name!r} exceeded the Coq budget"
        )
