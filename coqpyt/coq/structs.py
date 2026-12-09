from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional, List, Tuple, Union, Callable

from coqpyt.lsp.structs import Diagnostic, Position
from coqpyt.coq.lsp.structs import RangedSpan, GoalAnswer


class SegmentType(Enum):
    MODULE = 1
    MODULE_TYPE = 2
    SECTION = 3


class TermType(Enum):
    THEOREM = 1
    LEMMA = 2
    DEFINITION = 3
    NOTATION = 4
    INDUCTIVE = 5
    COINDUCTIVE = 6
    RECORD = 7
    CLASS = 8
    INSTANCE = 9
    FIXPOINT = 10
    COFIXPOINT = 11
    SCHEME = 12
    VARIANT = 13
    FACT = 14
    REMARK = 15
    COROLLARY = 16
    PROPOSITION = 17
    PROPERTY = 18
    OBLIGATION = 19
    TACTIC = 20
    RELATION = 21
    SETOID = 22
    FUNCTION = 23
    DERIVE = 24
    EQUATION = 25
    OTHER = 100


class SegmentStack:
    def __init__(self):
        self.modules: List[str] = []
        self.module_types: List[str] = []
        self.sections: List[str] = []
        self.stack: List[SegmentType] = []
        self.__current = -1

    def __match_apply(self, type: SegmentType, operation: Callable, *args: Any):
        match type:
            case SegmentType.MODULE:
                operation(self.modules, *args)
            case SegmentType.MODULE_TYPE:
                operation(self.module_types, *args)
            case SegmentType.SECTION:
                operation(self.sections, *args)

    def push(self, name: str, type: SegmentType):
        self.__current += 1
        self.stack.insert(self.__current, type)
        self.__match_apply(type, list.append, name)

    def pop(self):
        self.__match_apply(self.stack.pop(self.__current), list.pop)
        self.__current -= 1

    @property
    def current_type(self) -> Optional[SegmentType]:
        if self.__current < 0:
            return None
        return self.stack[self.__current]

    @property
    def next_type(self) -> Optional[SegmentType]:
        if self.__current + 1 >= len(self.stack):
            return None
        return self.stack[self.__current + 1]

    def go_forward(self, name: str):
        self.__current += 1
        self.__match_apply(self.stack[self.__current], list.append, name)

    def go_back(self):
        self.__match_apply(self.stack[self.__current], list.pop)
        self.__current -= 1


class Step(object):
    def __init__(self, text: str, short_text: str, ast: RangedSpan):
        self.text = text
        self.short_text = short_text
        self.ast = ast
        self.diagnostics: List[Diagnostic] = []

    def __repr__(self) -> str:
        return self.text


class Term:
    def __init__(
        self,
        step: Step,
        type: TermType,
        file_path: str,
        module: List[str],
    ):
        """Term of a Coq file.

        Args:
            text (str): The textual representation of the term.
            ast (RangedSpan): The ast representation of the term.
            term_type (TermType): The type of the term.
            file_path (str): The file where the term is.
            module (str): The module where the term is.
        """
        self.step = step
        self.type = type
        self.file_path = file_path
        self.module = module

    def __eq__(self, __value: object) -> bool:
        if not isinstance(__value, Term):
            return False
        return __value.text == self.text

    def __hash__(self) -> int:
        return hash(self.text)

    def __repr__(self) -> str:
        return self.text

    @property
    def text(self) -> str:
        return self.step.short_text

    @property
    def ast(self) -> RangedSpan:
        return self.step.ast


@dataclass
class SectionDeclaration:
    """A section-local declaration together with its stable identity."""

    name: str
    kind: str
    type_text: str
    raw_text: str
    step: Step
    term: Term
    frame_id: int
    section_path: Tuple[str, ...]
    identity: str
    definition: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "type_text": self.type_text,
            "raw_text": self.raw_text,
            "frame_id": self.frame_id,
            "section_path": list(self.section_path),
            "identity": self.identity,
            "definition": self.definition,
        }


@dataclass
class SectionFrame:
    """A section opened in a file.

    Frames never store a copy of the surrounding environment. They only keep
    the declarations that belong to the section, which keeps section-aware
    bookkeeping proportional to the selected section rather than to the size
    of the whole file.
    """

    name: str
    path: Tuple[str, ...]
    module_path: Tuple[str, ...]
    frame_id: int
    begin_step: Step
    end_step: Optional[Step] = None
    declarations: List[SectionDeclaration] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "path": list(self.path),
            "module_path": list(self.module_path),
            "frame_id": self.frame_id,
            "declarations": [
                declaration.to_dict() for declaration in self.declarations
            ],
        }


class ProofStep:
    def __init__(
        self,
        step: Step,
        goals: Union[GoalAnswer, Callable[[Position], GoalAnswer]],
        context: List[Term],
    ):
        self.step = step
        self._goals = goals
        self.context = context

    def __repr__(self) -> str:
        return repr(self.step)

    @property
    def goals(self) -> GoalAnswer:
        if callable(self._goals):
            self._goals = self._goals(self.ast.range.start)
        return self._goals

    @goals.setter
    def goals(self, goals: Union[GoalAnswer, Callable[[Position], GoalAnswer]]):
        self._goals = goals

    @property
    def ast(self) -> RangedSpan:
        return self.step.ast

    @property
    def text(self) -> str:
        return self.step.text

    @property
    def diagnostics(self) -> List[Diagnostic]:
        return self.step.diagnostics


class ProofTerm(Term):
    def __init__(
        self,
        term: Term,
        context: List[Term],
        steps: List[ProofStep],
        program: Optional[Term] = None,
    ):
        super().__init__(term.step, term.type, term.file_path, term.module)
        self.steps = steps
        self.context = context
        self.program = program
