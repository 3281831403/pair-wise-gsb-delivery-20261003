from __future__ import annotations

import logging
import threading
from collections import defaultdict
from collections.abc import Iterable, Mapping
from concurrent import futures as _futures
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Literal,
    Protocol,
    TypeAlias,
    TypeVar,
    cast,
    overload,
)

from pykka._exceptions import ActorRegistryDependencyError

if TYPE_CHECKING:
    from pykka import Actor, ActorRef, Future

    Relation: TypeAlias = tuple[ActorRef[Any], ActorRef[Any]]
    """A consumer-to-dependee relation, both members being actor references."""

    Relations: TypeAlias = Iterable[tuple[Any, Any]] | Mapping[Any, Any]
    """Consumer-to-dependee relations, before their members are resolved.

    Both an iterable of `(consumer, dependee)` pairs and a mapping from a
    consumer to its dependees are accepted. A mapping value may be a single
    member or an iterable of members. Members may be
    [`ActorRef`][pykka.ActorRef] instances, [`Actor`][pykka.Actor] instances,
    [`ActorProxy`][pykka.ActorProxy] instances, or strings holding an actor URN
    or an actor class name.
    """

__all__ = [
    "ActorRegistry",
    "ActorRegistryDependencyError",
    "ActorRegistryStopResult",
]


logger = logging.getLogger("pykka")


A = TypeVar("A", bound="Actor")


class ActorRegistryStopResult(list[bool]):
    """The result of a dependency ordered shutdown.

    This is what [`ActorRegistry.stop_all()`][pykka.ActorRegistry.stop_all]
    returns when it is given `dependencies`.

    The object is a list of the return values from each stop request, one per
    actor that a stop request was sent to, exactly like the plain list returned
    by a shutdown without dependencies. In addition, it records the order the
    requests settled in and any work that could not be completed, so a caller
    can act on a shutdown that did not fully settle.

    /// note | Version added: Pykka 4.6
    ///

    """

    order: tuple[ActorRef[Any], ...]
    """The actors a stop request was sent to, in the order their requests settled."""

    blocked: tuple[ActorRef[Any], ...]
    """The actors that were *not* asked to stop.

    These actors are still registered and running when the shutdown returns.
    They are blocked because one or more of their consumers did not terminate,
    either because the consumer's stop request raised an exception or because it
    timed out. A consumer that was already stopped counts as terminated. Blocked
    actors are listed in registration order.
    """

    failures: dict[ActorRef[Any], BaseException]
    """The consumers whose stop request raised an exception.

    The key is the actor, and the value is the exception raised by its stop
    request. A consumer in this mapping did not terminate, so its dependees are
    reported in [`blocked`][pykka.ActorRegistryStopResult.blocked].
    """

    def __init__(
        self,
        results: Iterable[bool] = (),
        *,
        order: Iterable[ActorRef[Any]] = (),
        blocked: Iterable[ActorRef[Any]] = (),
        failures: Mapping[ActorRef[Any], BaseException] | None = None,
    ) -> None:
        super().__init__(results)
        self.order = tuple(order)
        self.blocked = tuple(blocked)
        self.failures = {} if failures is None else dict(failures)


class _DependencyGraph:
    """A validated, acyclic set of consumer-to-dependee relations."""

    __slots__ = ["actors", "actors_by_ref", "consumers", "dependees", "stop_order"]

    actors: list[ActorRef[Any]]
    """All registered actors, in registration order."""

    actors_by_ref: dict[ActorRef[Any], ActorRef[Any]]
    """Identity map from each actor to the same actor, to pin identities."""

    consumers: dict[ActorRef[Any], list[ActorRef[Any]]]
    """For each actor, the actors that depend on it."""

    dependees: dict[ActorRef[Any], list[ActorRef[Any]]]
    """For each actor, the actors it depends on."""

    stop_order: list[ActorRef[Any]]
    """A valid stop order: every consumer comes before all of its dependees."""

    def __init__(
        self,
        actors: list[ActorRef[Any]],
        consumers: dict[ActorRef[Any], list[ActorRef[Any]]],
        dependees: dict[ActorRef[Any], list[ActorRef[Any]]],
        stop_order: list[ActorRef[Any]],
    ) -> None:
        self.actors = actors
        self.actors_by_ref = {ref: ref for ref in actors}
        self.consumers = consumers
        self.dependees = dependees
        self.stop_order = stop_order


