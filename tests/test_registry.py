from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from pykka import Actor, ActorRef, ActorRegistry, ActorRegistryDependencyError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from tests.types import Runtime

pytestmark = pytest.mark.usefixtures("_stop_all")


class ActorBase(Actor):
    received_messages: list[Any]

    def __init__(self) -> None:
        super().__init__()
        self.received_messages = []

    def on_receive(self, message: Any) -> None:
        self.received_messages.append(message)


class ActorA(ActorBase):
    pass


class ActorB(ActorBase):
    pass


@pytest.fixture(scope="module")
def actor_a_class(runtime: Runtime) -> type[ActorA]:
    class ActorAImpl(ActorA, runtime.actor_class):  # type: ignore[name-defined]
        pass

    return ActorAImpl


@pytest.fixture(scope="module")
def actor_b_class(runtime: Runtime) -> type[ActorB]:
    class ActorBImpl(ActorB, runtime.actor_class):  # type: ignore[name-defined]
        pass

    return ActorBImpl


@pytest.fixture
def actor_ref(actor_a_class: type[ActorA]) -> ActorRef[ActorA]:
    return actor_a_class.start()


@pytest.fixture
def a_actor_refs(actor_a_class: type[ActorA]) -> list[ActorRef[ActorA]]:
    return [actor_a_class.start() for _ in range(3)]


@pytest.fixture
def b_actor_refs(actor_b_class: type[ActorB]) -> list[ActorRef[ActorB]]:
    return [actor_b_class.start() for _ in range(5)]


def test_actor_is_registered_when_started(
    actor_ref: ActorRef[ActorA],
) -> None:
    assert actor_ref in ActorRegistry.get_all()


def test_actor_is_unregistered_when_stopped(
    actor_ref: ActorRef[ActorA],
) -> None:
    assert actor_ref in ActorRegistry.get_all()

    actor_ref.stop()

    assert actor_ref not in ActorRegistry.get_all()


def test_actor_may_be_registered_manually(
    actor_ref: ActorRef[ActorA],
) -> None:
    ActorRegistry.unregister(actor_ref)
    assert actor_ref not in ActorRegistry.get_all()

    ActorRegistry.register(actor_ref)

    assert actor_ref in ActorRegistry.get_all()


def test_actor_may_be_unregistered_multiple_times_without_error(
    actor_ref: ActorRef[ActorA],
) -> None:
    ActorRegistry.unregister(actor_ref)
    assert actor_ref not in ActorRegistry.get_all()

    ActorRegistry.unregister(actor_ref)
    assert actor_ref not in ActorRegistry.get_all()

    ActorRegistry.register(actor_ref)
    assert actor_ref in ActorRegistry.get_all()


def test_all_actors_can_be_stopped_through_registry(
    a_actor_refs: list[ActorRef[ActorA]],
    b_actor_refs: list[ActorRef[ActorB]],
) -> None:
    assert len(ActorRegistry.get_all()) == 8

    ActorRegistry.stop_all(block=True)

    assert len(ActorRegistry.get_all()) == 0


def test_stop_all_stops_last_started_actor_first_if_blocking(
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(ActorRegistry, "get_all")

    stopped_actors = []
    started_actors = [mocker.Mock(name=f"{i}") for i in range(3)]
    started_actors[0].stop.side_effect = lambda *a, **kw: stopped_actors.append(  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType]
        started_actors[0]
    )
    started_actors[1].stop.side_effect = lambda *a, **kw: stopped_actors.append(  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType]
        started_actors[1]
    )
    started_actors[2].stop.side_effect = lambda *a, **kw: stopped_actors.append(  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType]
        started_actors[2]
    )
    ActorRegistry.get_all.return_value = (  # type: ignore[attr-defined]  # pyright: ignore[reportFunctionMemberAccess]  # ty: ignore[unresolved-attribute]
        started_actors
    )

    ActorRegistry.stop_all(block=True)

    assert stopped_actors[0] == started_actors[2]
    assert stopped_actors[1] == started_actors[1]
    assert stopped_actors[2] == started_actors[0]


def test_actors_may_be_looked_up_by_class(
    actor_a_class: type[ActorA],
    a_actor_refs: list[ActorRef[ActorA]],
    b_actor_refs: list[ActorRef[ActorB]],
) -> None:
    result = ActorRegistry.get_by_class(actor_a_class)

    for a_actor in a_actor_refs:
        assert a_actor in result
    for b_actor in b_actor_refs:
        assert b_actor not in result  # type: ignore[comparison-overlap]


