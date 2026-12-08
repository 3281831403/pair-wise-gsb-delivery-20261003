from enum import Enum
from typing import Any, Dict, Optional, List, Union, Callable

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
        name: Optional[str] = None,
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
        self.name = name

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


class ProofStep:
    def __init__(
        self,
        step: Step,
        goals: Union[GoalAnswer, Callable[[Position], GoalAnswer]],
        context: List[Term],
        proof: Optional["ProofTerm"] = None,
        proof_stack: Optional[List["ProofTerm"]] = None,
    ):
        self.step = step
        self._goals = goals
        self.context = context
        self.proof = proof
        self.proof_stack = [] if proof_stack is None else list(proof_stack)

    def __repr__(self) -> str:
        return repr(self.step)

    @property
    def goals(self) -> GoalAnswer:
        if callable(self._goals):
            self._goals = self._goals(self.ast.range.start)
        if self.proof is not None and self._goals is not None:
            self._goals.proof = self.proof
            self._goals.proposition = self.proof.proposition
            self._goals.proof_stack = list(self.proof_stack)
            self._goals.depth = self.proof.depth
            if self._goals.goals is not None:
                self._goals.goals.proof = self.proof
                self._goals.goals.proposition = self.proof.proposition
                self._goals.goals.proof_stack = list(self.proof_stack)
                self._goals.goals.depth = self.proof.depth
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

    @property
    def proposition(self) -> Optional[str]:
        """The proposition of the proof that owns this step, if known."""
        return None if self.proof is None else self.proof.proposition

    @property
    def depth(self) -> Optional[int]:
        """Nesting depth of the proof that owns this step."""
        return None if self.proof is None else self.proof.depth


class ProofStatus(str, Enum):
    """Lifecycle state of a :class:`ProofTerm`.

    The values are strings both for backwards compatibility and for easy
    serialization in reports and learning records.
    """

    OPEN = "open"
    PROVED = "proved"
    ADMITTED = "admitted"
    ABORTED = "aborted"

    def __str__(self) -> str:
        return self.value


class ProofTerm(Term):
    def __init__(
        self,
        term: Term,
        context: List[Term],
        steps: List[ProofStep],
        program: Optional[Term] = None,
        parent: Optional["ProofTerm"] = None,
        proposition: Optional[str] = None,
        status: Union[ProofStatus, str] = ProofStatus.OPEN,
        children: Optional[List["ProofTerm"]] = None,
    ):
        super().__init__(
            term.step,
            term.type,
            term.file_path,
            term.module,
            name=getattr(term, "name", None),
        )
        self.steps = steps
        self.context = context
        self.program = program
        self.parent = parent
        self.children = [] if children is None else children
        self._proposition = proposition
        self.status = ProofStatus(status)
        # Kept separate from the proof stack so aborting a declaration does not
        # leave its terms visible in the enclosing proof.
        self.discarded_terms = None

    @property
    def depth(self) -> int:
        """Zero-based nesting depth of this proof term."""
        return 0 if self.parent is None else self.parent.depth + 1

    @property
    def proposition(self) -> str:
        """The proposition that this proof is actually proving.

        Coq-LSP only returns the goals of the innermost active proof, so each
        frame remembers its own declaration target.  This avoids attributing
        an inner goal to the outer proof (and vice versa) when both proofs use
        hypotheses with the same name.
        """
        if self._proposition is not None:
            return self._proposition
        return self.statement

    @property
    def target(self) -> str:
        return self.proposition

    @property
    def statement(self) -> str:
        return self.text

    @property
    def is_open(self) -> bool:
        return self.status == ProofStatus.OPEN

    @property
    def is_proved(self) -> bool:
        return self.status == ProofStatus.PROVED

    @property
    def is_admitted(self) -> bool:
        return self.status == ProofStatus.ADMITTED

    @property
    def is_aborted(self) -> bool:
        return self.status == ProofStatus.ABORTED


class ProofFrame:
    """A lightweight, stable view of one level of an active proof stack.

    Frames deliberately store only the declaration metadata.  They do not
    capture a complete goal tree, so saving a checkpoint for every nested
    proof entry does not multiply the memory used by Coq-LSP's goal state.
    """

    def __init__(
        self,
        name: Optional[str],
        proposition: str,
        depth: int,
        status: Union[ProofStatus, str] = ProofStatus.OPEN,
        proof: Optional[ProofTerm] = None,
    ):
        self.name = name
        self.proposition = proposition
        self.depth = depth
        self.status = ProofStatus(status)
        self.proof = proof

    @classmethod
    def from_proof(cls, proof: ProofTerm) -> "ProofFrame":
        return cls(
            proof.name,
            proof.proposition,
            proof.depth,
            proof.status,
            proof=proof,
        )

    @property
    def target(self) -> str:
        return self.proposition

    @property
    def text(self) -> str:
        return self.proposition if self.proof is None else self.proof.text

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "proposition": self.proposition,
            "depth": self.depth,
            "status": str(self.status),
        }

    as_dict = to_dict

    def __getitem__(self, key):
        return self.to_dict()[key]

    def keys(self):
        return self.to_dict().keys()

    def items(self):
        return self.to_dict().items()

    def __repr__(self) -> str:
        return (
            f"ProofFrame(depth={self.depth}, name={self.name!r}, "
            f"proposition={self.proposition!r}, status={str(self.status)!r})"
        )


ProofLevel = ProofFrame


class ProofCheckpoint:
    """A bounded, lightweight snapshot of a selected proof position.

    The checkpoint stores the step cursor and plain frame metadata.  Restoring
    it replays/rewinds through the existing CoqPyt steps, so no duplicate goal
    trees or live Coq-LSP states are retained.
    """

    def __init__(
        self,
        steps_taken: int,
        frames: List[ProofFrame],
        key: Any = None,
    ):
        self.key = steps_taken if key is None else key
        self.steps_taken = steps_taken
        self.frames = list(frames)

    @property
    def proof_stack(self) -> List[ProofFrame]:
        return list(self.frames)

    @property
    def depth(self) -> Optional[int]:
        return None if len(self.frames) == 0 else self.frames[-1].depth

    @property
    def current_proof(self) -> Optional[ProofFrame]:
        return None if len(self.frames) == 0 else self.frames[-1]

    @property
    def proposition(self) -> Optional[str]:
        current = self.current_proof
        return None if current is None else current.proposition

    @property
    def target(self) -> Optional[str]:
        return self.proposition

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "steps_taken": self.steps_taken,
            "proposition": self.proposition,
            "depth": self.depth,
            "frames": [frame.to_dict() for frame in self.frames],
        }

    as_dict = to_dict

    def __getitem__(self, key):
        return self.to_dict()[key]

    def keys(self):
        return self.to_dict().keys()

    def items(self):
        return self.to_dict().items()

    def __repr__(self) -> str:
        return (
            f"ProofCheckpoint(key={self.key!r}, steps_taken={self.steps_taken}, "
            f"proposition={self.proposition!r}, depth={self.depth})"
        )
