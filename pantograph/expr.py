"""
Data structuers for expressions and goals
"""
from pantograph.message import Message

import copy as _copy
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import Optional, TypeAlias, Union

from collections import OrderedDict

Expr: TypeAlias = str

def parse_expr(payload: dict) -> Expr:
    """
    :meta private:
    """
    return payload["pp"]

class TacticMode(Enum):
    """
    Current execution mode
    """
    TACTIC = 1
    CONV = 2
    CALC = 3

    def serial(self):
        match self:
            case TacticMode.TACTIC: return "tactic"
            case TacticMode.CONV: return "conv"
            case TacticMode.CALC: return "calc"

@dataclass(frozen=True)
class Variable:
    t: Expr
    v: Optional[Expr] = None
    name: Optional[str] = None

    @staticmethod
    def parse(payload: dict):
        name = payload.get("userName")
        t = parse_expr(payload["type"])
        v = payload.get("value")
        if v:
            v = parse_expr(v)
        return Variable(t, v, name)

    def __str__(self):
        """
        :meta public:
        """
        result = self.name if self.name else "_"
        result += f" : {self.t}"
        if self.v:
            result += f" := {self.v}"
        return result

@dataclass(frozen=True)
class Goal:
    id: str
    variables: list[Variable]
    target: Expr
    sibling_dep: Optional[set[int]] = field(default_factory=lambda: None)
    name: Optional[str] = None
    mode: TacticMode = TacticMode.TACTIC

    @staticmethod
    def sentence(id: str, target: Expr):
        """
        :meta public:
        """
        return Goal(id=id, variables=[], target=target)

    @staticmethod
    def parse(payload: dict, sibling_map: dict[str, int]):
        id = payload["name"]
        name = payload.get("userName")
        variables = [Variable.parse(v) for v in payload["vars"]]
        target = parse_expr(payload["target"])
        mode = TacticMode[payload["fragment"].upper()]

        sibling_dep = None
        for e in [payload["target"]] \
                + [v["type"] for v in payload["vars"]] \
                + [v["value"] for v in payload["vars"] if "value" in v]:
            dependents = e.get("dependentMVars")
            if dependents is None:
                continue
            deps = [sibling_map[d] for d in dependents if d in sibling_map]
            if sibling_dep:
                sibling_dep = {*sibling_dep, *deps}
            else:
                sibling_dep = {*deps}

        return Goal(id, variables, target, sibling_dep, name, mode)

    def __str__(self):
        head = f"case {self.name}\n" if self.name else ""
        front = "|" if self.mode == TacticMode.CONV else "⊢"
        return head +\
            "\n".join(str(v) for v in self.variables) +\
            f"\n{front} {self.target}"


class GoalStateStatus(StrEnum):
    """
    Lifecycle state of a goal state as seen by the Python client.

    ``LIVE`` means that at least one Python object still owns the state.
    ``RELEASED`` means that the last owner is gone and deletion is pending.
    ``DELETED`` means that the Lean server has confirmed deletion.
    ``STALE`` means that the record belongs to an earlier server incarnation.
    """
    LIVE = "live"
    RELEASED = "released"
    DELETED = "deleted"
    STALE = "stale"
    UNKNOWN = "unknown"


@dataclass
class _GoalStateLease:
    state_id: int
    generation: int
    objects: set[int] = field(default_factory=set)