def test_actors_may_be_looked_up_by_superclass(
    actor_a_class: type[ActorA],
    a_actor_refs: list[ActorRef[ActorA]],
    b_actor_refs: list[ActorRef[ActorB]],
) -> None:
    result = ActorRegistry.get_by_class(actor_a_class)

    for a_actor in a_actor_refs:
        assert a_actor in result
    for b_actor in b_actor_refs:
        assert b_actor not in result  # type: ignore[comparison-overlap]


def test_actors_may_be_looked_up_by_class_name(
    actor_a_class: type[ActorA],
    a_actor_refs: list[ActorRef[ActorA]],
    b_actor_refs: list[ActorRef[ActorB]],
) -> None:
    result = ActorRegistry.get_by_class_name("ActorAImpl")

    for a_actor in a_actor_refs:
        assert a_actor in result
    for b_actor in b_actor_refs:
        assert b_actor not in result


def test_actors_may_be_looked_up_by_urn(
    actor_ref: ActorRef[ActorA],
) -> None:
    result = ActorRegistry.get_by_urn(actor_ref.actor_urn)

    assert result == actor_ref


def test_get_by_urn_returns_none_if_not_found() -> None:
    result = ActorRegistry.get_by_urn("urn:foo:bar")

    assert result is None


def test_broadcast_sends_message_to_all_actors_if_no_target(
    a_actor_refs: list[ActorRef[ActorA]],
    b_actor_refs: list[ActorRef[ActorB]],
) -> None:
    ActorRegistry.broadcast({"command": "foo"})

    running_actors = ActorRegistry.get_all()
    assert running_actors

    for actor_ref in running_actors:
        received_messages = actor_ref.proxy().received_messages.get()
        assert {"command": "foo"} in received_messages


def test_broadcast_sends_message_to_all_actors_of_given_class(
    actor_a_class: type[ActorA],
    actor_b_class: type[ActorB],
    a_actor_refs: list[ActorRef[ActorA]],
    b_actor_refs: list[ActorRef[ActorB]],
) -> None:
    ActorRegistry.broadcast({"command": "foo"}, target_class=actor_a_class)

    class_a_refs = ActorRegistry.get_by_class(actor_a_class)
    assert set(class_a_refs) == set(a_actor_refs)
    for actor_a_ref in class_a_refs:
        received_messages = actor_a_ref.proxy().received_messages.get()
        assert {"command": "foo"} in received_messages

    class_b_refs = ActorRegistry.get_by_class(actor_b_class)
    assert set(class_b_refs) == set(b_actor_refs)
    for actor_b_ref in class_b_refs:
        received_messages = actor_b_ref.proxy().received_messages.get()
        assert {"command": "foo"} not in received_messages


def test_broadcast_sends_message_to_all_actors_of_given_class_name(
    actor_a_class: type[ActorA],
    actor_b_class: type[ActorB],
    a_actor_refs: list[ActorRef[ActorA]],
    b_actor_refs: list[ActorRef[ActorB]],
) -> None:
    ActorRegistry.broadcast({"command": "foo"}, target_class="ActorAImpl")

    class_a_refs = ActorRegistry.get_by_class_name("ActorAImpl")
    assert set(class_a_refs) == set(a_actor_refs)
    for actor_a_ref in class_a_refs:
        received_messages = actor_a_ref.proxy().received_messages.get()
        assert {"command": "foo"} in received_messages

    class_b_refs = ActorRegistry.get_by_class_name("ActorBImpl")
    assert set(class_b_refs) == set(b_actor_refs)
    for actor_b_ref in class_b_refs:
        received_messages = actor_b_ref.proxy().received_messages.get()
        assert {"command": "foo"} not in received_messages


class DependencyActor(Actor):
    """Actor whose ``on_stop()`` records when it runs and can gate completion."""

    def __init__(  # noqa: PLR0913
        self,
        name: str,
        log: list[tuple[str, str]],
        log_lock: threading.Lock,
        *,
        dependee: ActorRef[Any] | None = None,
        gate: threading.Event | None = None,
        stop_delay: float = 0.0,
    ) -> None:
        super().__init__()
        self.name = name
        self.log = log
        self.log_lock = log_lock
        self.dependee = dependee
        self.gate = gate
        self.stop_delay = stop_delay

    def record(self, event: str) -> None:
        with self.log_lock:
            self.log.append((event, self.name))

    def on_receive(self, message: Any) -> Any:
        if message == "ping":
            return f"pong-{self.name}"
        return None

    def on_stop(self) -> None:
        self.record("stop_begin")
        if self.dependee is not None:
            reply = self.dependee.ask("ping", timeout=2)
            self.record(f"asked_dependee:{reply}")
        if self.stop_delay:
            time.sleep(self.stop_delay)
        if self.gate is not None:
            self.gate.wait(5)
        self.record("stop_end")