class ActorRegistry:
    """Registry which provides easy access to all running actors.

    Contains global state, but should be thread-safe.
    """

    _actor_refs: ClassVar[list[ActorRef[Any]]] = []
    _actor_refs_lock: ClassVar[threading.RLock] = threading.RLock()

    @classmethod
    def broadcast(
        cls,
        message: Any,
        target_class: str | type[Actor] | None = None,
    ) -> None:
        """Broadcast `message` to all actors of the specified `target_class`.

        If no `target_class` is specified, the message is broadcasted to all
        actors.

        Args:
            message: the message to send
            target_class: optional actor class or class name

        """
        if isinstance(target_class, str):
            targets = cls.get_by_class_name(target_class)
        elif target_class is not None:
            targets = cls.get_by_class(target_class)
        else:
            targets = cls.get_all()
        for ref in targets:
            ref.tell(message)

    @classmethod
    def get_all(cls) -> list[ActorRef[Any]]:
        """Get all running actors."""
        with cls._actor_refs_lock:
            return cls._actor_refs[:]

    @classmethod
    def get_by_class(
        cls,
        actor_class: type[A],
    ) -> list[ActorRef[A]]:
        """Get all running actors of the given class or a subclass.

        Args:
            actor_class: actor class, or any superclass of the actor

        """
        with cls._actor_refs_lock:
            return [
                ref
                for ref in cls._actor_refs
                if issubclass(ref.actor_class, actor_class)
            ]

    @classmethod
    def get_by_class_name(
        cls,
        actor_class_name: str,
    ) -> list[ActorRef[Any]]:
        """Get all running actors of the given class name."""
        with cls._actor_refs_lock:
            return [
                ref
                for ref in cls._actor_refs
                if ref.actor_class.__name__ == actor_class_name
            ]

    @classmethod
    def get_by_urn(
        cls,
        actor_urn: str,
    ) -> ActorRef[Any] | None:
        """Get an actor by its universally unique URN."""
        with cls._actor_refs_lock:
            refs = [ref for ref in cls._actor_refs if ref.actor_urn == actor_urn]
            if not refs:
                return None
            return refs[0]

    @classmethod
    def register(
        cls,
        actor_ref: ActorRef[Any],
    ) -> None:
        """Register an [`ActorRef`][pykka.ActorRef] in the registry.

        This is done automatically when an actor is started, e.g. by calling
        [`Actor.start()`][pykka.Actor.start].
        """
        with cls._actor_refs_lock:
            cls._actor_refs.append(actor_ref)
        logger.debug(f"Registered {actor_ref}")

    @overload
    @classmethod
    def stop_all(
        cls,
        *,
        block: Literal[True],
        timeout: float | None = ...,
        dependencies: Relations | None = ...,
    ) -> list[bool]: ...

    @overload
    @classmethod
    def stop_all(
        cls,
        *,
        block: Literal[False],
        timeout: float | None = ...,
        dependencies: Relations | None = ...,
    ) -> list[Future[bool]]: ...

    @overload
    @classmethod
    def stop_all(
        cls,
        *,
        block: bool = True,
        timeout: float | None = None,
        dependencies: Relations | None = None,
    ) -> list[bool] | list[Future[bool]]: ...

    @classmethod
    def stop_all(
        cls,
        *,
        block: bool = True,
        timeout: float | None = None,
        dependencies: Relations | None = None,
    ) -> list[bool] | list[Future[bool]]:
        """Stop all running actors.

        `block` and `timeout` works as for
        [`ActorRef.stop()`][pykka.ActorRef.stop].

        If no `dependencies` are provided, and `block` is `True`, the actors
        are guaranteed to be stopped in the reverse of the order they were
        started in. This is helpful if you have simple dependencies in between
        your actors, where it is sufficient to shut down actors in a LIFO
        manner: last started, first stopped.

        ## Dependency ordered shutdown

        If you pass `dependencies`, each relation is a pair of a consumer and
        a dependee, i.e. `(a, b)` means that actor `a` uses actor `b`. A
        dependee is only asked to stop once *all* of its consumers have
        terminated, so that a consumer can keep using its dependees from its
        [`on_stop()`][pykka.Actor.on_stop] method, e.g. through
        [`ask()`][pykka.ActorRef.ask], right up until the moment it stops.
        Consumers that do not depend on each other may be stopped concurrently,
        so a shutdown that does not need to wait for a slow branch does not
        stall on it.

        The relations may be given either as an iterable of `(consumer,
        dependee)` pairs or as a mapping from a consumer to its dependees. A
        mapping value may be a single member or an iterable of members. Each
        member may be an [`ActorRef`][pykka.ActorRef], an
        [`Actor`][pykka.Actor] instance, an [`ActorProxy`][pykka.ActorProxy],
        or a string holding the actor's URN or its class name. Member lookup,
        cycle detection, and conflict detection all happen *before* any stop
        request is sent to any actor.

        If a consumer does not terminate, because its stop request timed out or
        raised, its dependees are left running and reported in
        [`ActorRegistryStopResult.blocked`][pykka.ActorRegistryStopResult.blocked]
        instead of being stopped. Independent branches are still stopped, so
        one stuck consumer never prevents an unrelated branch from being
        stopped.

        The actors are resolved and pinned to their identity when `stop_all()`
        is called. If an actor is unregistered and a replacement registered
        under the same name or URN during the shutdown, the replacement is
        never stopped by this call.

        Args:
            block: whether to block until all actors have stopped
            timeout: seconds to wait for each actor to stop
            dependencies: optional consumer-to-dependee relations

        Raises:
            ActorRegistryDependencyError: if `dependencies` contains unknown
                members, a cycle, or a conflicting relation. Raised before any
                stop request is sent.

        Returns:
            a list with the return values for each stop action

        /// note | Version changed: Pykka 4.6
        The `dependencies` argument and dependency ordered shutdown were added.
        ///

        """
        if dependencies is None:
            return cls._stop_all_lifo(block=block, timeout=timeout)

        graph = cls._resolve_dependencies(dependencies)

        if not block:
            return cls._stop_all_by_dependencies_nonblocking(graph, timeout=timeout)

        return cls._stop_all_by_dependencies(graph, timeout=timeout)

    @classmethod
    def _stop_all_lifo(
        cls,
        *,
        block: bool,
        timeout: float | None,
    ) -> list[bool] | list[Future[bool]]:
        """Stop every registered actor, last registered first."""
        if block:
            return [
                ref.stop(block=True, timeout=timeout) for ref in reversed(cls.get_all())
            ]
        return [
            ref.stop(block=False, timeout=timeout) for ref in reversed(cls.get_all())
        ]

    @classmethod
    def _stop_all_by_dependencies(
        cls,
        graph: _DependencyGraph,
        *,
        timeout: float | None,
    ) -> ActorRegistryStopResult:
        """Run a dependency ordered shutdown, blocking until it settles."""
        outcome = _DependencyShutdownOutcome()

        blocked = _DependencyShutdown(
            graph,
            timeout=timeout,
            on_settled=outcome.record,
        ).run()

        return ActorRegistryStopResult(
            [outcome.results[ref] for ref in outcome.order],
            order=outcome.order,
            blocked=[ref for ref in graph.actors if ref in blocked],
            failures=outcome.failures,
        )

    @classmethod
    def _stop_all_by_dependencies_nonblocking(
        cls,
        graph: _DependencyGraph,
        *,
        timeout: float | None,
    ) -> list[Future[bool]]:
        """Start a dependency ordered shutdown without waiting for it.

        A coordinator thread sends each stop request as its consumers settle,
        exactly like the blocking shutdown, while this call returns immediately.
        The returned futures are in stop order and resolve to `True` when an
        actor stopped and `False` when it was left running because one of its
        consumers did not terminate.
        """
        if not graph.actors:
            return []

        future_prototype = graph.actors[0].actor_class._create_future()  # noqa: SLF001
        results: dict[ActorRef[Any], Future[bool]] = {
            ref: cast("Future[bool]", future_prototype.__class__())
            for ref in graph.stop_order
        }

        def run() -> None:
            blocked_refs: set[ActorRef[Any]] = set()

            def on_settled(
                ref: ActorRef[Any],
                *,
                ok: bool,
                exc: BaseException | None,
            ) -> None:
                future = results[ref]
                if exc is not None:
                    future.set_exception((type(exc), exc, exc.__traceback__))
                else:
                    future.set(ok)

            blocked_refs |= _DependencyShutdown(
                graph,
                timeout=timeout,
                on_settled=on_settled,
            ).run()
            for ref in blocked_refs:
                results[ref].set(False)

        threading.Thread(
            target=run,
            name="pykka-stop-coordinator",
            daemon=True,
        ).start()

        return [results[ref] for ref in graph.stop_order]

    @classmethod
    def _resolve_dependencies(
        cls,
        dependencies: Relations,
    ) -> _DependencyGraph:
        """Resolve, validate, and order the given consumer-to-dependee relations.

        All validation happens here, before any stop request is sent.
        """
        registered = cls.get_all()
        by_urn, by_class_name = _build_lookup(registered)
        lookup = _MemberLookup(registered, by_urn=by_urn, by_class_name=by_class_name)

        unknown: list[Any] = []
        relations: list[Relation] = []
        conflicts: list[Relation] = []
        cycles: list[list[ActorRef[Any]]] = []
        seen: set[tuple[str, str]] = set()

        for consumer_member, dependee_member in _iter_relations(dependencies):
            consumer = lookup.resolve(consumer_member)
            dependee = lookup.resolve(dependee_member)
            if consumer is None:
                unknown.append(consumer_member)
            if dependee is None:
                unknown.append(dependee_member)
            if consumer is None or dependee is None:
                continue

            if consumer is dependee:
                conflicts.append((consumer, dependee))
                continue

            key = (consumer.actor_urn, dependee.actor_urn)
            if key in seen:
                continue
            seen.add(key)
            relations.append((consumer, dependee))

        if unknown:
            raise ActorRegistryDependencyError(
                "Unknown actor(s) in dependencies: " + _format_members(unknown),
                unknown_members=unknown,
            )

        # Describing the same two actors as depending on each other in both
        # directions is a contradictory description of one relationship, and
        # also a two-actor cycle. Report it as both so the caller can find it
        # whichever way it looks for the problem.
        _collect_mutual_conflicts(relations, seen, conflicts, cycles)

        if conflicts:
            raise ActorRegistryDependencyError(
                "Conflicting dependency relations: " + _format_relations(conflicts),
                conflicts=conflicts,
                cycles=cycles,
            )

        graph = _build_graph(registered, relations)
        if len(graph.stop_order) != len(graph.actors):
            cycles.extend(_find_cycles(graph))
            raise ActorRegistryDependencyError(
                "Dependency cycle(s) detected: " + _format_cycles(cycles),
                cycles=cycles,
            )
        return graph

    @classmethod
    def unregister(
        cls,
        actor_ref: ActorRef[A],
    ) -> None:
        """Remove an [`ActorRef`][pykka.ActorRef] from the registry.

        This is done automatically when an actor is stopped, e.g. by calling
        [`Actor.stop()`][pykka.Actor.stop].
        """
        removed = False
        with cls._actor_refs_lock:
            if actor_ref in cls._actor_refs:
                cls._actor_refs.remove(actor_ref)
                removed = True
        if removed:
            logger.debug(f"Unregistered {actor_ref}")
        else:
            logger.debug(f"Unregistered {actor_ref} (not found in registry)")