class GoalStateManager(list[int]):
    """
    Tracks which Python objects still own a Lean goal state.

    The list part is kept for compatibility with older callers that used
    ``server.to_remove_goal_states`` as a plain queue of state ids.
    """

    def __init__(
            self,
            max_pending: int = 64,
            max_tombstones: int = 1024,
    ):
        super().__init__()
        if max_pending < 1:
            raise ValueError("max_pending must be at least 1")
        if max_tombstones < 1:
            raise ValueError("max_tombstones must be at least 1")
        self.max_pending = max_pending
        self.max_tombstones = max_tombstones
        self.generation = 0
        self._leases: dict[int, _GoalStateLease] = {}
        # (generation, state_id) -> final lifecycle status.
        self._tombstones: OrderedDict[tuple[int, int], GoalStateStatus] = OrderedDict()
        # object id -> (generation, state_id), so a double finalizer run is harmless.
        self._objects: dict[int, tuple[int, int]] = {}

    @property
    def live_state_count(self) -> int:
        return len(self._leases)

    @property
    def storage_size(self) -> int:
        """
        Number of client-side records retained for lifecycle bookkeeping.
        """
        return len(self) + len(self._tombstones) + len(self._objects)

    def _remember_tombstone(
            self, state_id: int, generation: int, status: GoalStateStatus):
        key = (generation, state_id)
        self._tombstones.pop(key, None)
        self._tombstones[key] = status
        while len(self._tombstones) > self.max_tombstones:
            self._tombstones.popitem(last=False)

    def acquire(self, state_id: int, generation: int, object_id: int):
        if generation != self.generation:
            return
        key = (generation, state_id)
        if key in self._tombstones:
            # A retired id must never be silently rebound to a new target.
            return
        lease = self._leases.get(state_id)
        if lease is None:
            lease = _GoalStateLease(state_id, generation)
            self._leases[state_id] = lease
        lease.objects.add(object_id)
        self._objects[object_id] = key

    def release(self, state_id: int, generation: Optional[int], object_id: int):
        recorded = self._objects.pop(object_id, None)
        if recorded is not None:
            recorded_generation, recorded_state_id = recorded
            if generation is None:
                generation = recorded_generation
            state_id = recorded_state_id
        if generation is None:
            generation = self.generation

        lease = self._leases.get(state_id)
        if lease is not None and lease.generation == generation:
            lease.objects.discard(object_id)
            if lease.objects:
                return
            self._leases.pop(state_id, None)

        if generation == self.generation:
            if (generation, state_id) in self._tombstones:
                return
            self._remember_tombstone(
                state_id, generation, GoalStateStatus.RELEASED)
            if state_id not in self:
                super().append(state_id)
        else:
            self._remember_tombstone(
                state_id, generation, GoalStateStatus.STALE)

    def mark_deleted(self, state_id: int, generation: Optional[int] = None):
        if generation is None:
            generation = self.generation
        lease = self._leases.get(state_id)
        if lease is not None:
            for object_id in list(lease.objects):
                self._objects.pop(object_id, None)
            self._leases.pop(state_id, None)
        self._remember_tombstone(
            state_id, generation, GoalStateStatus.DELETED)
        while state_id in self:
            list.remove(self, state_id)

    def invalidate(self):
        """
        Start a new server incarnation.

        Objects from the old incarnation and pending deletions are discarded.
        A later ``release`` of an old object is deliberately ignored.
        """
        old_generation = self.generation
        for state_id, lease in self._leases.items():
            if lease.generation == old_generation:
                self._remember_tombstone(
                    state_id, old_generation, GoalStateStatus.STALE)
        self._leases.clear()
        self._objects.clear()
        list.clear(self)
        self.generation = old_generation + 1

    def status(
            self,
            state_or_id: Union["GoalState", int],
            generation: Optional[int] = None,
    ) -> GoalStateStatus:
        if isinstance(state_or_id, GoalState):
            state_id = state_or_id.state_id
            if generation is None:
                generation = state_or_id._generation
        else:
            state_id = int(state_or_id)
        if generation is not None and generation != self.generation:
            return GoalStateStatus.STALE
        if generation is None:
            generation = self.generation

        key = (generation, state_id)
        if key in self._tombstones:
            return self._tombstones[key]
        lease = self._leases.get(state_id)
        if lease is not None and lease.generation == generation:
            return GoalStateStatus.LIVE
        if generation != self.generation:
            return GoalStateStatus.STALE
        # An id retired in an earlier incarnation is still a known stale
        # record, even if a new incarnation happens to reuse the number.
        if any(key_state == state_id and key_gen < self.generation
               for (key_gen, key_state) in self._tombstones):
            return GoalStateStatus.STALE
        return GoalStateStatus.UNKNOWN

