"""
Dependency planning for task pre/post chains.

Planning is deliberately separate from execution: references are resolved,
the dependency graph is checked for cycles, and only a successful plan is
expanded into calls that an `.Executor` may run.
"""

from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterator,
    List,
    Optional,
    Sequence,
    Tuple,
)

from .tasks import Call, Task

if TYPE_CHECKING:
    from .collection import Collection


def _call_params(call: Call) -> str:
    return "args={!r}, kwargs={!r}".format(call.args, call.kwargs)


def _edge_detail(edge: "PlanEdge") -> str:
    bits = [_call_params(edge.call)]
    if edge.call.called_as is not None:
        bits.insert(0, "called_as={!r}".format(edge.call.called_as))
    return "{} [{}]".format(edge.kind, ", ".join(bits))


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return tuple(
            (key, _freeze(item))
            for key, item in sorted(
                value.items(), key=lambda pair: repr(pair[0])
            )
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    try:
        hash(value)
    except TypeError:
        return repr(value)
    return value


def _identity_key(call: Call, scope: str) -> Tuple[Any, ...]:
    return (
        call.task,
        scope,
        _freeze(call.args),
        _freeze(call.kwargs),
    )


@dataclass(eq=False)
class PlanNode:
    """
    One actual task invocation in a dependency plan.

    A node is identified by its task, its collection scope, its positional
    arguments, and its keyword arguments. ``called_as`` is intentionally not
    part of the identity: aliases in the same collection refer to the same
    actual call. The edge which reached the node retains the alias used.
    """

    call: Call
    scope: str
    occurrences: List[Call] = field(default_factory=list)
    incoming: List["PlanEdge"] = field(default_factory=list)
    outgoing: List["PlanEdge"] = field(default_factory=list)
    has_root: bool = False
    _state: int = field(default=0, repr=False)

    @property
    def task(self) -> Task:
        return self.call.task

    @property
    def name(self) -> str:
        return self.call.task.name

    @property
    def args(self) -> Tuple[Any, ...]:
        return self.call.args

    @property
    def kwargs(self) -> Dict[str, Any]:
        return self.call.kwargs

    @property
    def called_as(self) -> Optional[str]:
        return self.call.called_as

    @property
    def routes(self) -> List[Optional[str]]:
        routes: List[Optional[str]] = []
        for call in self.occurrences:
            if call.called_as not in routes:
                routes.append(call.called_as)
        return routes

    @property
    def identity(self) -> Tuple[Any, ...]:
        return (
            self.name,
            self.scope,
            _freeze(self.args),
            _freeze(self.kwargs),
        )

    @property
    def identity_basis(self) -> Dict[str, Any]:
        return {
            "task": self.name,
            "collection": self.scope,
            "args": self.args,
            "kwargs": self.kwargs,
            "called_as": self.routes,
        }

    @property
    def is_duplicate(self) -> bool:
        return len(self.occurrences) > 1

    @property
    def duplicate_count(self) -> int:
        return max(0, len(self.occurrences) - 1)

    @property
    def duplicate_basis(self) -> str:
        return (
            "task={!r}, collection={!r}, {}, called_as={!r}"
        ).format(
            self.name,
            self.scope,
            _call_params(self.call),
            self.routes,
        )

    def __str__(self) -> str:
        return "{} [collection={!r}, {}]".format(
            self.name, self.scope, _call_params(self.call)
        )


@dataclass(eq=False)
class PlanEdge:
    """
    A pre/post dependency edge, retaining the call which formed the edge.
    """

    source: PlanNode
    target: PlanNode
    kind: str
    call: Call
    reference: Any
    shared: bool = False

    @property
    def edge_type(self) -> str:
        return self.kind

    @property
    def called_as(self) -> Optional[str]:
        return self.call.called_as

    @property
    def args(self) -> Tuple[Any, ...]:
        return self.call.args

    @property
    def kwargs(self) -> Dict[str, Any]:
        return self.call.kwargs

    def __str__(self) -> str:
        return "{} --{}--> {}".format(
            self.source.name, _edge_detail(self), self.target.name
        )


@dataclass(eq=False)
class UnresolvedReference:
    """A pre/post reference which did not name an actual task."""

    owner: Optional[PlanNode]
    kind: str
    reference: Any
    reason: str

    def __str__(self) -> str:
        owner = "top level" if self.owner is None else self.owner.name
        return (
            "from {!r} via {}: {!r} ({})"
        ).format(owner, self.kind, self.reference, self.reason)


@dataclass(eq=False)
class CyclePath:
    """The nodes and edges making up one dependency cycle."""

    nodes: List[PlanNode]
    edges: List[PlanEdge]

    def __str__(self) -> str:
        lines = ["Dependency cycle detected:"]
        if not self.nodes:
            return lines[0]
        lines.append("  " + str(self.nodes[0]))
        for edge in self.edges:
            lines.append(
                "    --{}--> {}".format(_edge_detail(edge), edge.target)
            )
        return "\n".join(lines)


@dataclass(eq=False)
class DuplicateDecision:
    """Evidence for keeping or removing one occurrence of a call."""

    call: Call
    node: PlanNode
    original: Optional[Call]
    duplicate: bool
    selected: bool
    reason: str
    basis: Dict[str, Any]

    @property
    def is_duplicate(self) -> bool:
        return self.duplicate


class ExecutionPlan:
    """A preflighted, ordered plan of task calls."""

    def __init__(
        self,
        collection: "Collection",
        roots: Sequence[Call],
        nodes: Sequence[PlanNode],
        edges: Sequence[PlanEdge],
        unresolved: Sequence[UnresolvedReference],
        cycles: Sequence[CyclePath],
    ) -> None:
        self.collection = collection
        self.root_calls = list(roots)
        self.nodes = list(nodes)
        self.edges = list(edges)
        self.unresolved = list(unresolved)
        self.cycles = list(cycles)
        self.scopes = _scope_map(collection)
        self.node_index: Dict[Tuple[Any, ...], PlanNode] = {
            _identity_key(node.call, node.scope): node for node in self.nodes
        }
        self.occurrences: List[Call] = []
        self.dedupe_decisions: List[DuplicateDecision] = []
        self.calls: List[Call] = []
        self.dedupe_enabled = True

    @property
    def root_nodes(self) -> List[PlanNode]:
        return [node for node in self.nodes if node.has_root]

    @property
    def shared_edges(self) -> List[PlanEdge]:
        return [edge for edge in self.edges if edge.shared]

    @property
    def duplicates(self) -> List[DuplicateDecision]:
        return [item for item in self.dedupe_decisions if item.duplicate]

    @property
    def errors(self) -> List[str]:
        return [str(cycle) for cycle in self.cycles] + [
            str(item) for item in self.unresolved
        ]

    @property
    def ok(self) -> bool:
        return not self.cycles and not self.unresolved

    def select(self, dedupe: bool) -> None:
        """Build the final ordered call list from all occurrences."""

        self.dedupe_enabled = dedupe
        self.calls = []
        self.dedupe_decisions = []
        seen: List[PlanNode] = []
        first_calls: Dict[PlanNode, Call] = {}
        for call in self.occurrences:
            node = self._node_for_call(call)
            assert node is not None
            duplicate = node in seen
            selected = not duplicate or not dedupe
            original = first_calls.get(node)
            if dedupe and duplicate:
                reason = (
                    "duplicate: same task {!r}, collection {!r}, {}, "
                    "first reached as {!r}, repeated as {!r}"
                ).format(
                    node.name,
                    node.scope,
                    _call_params(call),
                    original.called_as if original else None,
                    call.called_as,
                )
            elif duplicate:
                reason = (
                    "kept: same {} was seen earlier, but deduplication is "
                    "disabled"
                ).format(node.duplicate_basis)
            else:
                reason = (
                    "selected: no earlier call had the same task, "
                    "collection, args and kwargs"
                )
            decision = DuplicateDecision(
                call=call,
                node=node,
                original=original,
                duplicate=duplicate,
                selected=selected,
                reason=reason,
                basis=node.identity_basis,
            )
            self.dedupe_decisions.append(decision)
            if selected:
                self.calls.append(call)
            if not duplicate:
                seen.append(node)
                first_calls[node] = call

    def _node_for_call(self, call: Call) -> Optional[PlanNode]:
        key = _identity_key(call, self.collection_scope(call))
        return self.node_index.get(key)

    def collection_scope(self, call: Call) -> str:
        return _collection_scope(self.collection, call, self.scopes)

    def validate(self) -> None:
        """Raise a specific preflight error if planning found problems."""

        if not self.ok:
            from .exceptions import (
                DependencyCycleError,
                DependencyPreflightError,
                UnresolvedDependencyError,
            )

            if self.cycles and self.unresolved:
                message = "\n\n".join(str(x) for x in self.cycles)
                message += (
                    "\n\nUnresolved dependency references:\n"
                    + "\n".join(
                        "  - {}".format(x) for x in self.unresolved
                    )
                )
                raise DependencyPreflightError(
                    message,
                    cycles=self.cycles,
                    unresolved=self.unresolved,
                )
            elif self.cycles:
                raise DependencyCycleError(
                    "\n\n".join(str(x) for x in self.cycles),
                    cycles=self.cycles,
                )
            else:
                raise UnresolvedDependencyError(
                    "Unresolved dependency references:\n"
                    + "\n".join("  - {}".format(x) for x in self.unresolved),
                    unresolved=self.unresolved,
                )

    def __iter__(self) -> Iterator[Call]:
        return iter(self.calls)

    def __len__(self) -> int:
        return len(self.calls)


DependencyPlan = ExecutionPlan


def _scope_map(collection: "Collection") -> Dict[str, str]:
    scopes: Dict[str, str] = {}
    for primary, aliases in collection.task_names.items():
        scopes[primary] = primary
        for alias in aliases:
            scopes[alias] = primary
    return scopes


def _collection_scope(
    collection: "Collection",
    call: Call,
    scopes: Optional[Dict[str, str]] = None,
) -> str:
    name = call.called_as
    if name is None:
        return call.task.name
    name = collection.transform(name)
    if scopes is None:
        scopes = _scope_map(collection)
    return scopes.get(name, name)


@dataclass
class _Frame:
    node: PlanNode
    dependencies: Optional[List[Tuple[str, Any]]] = None
    index: int = 0
    incoming: Optional[PlanEdge] = None


class DependencyPlanner:
    """Resolve pre/post references and build a cycle-free execution plan."""

    def __init__(self, collection: "Collection") -> None:
        self.collection = collection
        self.nodes: List[PlanNode] = []
        self.edges: List[PlanEdge] = []
        self.unresolved: List[UnresolvedReference] = []
        self.cycles: List[CyclePath] = []
        self.roots: List[Call] = []
        self.root_nodes: List[PlanNode] = []
        self._active: Dict[PlanNode, int] = {}
        self._scopes = _scope_map(collection)
        self._node_index: Dict[Tuple[Any, ...], PlanNode] = {}

    def build(
        self, calls: Sequence[Any], dedupe: bool = True
    ) -> ExecutionPlan:
        for raw in calls:
            call = self._resolve(raw, kind="root", owner=None)
            if call is None:
                continue
            self.roots.append(call)
            node = self._node_for(call)
            node.has_root = True
            self.root_nodes.append(node)

        for node in self.root_nodes:
            if node._state == 0:
                self._walk(node)

        for edge in self.edges:
            edge.shared = len(edge.target.incoming) > 1

        plan = ExecutionPlan(
            collection=self.collection,
            roots=self.roots,
            nodes=self.nodes,
            edges=self.edges,
            unresolved=self.unresolved,
            cycles=self.cycles,
        )
        if plan.ok:
            plan.occurrences = self._expand()
            for call in plan.occurrences:
                node = plan._node_for_call(call)
                assert node is not None
                node.occurrences.append(call)
        plan.select(dedupe)
        return plan

    def _walk(self, root: PlanNode) -> None:
        root._state = 1
        self._active[root] = 0
        frames = [_Frame(node=root)]
        while frames:
            frame = frames[-1]
            if frame.dependencies is None:
                frame.dependencies = self._dependencies(frame.node)
            if frame.index >= len(frame.dependencies):
                frame.node._state = 2
                self._active.pop(frame.node, None)
                frames.pop()
                continue
            kind, raw = frame.dependencies[frame.index]
            frame.index += 1
            call = self._resolve(raw, kind=kind, owner=frame.node)
            if call is None:
                continue
            target = self._node_for(call)
            edge = PlanEdge(
                source=frame.node,
                target=target,
                kind=kind,
                call=call,
                reference=raw,
            )
            self.edges.append(edge)
            frame.node.outgoing.append(edge)
            target.incoming.append(edge)
            if target._state == 1:
                start = self._active[target]
                nodes = [item.node for item in frames[start:]] + [target]
                edges = [
                    item.incoming for item in frames[start + 1 :]
                    if item.incoming is not None
                ] + [edge]
                self.cycles.append(CyclePath(nodes=nodes, edges=edges))
            elif target._state == 0:
                target._state = 1
                self._active[target] = len(frames)
                frames.append(_Frame(node=target, incoming=edge))

    def _dependencies(self, node: PlanNode) -> List[Tuple[str, Any]]:
        dependencies: List[Tuple[str, Any]] = []
        for kind in ("pre", "post"):
            for raw in getattr(node.call, kind) or []:
                dependencies.append((kind, raw))
        return dependencies

    def _node_for(self, call: Call) -> PlanNode:
        scope = _collection_scope(self.collection, call, self._scopes)
        key = _identity_key(call, scope)
        node = self._node_index.get(key)
        if node is not None:
            return node
        node = PlanNode(call=call, scope=scope)
        self.nodes.append(node)
        self._node_index[key] = node
        return node

    def _resolve(
        self, raw: Any, kind: str, owner: Optional[PlanNode]
    ) -> Optional[Call]:
        call: Optional[Call]
        if isinstance(raw, Call):
            call = raw
        elif isinstance(raw, Task):
            call = Call(raw)
        elif isinstance(raw, str):
            call = self._string_reference(raw, kind, owner)
        elif (
            isinstance(raw, tuple)
            and len(raw) == 2
            and isinstance(raw[0], str)
            and isinstance(raw[1], dict)
        ):
            name, kwargs = raw
            task = self._lookup(name, owner, kind)
            if task is None:
                return None
            call = Call(task, called_as=name, kwargs=kwargs)
        else:
            self._report(
                owner,
                kind,
                raw,
                "expected a Task, Call, name, or (name, kwargs) pair",
            )
            return None
        if call is None:
            return None
        if not isinstance(call.task, Task):
            self._report(owner, kind, raw, "reference did not name a Task")
            return None
        if call.called_as is not None:
            task = self._lookup(
                call.called_as, owner, kind, report=False
            )
            if task is not call.task:
                self._report(
                    owner,
                    kind,
                    raw,
                    "called_as {!r} did not resolve to the referenced "
                    "task".format(call.called_as),
                )
                return None
        return call

    def _string_reference(
        self, name: str, kind: str, owner: Optional[PlanNode]
    ) -> Optional[Call]:
        task = self._lookup(name, owner, kind)
        if task is None:
            return None
        return Call(task, called_as=name)

    def _lookup(
        self,
        name: str,
        owner: Optional[PlanNode] = None,
        kind: str = "lookup",
        report: bool = True,
    ) -> Optional[Task]:
        try:
            task = self.collection[name]
        except (KeyError, ValueError, TypeError) as error:
            if report:
                self._report(
                    owner,
                    kind,
                    name,
                    "unknown task or alias ({})".format(error),
                )
            return None
        if not isinstance(task, Task):
            return None
        return task

    def _report(
        self,
        owner: Optional[PlanNode],
        kind: str,
        reference: Any,
        reason: str,
    ) -> None:
        self.unresolved.append(
            UnresolvedReference(
                owner=owner,
                kind=kind,
                reference=reference,
                reason=reason,
            )
        )

    def _expand(self) -> List[Call]:
        calls: List[Call] = []
        stack: List[Tuple[str, Call]] = [
            ("enter", call) for call in reversed(self.roots)
        ]
        while stack:
            action, call = stack.pop()
            if action == "emit":
                calls.append(call)
                continue
            node = self._node_for(call)
            actions: List[Tuple[str, Call]] = []
            for edge in node.outgoing:
                if edge.kind == "pre":
                    actions.append(("enter", edge.call))
            actions.append(("emit", call))
            for edge in node.outgoing:
                if edge.kind == "post":
                    actions.append(("enter", edge.call))
            stack.extend(reversed(actions))
        return calls