class _DependencyShutdownOutcome:
    """Accumulates the settled actors of a blocking dependency ordered shutdown."""

    __slots__ = ["failures", "order", "results"]

    def __init__(self) -> None:
        self.results: dict[ActorRef[Any], bool] = {}
        self.order: list[ActorRef[Any]] = []
        self.failures: dict[ActorRef[Any], BaseException] = {}

    def record(
        self,
        ref: ActorRef[Any],
        *,
        ok: bool,
        exc: BaseException | None,
    ) -> None:
        self.order.append(ref)
        self.results[ref] = ok
        if exc is not None:
            self.failures[ref] = exc


class _SettledCallback(Protocol):
    """Callback for an actor whose stop request has settled."""

    def __call__(
        self,
        ref: ActorRef[Any],
        *,
        ok: bool,
        exc: BaseException | None,
    ) -> None: ...


class _DependencyShutdown:
    """Coordinates one dependency ordered shutdown run."""

    __slots__ = [
        "blocked",
        "failed",
        "graph",
        "inflight",
        "on_settled",
        "pending",
        "pool",
        "timeout",
    ]

    def __init__(
        self,
        graph: _DependencyGraph,
        *,
        timeout: float | None,
        on_settled: _SettledCallback,
    ) -> None:
        self.graph = graph
        self.timeout = timeout
        self.on_settled = on_settled
        self.pending = {ref: len(graph.consumers[ref]) for ref in graph.actors}
        self.inflight: dict[ActorRef[Any], _futures.Future[bool]] = {}
        self.failed: set[ActorRef[Any]] = set()
        self.blocked: set[ActorRef[Any]] = set()
        self.pool = _futures.ThreadPoolExecutor(
            max_workers=max(1, len(graph.actors)),
            thread_name_prefix="pykka-stop",
        )

    def run(self) -> set[ActorRef[Any]]:
        """Stop every actor in dependency order; return the blocked actors."""
        try:
            for ref in reversed(self.graph.actors):
                if self.pending[ref] == 0:
                    self._submit(ref)

            while self.inflight:
                done, _ = _futures.wait(
                    self.inflight.values(),
                    return_when=_futures.FIRST_COMPLETED,
                )
                for ref, future in list(self.inflight.items()):
                    if future in done:
                        del self.inflight[ref]
                        self._settle(ref, future)
        finally:
            self.pool.shutdown(wait=True)
        return self.blocked

    def _submit(self, ref: ActorRef[Any]) -> None:
        self.inflight[ref] = self.pool.submit(
            self.graph.actors_by_ref[ref].stop,
            block=True,
            timeout=self.timeout,
        )

    def _settle(
        self,
        ref: ActorRef[Any],
        future: _futures.Future[bool],
    ) -> None:
        error: BaseException | None = None
        try:
            ok = future.result()
        except BaseException as exc:  # noqa: BLE001
            ok = False
            error = exc
            logger.warning(f"Dependency ordered shutdown: {ref} did not stop: {exc!r}")
        self.on_settled(ref, ok=ok, exc=error)
        # A `False` result means the actor was already stopped. The actor has
        # still terminated, so its dependees are released; only a raising stop
        # request leaves them protected.
        self._release(ref, terminated=error is None)

    def _release(
        self,
        terminated_ref: ActorRef[Any],
        *,
        terminated: bool,
    ) -> None:
        stack: list[tuple[ActorRef[Any], bool]] = [(terminated_ref, terminated)]
        while stack:
            current, current_terminated = stack.pop()
            if not current_terminated:
                self.failed.add(current)
            for dependee in self.graph.dependees.get(current, ()):
                self.pending[dependee] -= 1
                if self.pending[dependee] > 0:
                    continue
                consumers = self.graph.consumers[dependee]
                if any(c in self.failed or c in self.blocked for c in consumers):
                    self.blocked.add(dependee)
                    stack.append((dependee, False))
                else:
                    self._submit(dependee)