@dataclass(frozen=True)
class GoalState:
    state_id: int
    goals: list[Goal]
    messages: list[Message]

    # For tracking memory usage
    _sentinel: list[int]
    _generation: Optional[int] = field(default=None, compare=False, repr=False)

    def __post_init__(self):
        manager = self._sentinel
        if not isinstance(manager, GoalStateManager):
            return
        if self._generation is None:
            object.__setattr__(self, "_generation", manager.generation)
        manager.acquire(self.state_id, self._generation, id(self))

    def __del__(self):
        try:
            manager = self._sentinel
            if isinstance(manager, GoalStateManager):
                manager.release(
                    self.state_id,
                    getattr(self, "_generation", None),
                    id(self),
                )
            else:
                manager.append(self.state_id)
        except Exception:
            # Finalizers may run during interpreter shutdown.
            pass

    def __copy__(self):
        result = self.__class__.__new__(self.__class__)
        for name in ("state_id", "goals", "messages", "_sentinel", "_generation"):
            object.__setattr__(result, name, getattr(self, name))
        manager = self._sentinel
        if isinstance(manager, GoalStateManager) and self._generation is not None:
            manager.acquire(self.state_id, self._generation, id(result))
        return result

    def __deepcopy__(self, memo):
        result = self.__class__.__new__(self.__class__)
        object.__setattr__(result, "state_id", self.state_id)
        object.__setattr__(result, "goals", _copy.deepcopy(self.goals, memo))
        object.__setattr__(result, "messages", _copy.deepcopy(self.messages, memo))
        object.__setattr__(result, "_sentinel", self._sentinel)
        object.__setattr__(result, "_generation", self._generation)
        manager = self._sentinel
        if isinstance(manager, GoalStateManager) and self._generation is not None:
            manager.acquire(self.state_id, self._generation, id(result))
        return result

    @property
    def generation(self) -> Optional[int]:
        return self._generation

    @property
    def status(self) -> GoalStateStatus:
        manager = self._sentinel
        if isinstance(manager, GoalStateManager):
            return manager.status(self)
        return GoalStateStatus.UNKNOWN

    @property
    def is_alive(self) -> bool:
        return self.status == GoalStateStatus.LIVE

    def __repr__(self):
        cls = self.__class__.__name__
        messages = f"messages={repr(self.messages)}, " if self.messages else ""
        return f"{cls}(#{self.state_id}, goals={repr(self.goals)}{messages}, _sentinel=#{len(self._sentinel)}"

    @property
    def is_solved(self) -> bool:
        """
        WARNING: Does not handle dormant goals.

        :meta public:
        """
        return not self.goals

    @staticmethod
    def parse_inner(state_id: int, goals: list, messages: list[dict], _sentinel: list[int]):
        assert _sentinel is not None
        goal_names = { g["name"]: i for i, g in enumerate(goals) }
        goals = [Goal.parse(g, goal_names) for g in goals]
        messages = [Message.parse(m) for m in messages]
        generation = getattr(_sentinel, "generation", None)
        return GoalState(state_id, goals, messages, _sentinel, generation)
    @staticmethod
    def parse(payload: dict, messages: list[dict], _sentinel: list[int]):
        return GoalState.parse_inner(payload["nextStateId"], payload["goals"], messages, _sentinel)

    def __str__(self):
        """
        :meta public:
        """
        return "\n".join([str(g) for g in self.goals])

@dataclass(frozen=True)
class Site:
    """
    Acting area of a tactic
    """
    goal_id: Optional[int] = None
    auto_resume: Optional[bool] = None

    def serial(self) -> dict:
        result = {}
        if self.goal_id is not None:
            result["goalId"] = self.goal_id
        if self.auto_resume is not None:
            result["autoResume"] = self.auto_resume
        return result

class Subsumption(Enum):
    """
    Subsumption result
    """
    NONE = 1
    SUBSUMED = 2
    CYCLE = 3

@dataclass(frozen=True)
class TacticHave:
    """
    The `have` tactic, equivalent to
    ```lean
    have {binder_name} : {branch} := ...
    ```
    """
    branch: str
    binder_name: Optional[str] = None
@dataclass(frozen=True)
class TacticLet:
    """
    The `let` tactic, equivalent to
    ```lean
    let {binder_name} : {branch} := ...
    ```
    """
    branch: str
    binder_name: Optional[str] = None
@dataclass(frozen=True)
class TacticExpr:
    """
    Assigns an expression to the current goal
    """
    expr: str
@dataclass(frozen=True)
class TacticDraft:
    """
    Assigns an expression to the current goal
    """
    expr: str

Tactic: TypeAlias = str | TacticHave | TacticLet | TacticExpr | TacticDraft | TacticMode
