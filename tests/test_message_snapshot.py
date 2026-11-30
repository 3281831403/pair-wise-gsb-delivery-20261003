from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest

from pykka import Actor

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pykka import ActorRef
    from tests.types import Event, Runtime


class NotCopyable:
    """A business object which cannot be snapshotted."""

    def __deepcopy__(self, memo: dict[int, Any]) -> NoReturn:
        msg = "cannot snapshot message"
        raise TypeError(msg)


class SnapshotActor(Actor):
    def __init__(
        self,
        gate: Event,
        holding: Event,
        seen: list[Any],
    ) -> None:
        super().__init__()
        self.gate = gate
        self.holding = holding
        self.seen = seen

    def on_receive(self, message: Any) -> Any:
        if message == "hold":
            self.holding.set()
            self.gate.wait(2)
            return "held"

        if message == "seen":
            return list(self.seen)

        if isinstance(message, dict) and "items" in message:
            payload = cast("dict[str, Any]", message)
            items = cast("list[str]", payload["items"])
            self.seen.append(list(items))
            if payload.get("mutate"):
                # Mutating the received message must not affect the snapshot
                # of a later message, nor the sender's own data.
                items.append("handler")
            return items

        return super().on_receive(message)


@pytest.fixture(scope="module")
def actor_class(runtime: Runtime) -> type[SnapshotActor]:
    class SnapshotActorImpl(SnapshotActor, runtime.actor_class):  # type: ignore[name-defined]
        pass

    return SnapshotActorImpl


@pytest.fixture
def gate(runtime: Runtime) -> Event:
    return runtime.event_class()


@pytest.fixture
def holding(runtime: Runtime) -> Event:
    return runtime.event_class()


@pytest.fixture
def seen() -> list[Any]:
    return []


@pytest.fixture
def actor_ref(
    actor_class: type[SnapshotActor],
    gate: Event,
    holding: Event,
    seen: list[Any],
) -> Iterator[ActorRef[SnapshotActor]]:
    ref = actor_class.start(gate, holding, seen)
    yield ref
    gate.set()
    ref.stop()


def test_ask_and_tell_snapshots_are_frozen_at_submission(
    actor_ref: ActorRef[SnapshotActor],
    gate: Event,
    holding: Event,
) -> None:
    actor_ref.tell("hold")
    assert holding.wait(1)

    message: dict[str, Any] = {"items": ["A"], "mutate": True}
    ask_future = actor_ref.ask(message, snapshot=True, block=False)
    message["items"].append("B")
    actor_ref.tell(message, snapshot=True)
    message["items"].append("C")

    gate.set()

    # The ask reply arrives for its own request, and reflects the snapshot
    # taken at submission time plus the handler's own mutation.
    assert ask_future.get(timeout=1) == ["A", "handler"]

    # The actor saw each submission's value, and the mutation of the first
    # received message did not leak into the second one.
    assert actor_ref.ask("seen", timeout=1) == [["A"], ["A", "B"]]

    # The sender's own data was never touched by the handler.
    assert message["items"] == ["A", "B", "C"]


def test_default_mode_shares_the_sender_data(
    actor_ref: ActorRef[SnapshotActor],
    gate: Event,
    holding: Event,
) -> None:
    actor_ref.tell("hold")
    assert holding.wait(1)

    message: dict[str, Any] = {"items": ["A"]}
    ask_future = actor_ref.ask(message, block=False)
    message["items"].append("B")
    actor_ref.tell(message)
    message["items"].append("C")

    gate.set()

    # Without snapshotting, both messages share the sender's list, so they
    # observe the updates made while they were queued.
    assert ask_future.get(timeout=1) == ["A", "B", "C"]
    assert actor_ref.ask("seen", timeout=1) == [["A", "B", "C"], ["A", "B", "C"]]
    assert message["items"] == ["A", "B", "C"]


def test_tell_with_unavailable_snapshot_fails_and_leaves_inbox_empty(
    actor_ref: ActorRef[SnapshotActor],
    gate: Event,
    holding: Event,
) -> None:
    actor_ref.tell("hold")
    assert holding.wait(1)

    message: dict[str, Any] = {"items": ["A"], "obj": NotCopyable()}

    with pytest.raises(TypeError, match="cannot snapshot message"):
        actor_ref.tell(message, snapshot=True)

    assert actor_ref.actor_inbox.empty()

    gate.set()

    assert actor_ref.ask("seen", timeout=1) == []


def test_ask_with_unavailable_snapshot_fails_without_hanging(
    actor_ref: ActorRef[SnapshotActor],
    gate: Event,
    holding: Event,
) -> None:
    actor_ref.tell("hold")
    assert holding.wait(1)

    message: dict[str, Any] = {"items": ["A"], "obj": NotCopyable()}

    with pytest.raises(TypeError, match="cannot snapshot message"):
        actor_ref.ask(message, snapshot=True, timeout=1)

    future = actor_ref.ask(message, snapshot=True, block=False)
    with pytest.raises(TypeError, match="cannot snapshot message"):
        future.get(timeout=1)

    assert actor_ref.actor_inbox.empty()

    gate.set()

    assert actor_ref.ask("seen", timeout=1) == []


def test_stop_request_is_queued_behind_snapshot_messages(
    actor_ref: ActorRef[SnapshotActor],
    gate: Event,
    holding: Event,
    seen: list[Any],
) -> None:
    actor_ref.tell("hold")
    assert holding.wait(1)

    actor_ref.tell({"items": ["A"]}, snapshot=True)
    stop_future = actor_ref.stop(block=False)

    gate.set()

    assert stop_future.get(timeout=1) is True

    # The message queued before the stop request was processed normally, and
    # the internal stop message was passed through unchanged.
    assert seen == [["A"]]
    assert not actor_ref.is_alive()