def _iter_relations(
    dependencies: Relations,
) -> Iterable[tuple[Any, Any]]:
    """Normalize both accepted relation formats into `(consumer, dependee)` pairs."""
    if isinstance(dependencies, Mapping):
        for consumer, dependees in dependencies.items():
            if _is_single_member(dependees):
                yield (consumer, dependees)
            else:
                for dependee in dependees:
                    yield (consumer, dependee)
        return

    for relation in dependencies:
        consumer, dependee = relation
        yield (consumer, dependee)


def _is_single_member(value: Any) -> bool:
    """Whether a mapping value is a single relation member, not a collection."""
    if isinstance(value, (str, bytes)):
        return True
    return _as_actor_ref(value) is not None


def _build_lookup(
    registered: list[ActorRef[Any]],
) -> tuple[dict[str, ActorRef[Any]], dict[str, list[ActorRef[Any]]]]:
    by_urn: dict[str, ActorRef[Any]] = {}
    by_class_name: dict[str, list[ActorRef[Any]]] = defaultdict(list)
    for ref in registered:
        by_urn[ref.actor_urn] = ref
        by_class_name[ref.actor_class.__name__].append(ref)
    return by_urn, dict(by_class_name)


class _MemberLookup:
    """Resolves relation members against the actors being stopped."""

    __slots__ = ["by_class_name", "by_urn", "registered"]

    def __init__(
        self,
        registered: list[ActorRef[Any]],
        *,
        by_urn: Mapping[str, ActorRef[Any]],
        by_class_name: Mapping[str, list[ActorRef[Any]]],
    ) -> None:
        self.registered = registered
        self.by_urn = by_urn
        self.by_class_name = by_class_name

    def resolve(self, member: Any) -> ActorRef[Any] | None:
        """Resolve one relation member to a registered actor, or `None`."""
        candidate = _as_actor_ref(member)

        if candidate is not None:
            for registered_ref in self.registered:
                if registered_ref is candidate:
                    return registered_ref
            return None

        if isinstance(member, str):
            if member in self.by_urn:
                return self.by_urn[member]
            matches = self.by_class_name.get(member, [])
            if len(matches) == 1:
                return matches[0]

        return None


