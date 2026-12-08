from typing import List, Optional, Sequence
from coqpyt.coq.structs import Diagnostic
from coqpyt.coq.changes import ChangeResult


class InvalidChangeException(Exception):
    def __init__(self, change_results: Optional[Sequence[ChangeResult]] = None):
        self.diagnostics: List[Diagnostic] = []
        self.change_results: List[ChangeResult] = list(change_results or [])

    @property
    def errors(self) -> List[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == 1]

    @property
    def results(self) -> List[ChangeResult]:
        return self.change_results

    @property
    def applied_changes(self) -> List:
        return [result.change for result in self.change_results if result.applied]

    @property
    def applied_change_indices(self) -> List[int]:
        return [result.index for result in self.change_results if result.applied]

    @property
    def effective_changes(self) -> List:
        return self.applied_changes

    @property
    def effective_change_indices(self) -> List[int]:
        return self.applied_change_indices

    @property
    def accepted_changes(self) -> List:
        return self.applied_changes

    @property
    def committed_changes(self) -> List:
        return [result.change for result in self.change_results if result.committed]

    @property
    def committed_change_indices(self) -> List[int]:
        return [result.index for result in self.change_results if result.committed]

    @property
    def failed_changes(self) -> List:
        return [result.change for result in self.change_results if result.failed]

    @property
    def failed_change_index(self) -> Optional[int]:
        for index, result in enumerate(self.change_results):
            if result.failed:
                return index
        return None

    @property
    def failed_index(self) -> Optional[int]:
        return self.failed_change_index

    @property
    def failed_change(self):
        index = self.failed_change_index
        return None if index is None else self.change_results[index].change


class InvalidAddException(InvalidChangeException):
    def __init__(self, step: str):
        super().__init__()
        self.step: str = step

    def __str__(self):
        return "Adding the step {} is not valid.".format(repr(self.step))


class InvalidDeleteException(InvalidChangeException):
    def __init__(self, step: str):
        super().__init__()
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