@pytest.fixture(scope="module")
def dependency_actor_class(runtime: Runtime) -> type[DependencyActor]:
    class Impl(DependencyActor, runtime.actor_class):  # type: ignore[name-defined]
        pass

    return Impl


@pytest.fixture
def shutdown_log() -> tuple[list[tuple[str, str]], threading.Lock]:
    return [], threading.Lock()


def start_dependency_actor(
    actor_class: type[DependencyActor],
    log: list[tuple[str, str]],
    log_lock: threading.Lock,
    name: str,
    **kwargs: Any,
) -> ActorRef[DependencyActor]:
    return actor_class.start(name, log, log_lock, **kwargs)


def log_contains(
    log: list[tuple[str, str]],
    log_lock: threading.Lock,
    event: str,
    name: str,
) -> bool:
    with log_lock:
        return (event, name) in log


def wait_for(
    predicate: Any,
    *,
    timeout: float = 5.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    pytest.fail("Condition was not met before timeout")


def run_in_thread(func: Any) -> threading.Thread:
    thread = threading.Thread(target=func)
    thread.start()
    return thread


def stop_everything() -> None:
    for ref in ActorRegistry.get_all():
        ref.stop(timeout=1)


def test_dependee_stays_available_until_all_consumers_have_stopped(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    gate_c = threading.Event()

    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A", dependee=b)
    c = start_dependency_actor(
        dependency_actor_class, log, log_lock, "C", dependee=b, gate=gate_c
    )

    # B is deliberately registered last, so the legacy LIFO order would stop B
    # before A and C, breaking their on_stop() calls to B.
    assert [ref.actor_urn for ref in ActorRegistry.get_all()] == [
        b.actor_urn,
        a.actor_urn,
        c.actor_urn,
    ]

    result: dict[str, Any] = {}

    def run_stop() -> None:
        result["value"] = ActorRegistry.stop_all(
            dependencies=[(a, b), (c, b)],
            timeout=5,
        )

    stopper = run_in_thread(run_stop)

    wait_for(lambda: log_contains(log, log_lock, "stop_end", "A"))
    assert not log_contains(log, log_lock, "stop_end", "C")
    assert not log_contains(log, log_lock, "stop_begin", "B")

    # A is done, C is still stopping, and B must still answer.
    assert b.ask("ping", timeout=1) == "pong-B"

    gate_c.set()
    stopper.join(10)

    assert not stopper.is_alive()
    stop_order = [name for event, name in log if event == "stop_begin"]
    assert stop_order.index("B") == len(stop_order) - 1
    assert ("asked_dependee:pong-B", "A") in log
    assert ("asked_dependee:pong-B", "C") in log

    shutdown_result = result["value"]
    assert shutdown_result == [True, True, True]
    assert shutdown_result.blocked == ()
    assert shutdown_result.failures == {}
    assert ActorRegistry.get_all() == []


def test_dependee_is_blocked_when_a_consumer_times_out(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    gate_a = threading.Event()

    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(
        dependency_actor_class, log, log_lock, "A", dependee=b, gate=gate_a
    )
    d = start_dependency_actor(dependency_actor_class, log, log_lock, "D")
    e = start_dependency_actor(dependency_actor_class, log, log_lock, "E", dependee=d)

    result: dict[str, Any] = {}

    def run_stop() -> None:
        result["value"] = ActorRegistry.stop_all(
            dependencies=[(a, b), (e, d)],
            timeout=0.3,
        )

    stopper = run_in_thread(run_stop)
    stopper.join(10)

    try:
        assert not stopper.is_alive()
        shutdown_result = result["value"]

        # The independent D/E branch still completes.
        assert not d.is_alive()
        assert not e.is_alive()

        # B is protected by its unfinished consumer A.
        assert b in shutdown_result.blocked
        assert b in ActorRegistry.get_all()
        assert b.is_alive()
        assert b.ask("ping", timeout=1) == "pong-B"
        assert set(shutdown_result.failures) == {a}
    finally:
        gate_a.set()
        stop_everything()


def test_dependee_is_blocked_when_a_consumer_stop_request_raises(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
    mocker: MockerFixture,
) -> None:
    log, log_lock = shutdown_log
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A", dependee=b)

    original_stop = ActorRef.stop
    stopped_refs: list[ActorRef[Any]] = []

    def stop_or_raise(
        self: ActorRef[Any],
        *,
        block: bool = True,
        timeout: float | None = None,
    ) -> Any:
        stopped_refs.append(self)
        if self is a:
            msg = "stop request failed"
            raise RuntimeError(msg)
        return original_stop(self, block=block, timeout=timeout)

    mocker.patch.object(ActorRef, "stop", stop_or_raise)

    try:
        result = ActorRegistry.stop_all(dependencies=[(a, b)], timeout=5)

        assert set(result.failures) == {a}
        assert result.blocked == (b,)
        assert b not in stopped_refs
        assert b.is_alive()
        assert b.ask("ping", timeout=1) == "pong-B"
    finally:
        mocker.stopall()
        a.stop(timeout=5)
        stop_everything()


def test_unrelated_branches_proceed_when_one_consumer_fails(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    gate_a = threading.Event()

    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(
        dependency_actor_class, log, log_lock, "A", dependee=b, gate=gate_a
    )
    d = start_dependency_actor(dependency_actor_class, log, log_lock, "D")
    e = start_dependency_actor(dependency_actor_class, log, log_lock, "E", dependee=d)

    result: dict[str, Any] = {}

    def run_stop() -> None:
        result["value"] = ActorRegistry.stop_all(
            dependencies=[(a, b), (e, d)],
            timeout=3,
        )

    stopper = run_in_thread(run_stop)

    try:
        wait_for(lambda: log_contains(log, log_lock, "stop_end", "E"))
        wait_for(lambda: log_contains(log, log_lock, "stop_end", "D"))
        assert not log_contains(log, log_lock, "stop_end", "A")
        assert not log_contains(log, log_lock, "stop_begin", "B")
    finally:
        gate_a.set()
        stopper.join(10)

    assert not stopper.is_alive()
    shutdown_result = result["value"]
    assert shutdown_result.blocked == ()
    assert ActorRegistry.get_all() == []


def test_invalid_dependency_graph_raises_before_any_stop_request(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
    mocker: MockerFixture,
) -> None:
    log, log_lock = shutdown_log
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A")
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    c = start_dependency_actor(dependency_actor_class, log, log_lock, "C")

    stop_spy = mocker.patch.object(
        dependency_actor_class, "stop", autospec=True, wraps=DependencyActor.stop
    )

    with pytest.raises(ActorRegistryDependencyError) as exc_info:
        ActorRegistry.stop_all(dependencies=[(a, b), (b, c), (c, a)])

    assert exc_info.value.cycles
    cycle_urns = [ref.actor_urn for ref in exc_info.value.cycles[0]]
    assert set(cycle_urns) == {a.actor_urn, b.actor_urn, c.actor_urn}
    stop_spy.assert_not_called()
    assert {ref.actor_urn for ref in ActorRegistry.get_all()} == {
        a.actor_urn,
        b.actor_urn,
        c.actor_urn,
    }


def test_unknown_member_is_reported_before_any_stop_request(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
    mocker: MockerFixture,
) -> None:
    log, log_lock = shutdown_log
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A")
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")

    stop_spy = mocker.patch.object(
        dependency_actor_class, "stop", autospec=True, wraps=DependencyActor.stop
    )

    with pytest.raises(ActorRegistryDependencyError) as exc_info:
        ActorRegistry.stop_all(dependencies=[(a, b), ("urn:uuid:not-here", b)])

    assert exc_info.value.unknown_members == ("urn:uuid:not-here",)
    stop_spy.assert_not_called()
    assert a.is_alive()
    assert b.is_alive()


def test_conflicting_relation_is_reported_before_any_stop_request(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
    mocker: MockerFixture,
) -> None:
    log, log_lock = shutdown_log
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A")
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")

    stop_spy = mocker.patch.object(
        dependency_actor_class, "stop", autospec=True, wraps=DependencyActor.stop
    )

    with pytest.raises(ActorRegistryDependencyError) as exc_info:
        ActorRegistry.stop_all(dependencies=[(a, b), (b, a)])

    assert exc_info.value.conflicts
    stop_spy.assert_not_called()
    assert a.is_alive()
    assert b.is_alive()


def test_self_dependency_is_reported_as_a_conflict(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A")

    with pytest.raises(ActorRegistryDependencyError) as exc_info:
        ActorRegistry.stop_all(dependencies=[(a, a)])

    assert exc_info.value.conflicts == ((a, a),)
    assert exc_info.value.cycles == ()


def test_mutual_dependency_is_reported_as_conflict_and_cycle(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A")
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")

    with pytest.raises(ActorRegistryDependencyError) as exc_info:
        ActorRegistry.stop_all(dependencies=[(a, b), (b, a)])

    assert len(exc_info.value.conflicts) == 2
    assert len(exc_info.value.cycles) == 1
    assert set(exc_info.value.cycles[0]) == {a, b}


def test_actor_dependencies_may_be_given_as_a_mapping(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A", dependee=b)

    result = ActorRegistry.stop_all(dependencies={a: [b]}, timeout=5)

    assert result == [True, True]
    assert ("asked_dependee:pong-B", "A") in log
    assert ActorRegistry.get_all() == []


def test_dependencies_may_reference_actors_by_urn(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A", dependee=b)

    result = ActorRegistry.stop_all(
        dependencies=[(a.actor_urn, b.actor_urn)],
        timeout=5,
    )

    assert result == [True, True]
    assert ("asked_dependee:pong-B", "A") in log


def test_stop_all_without_dependencies_keeps_lifo_order_for_real_actors(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    start_dependency_actor(dependency_actor_class, log, log_lock, "first")
    start_dependency_actor(dependency_actor_class, log, log_lock, "second")

    result = ActorRegistry.stop_all()

    assert result == [True, True]
    stop_order = [name for event, name in log if event == "stop_begin"]
    assert stop_order == ["second", "first"]
    assert ActorRegistry.get_all() == []


def test_identity_is_pinned_when_replacement_is_registered_during_shutdown(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(
        dependency_actor_class, log, log_lock, "A", dependee=b, stop_delay=0.2
    )

    replacement: dict[str, ActorRef[DependencyActor]] = {}

    def register_replacement() -> None:
        replacement["ref"] = start_dependency_actor(
            dependency_actor_class, log, log_lock, "replacement"
        )

    timer = threading.Timer(0.02, register_replacement)
    timer.start()
    try:
        ActorRegistry.stop_all(dependencies=[(a, b)], timeout=5)
        timer.join(5)

        replacement_ref = replacement["ref"]
        assert replacement_ref.is_alive()
        assert replacement_ref.ask("ping", timeout=1) == "pong-replacement"
        assert ("stop_begin", "replacement") not in log
    finally:
        timer.cancel()
        stop_everything()


def test_nonblocking_dependency_shutdown_returns_futures_in_stop_order(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A", dependee=b)

    futures = ActorRegistry.stop_all(dependencies=[(a, b)], block=False)

    assert len(futures) == 2
    assert [future.get(timeout=5) for future in futures] == [True, True]
    assert ("asked_dependee:pong-B", "A") in log
    assert ActorRegistry.get_all() == []


def test_dependencies_may_reference_actor_objects_and_proxies(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
) -> None:
    log, log_lock = shutdown_log
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A", dependee=b)

    # Mix member spellings: the actor instance and the proxy both resolve to
    # the same running actors as their refs.
    a_actor = a._actor_weakref()  # noqa: SLF001
    assert a_actor is not None
    result = ActorRegistry.stop_all(
        dependencies=[(a_actor, b.proxy())],
        timeout=5,
    )

    # The members identify the same running actors as the plain refs, so the
    # dependee B is stopped only after its consumer A.
    assert result == [True, True]
    assert ("asked_dependee:pong-B", "A") in log
    assert ActorRegistry.get_all() == []


def test_consumer_that_was_already_stopped_still_releases_its_dependee(
    dependency_actor_class: type[DependencyActor],
    shutdown_log: tuple[list[tuple[str, str]], threading.Lock],
    mocker: MockerFixture,
) -> None:
    log, log_lock = shutdown_log
    b = start_dependency_actor(dependency_actor_class, log, log_lock, "B")
    a = start_dependency_actor(dependency_actor_class, log, log_lock, "A", dependee=b)

    # Expose a consumer that is already dead to the shutdown, so its stop
    # request reports that it was already stopped. A stopped actor has still
    # terminated, so B must still be released rather than protected.
    assert a.stop(timeout=5) is True
    mocker.patch.object(ActorRegistry, "get_all", return_value=[b, a])
    try:
        result = ActorRegistry.stop_all(dependencies=[(a, b)], timeout=5)
    finally:
        mocker.stopall()

    assert result == [False, True]
    assert result.blocked == ()
    assert result.failures == {}
    assert not b.is_alive()
    assert ActorRegistry.get_all() == []