def _collect_mutual_conflicts(
    relations: list[Relation],
    seen: set[tuple[str, str]],
    conflicts: list[Relation],
    cycles: list[list[ActorRef[Any]]],
) -> None:
    """Report relations that describe the same pair in both directions."""
    cycle_keys: set[frozenset[str]] = set()
    for consumer, dependee in relations:
        if (dependee.actor_urn, consumer.actor_urn) not in seen:
            continue
        conflicts.append((consumer, dependee))
        cycle_key = frozenset((consumer.actor_urn, dependee.actor_urn))
        if cycle_key not in cycle_keys:
            cycle_keys.add(cycle_key)
            cycles.append([consumer, dependee])


def _is_actor_ref(value: Any) -> bool:
    """Whether `value` itself looks like an `ActorRef`."""
    return hasattr(value, "actor_urn") and hasattr(value, "actor_class")


def _as_actor_ref(member: Any) -> ActorRef[Any] | None:
    """Coerce an `ActorRef`, `ActorProxy`, or `Actor` into an `ActorRef`.

    Returns `None` when the member does not identify an actor reference.
    """
    # Check the wrapped reference first. `Actor` exposes an `actor_ref`
    # property and `ActorProxy` an `actor_ref` attribute, so both are resolved
    # without round-tripping to the actor itself.
    wrapped = getattr(member, "actor_ref", None)
    if wrapped is not None and _is_actor_ref(wrapped):
        return cast("ActorRef[Any]", wrapped)

    if _is_actor_ref(member):
        return cast("ActorRef[Any]", member)

    return None


def _build_graph(
    registered: list[ActorRef[Any]],
    relations: Iterable[Relation],
) -> _DependencyGraph:
    """Build the dependency graph and a valid stop order for it."""
    consumers: dict[ActorRef[Any], list[ActorRef[Any]]] = {
        ref: [] for ref in registered
    }
    dependees: dict[ActorRef[Any], list[ActorRef[Any]]] = {
        ref: [] for ref in registered
    }
    for consumer, dependee in relations:
        consumers[dependee].append(consumer)
        dependees[consumer].append(dependee)

    # Kahn's algorithm over the "consumer before dependee" edges. Seeding the
    # ready set in reverse registration order keeps the familiar "last
    # registered, first stopped" feel within each layer.
    remaining = {ref: len(consumers[ref]) for ref in registered}
    ready = [ref for ref in reversed(registered) if remaining[ref] == 0]
    stop_order: list[ActorRef[Any]] = []
    while ready:
        ref = ready.pop(0)
        stop_order.append(ref)
        for dependee in dependees[ref]:
            remaining[dependee] -= 1
            if remaining[dependee] == 0:
                ready.append(dependee)

    return _DependencyGraph(
        actors=list(registered),
        consumers=consumers,
        dependees=dependees,
        stop_order=stop_order,
    )


def _find_cycles(graph: _DependencyGraph) -> list[list[ActorRef[Any]]]:
    """Find a cycle among the actors that the topological sort could not order."""
    unordered = set(graph.actors) - set(graph.stop_order)
    if not unordered:
        return []

    # The actors left unordered are guaranteed to contain at least one cycle.
    # Search dependee edges within that remainder with a depth-first walk that
    # backtracks out of dead ends, so a branch that merely feeds into the
    # cycle does not hide it.
    visited: set[ActorRef[Any]] = set()
    for start in graph.actors:
        if start not in unordered or start in visited:
            continue
        path: list[ActorRef[Any]] = []
        positions: dict[str, int] = {}
        stack: list[tuple[ActorRef[Any], int]] = [(start, 0)]
        while stack:
            current, index = stack[-1]
            if index == 0:
                position = positions.get(current.actor_urn)
                if position is not None:
                    return [path[position:]]
                positions[current.actor_urn] = len(path)
                path.append(current)
                visited.add(current)
            nexts = [ref for ref in graph.dependees[current] if ref in unordered]
            if index < len(nexts):
                stack[-1] = (current, index + 1)
                stack.append((nexts[index], 0))
            else:
                stack.pop()
                path.pop()
                del positions[current.actor_urn]

    return []


def _format_members(members: Iterable[Any]) -> str:
    return ", ".join(repr(member) for member in members)


def _format_relations(relations: Iterable[Relation]) -> str:
    return ", ".join(f"{consumer} -> {dependee}" for consumer, dependee in relations)


def _format_cycles(cycles: Iterable[Iterable[ActorRef[Any]]]) -> str:
    return "; ".join(
        " -> ".join([*(str(ref) for ref in cycle), str(cycle[0])]) for cycle in cycles
    )
