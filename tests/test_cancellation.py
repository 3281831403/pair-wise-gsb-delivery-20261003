from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, cast

import pytest

from pykka import (
    Actor,
    Future,
    RequestCancelled,
    ThreadingFuture,
    Timeout,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pykka import ActorRef
    from tests.types import Event, Runtime

pytestmark = pytest.mark.usefixtures("_stop_all")


class CancellableActor(Actor):
    """Actor whose handlers can be parked after the request has been claimed."""

    def __init__(self, log: list[str]) -> None:
        super().__init__()
        self.log = log

    def on_receive(self, message: Any) -> Any:
        data = cast("dict[str, Any]", message)
        command: Any = data.get("command")
        name: Any = data.get("name")

        if command == "pause":
            self.log.append(name)
            data["entered"].set()
            data["release"].wait(5)
            return "released"

        if command == "work":
            self.log.append(name)
            return f"done:{name}"

        if command == "echo":
            self.log.append(name)
            return name

        return message


def _cancellable_actor_class(runtime: Runtime) -> type[CancellableActor]:
    class CancellableActorImpl(CancellableActor, runtime.actor_class):  # type: ignore[name-defined]
        pass

    return CancellableActorImpl


@pytest.fixture(scope="module")
def actor_class(runtime: Runtime) -> type[CancellableActor]:
    return _cancellable_actor_class(runtime)


@pytest.fixture
def log() -> list[str]:
    return []


@pytest.fixture
def actor_ref(
    actor_class: type[CancellableActor],
    log: list[str],
) -> Iterator[ActorRef[CancellableActor]]:
    ref = actor_class.start(log)
    yield ref
    ref.stop()


def pause_message(
    runtime: Runtime,
    name: str,
    entered: Event | None = None,
    release: Event | None = None,
) -> dict[str, Any]:
    return {
        "command": "pause",
        "name": name,
        "entered": entered or runtime.event_class(),
        "release": release or runtime.event_class(),
    }


def work_message(name: str) -> dict[str, Any]:
    return {"command": "work", "name": name}


def echo_message(name: str) -> dict[str, Any]:
    return {"command": "echo", "name": name}


def run_concurrently(*funcs: Callable[[], Any]) -> list[Any]:
    """Run the zero-argument callables at the same barrier, then join them."""
    barrier = threading.Barrier(len(funcs))
    results: list[Any] = [None] * len(funcs)

    def runner(index: int, func: Callable[[], Any]) -> None:
        barrier.wait(timeout=5)
        results[index] = func()

    threads = [
        threading.Thread(target=runner, args=(index, func))
        for index, func in enumerate(funcs)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    return results


def read_outcomes(future: Future[Any], readers: int = 2) -> list[str]:
    """Read a future from multiple threads and collect the outcome of each."""
    outcomes: list[str] = []

    def read() -> None:
        try:
            value = future.get(timeout=5)
        except RequestCancelled:
            outcomes.append("cancelled")
        except BaseException as exc:  # noqa: BLE001
            outcomes.append(f"error:{type(exc).__name__}")
        else:
            outcomes.append(f"value:{value}")

    run_concurrently(*[read for _ in range(readers)])
    return sorted(outcomes)


def test_cancelled_request_is_never_handled_and_others_keep_their_order(
    runtime: Runtime,
    actor_ref: ActorRef[CancellableActor],
    log: list[str],
) -> None:
    a_entered = runtime.event_class()
    a_release = runtime.event_class()

    future_a = actor_ref.ask(
        pause_message(runtime, "A", entered=a_entered, release=a_release),
        block=False,
    )
    assert a_entered.wait(5)

    # Queue B and C behind the paused A, then withdraw B before A is released.
    future_b = actor_ref.ask(work_message("B"), block=False)
    future_c = actor_ref.ask(work_message("C"), block=False)

    assert future_b.cancel() is True
    # Cancelling is idempotent.
    assert future_b.cancel() is True

    a_release.set()

    assert future_a.get(timeout=5) == "released"
    assert future_c.get(timeout=5) == "done:C"
    with pytest.raises(RequestCancelled):
        future_b.get(timeout=5)

    # The handler never saw B, and A and C ran in their original order.
    assert log == ["A", "C"]


def test_cancelled_request_is_seen_by_multiple_readers_without_side_effects(
    runtime: Runtime,
    actor_ref: ActorRef[CancellableActor],
    log: list[str],
) -> None:
    a_entered = runtime.event_class()
    a_release = runtime.event_class()

    future_a = actor_ref.ask(
        pause_message(runtime, "A", entered=a_entered, release=a_release),
        block=False,
    )
    assert a_entered.wait(5)

    future_b = actor_ref.ask(work_message("B"), block=False)
    assert future_b.cancel() is True

    a_release.set()
    assert future_a.get(timeout=5) == "released"

    # Every reader sees the same distinguishable cancellation result.
    assert read_outcomes(future_b) == ["cancelled", "cancelled"]
    # No reader ran the handler, and there is no handler side effect.
    assert log == ["A"]


def test_cancel_is_too_late_once_the_actor_has_started_handling_the_request(
    runtime: Runtime,
    actor_ref: ActorRef[CancellableActor],
    log: list[str],
) -> None:
    a_entered = runtime.event_class()
    a_release = runtime.event_class()

    actor_ref.ask(
        pause_message(runtime, "A", entered=a_entered, release=a_release),
        block=False,
    )
    assert a_entered.wait(5)

    b_entered = runtime.event_class()
    b_release = runtime.event_class()
    future_b = actor_ref.ask(
        pause_message(runtime, "B", entered=b_entered, release=b_release),
        block=False,
    )

    a_release.set()
    # B has been claimed and its handler has formally started.
    assert b_entered.wait(5)

    # A real "too late" result: the caller can tell the business is happening.
    assert future_b.cancel() is False

    b_release.set()
    assert future_b.get(timeout=5) == "released"
    assert log == ["A", "B"]


def test_cancel_first_and_actor_first_are_both_reachable_scheduling_orders(
    runtime: Runtime,
) -> None:
    """Pin down each side of the boundary deterministically.

    This proves the race in the other tests is a real race and not an artifact
    of one thread always winning: both "cancel wins" and "actor wins" are
    reachable through the public ``ask`` entry point.
    """
    actor_class = _cancellable_actor_class(runtime)

    # Cancel first: the actor is still parked, so B is never handled.
    log: list[str] = []
    actor_ref = actor_class.start(log)
    a_entered = runtime.event_class()
    a_release = runtime.event_class()
    future_a = actor_ref.ask(
        pause_message(runtime, "A", entered=a_entered, release=a_release),
        block=False,
    )
    assert a_entered.wait(5)
    future_b = actor_ref.ask(work_message("B"), block=False)
    assert future_b.cancel() is True
    a_release.set()
    assert future_a.get(timeout=5) == "released"
    assert read_outcomes(future_b) == ["cancelled", "cancelled"]
    assert log == ["A"]
    actor_ref.stop()

    # Actor first: let the actor claim B before the caller cancels.
    log = []
    actor_ref = actor_class.start(log)
    a_entered = runtime.event_class()
    a_release = runtime.event_class()
    future_a = actor_ref.ask(
        pause_message(runtime, "A", entered=a_entered, release=a_release),
        block=False,
    )
    assert a_entered.wait(5)
    b_entered = runtime.event_class()
    b_release = runtime.event_class()
    future_b = actor_ref.ask(
        pause_message(runtime, "B", entered=b_entered, release=b_release),
        block=False,
    )
    a_release.set()
    assert b_entered.wait(5)
    assert future_b.cancel() is False
    b_release.set()
    assert future_a.get(timeout=5) == "released"
    assert future_b.get(timeout=5) == "released"
    assert log == ["A", "B"]
    actor_ref.stop()


def test_claim_and_cancel_at_the_scheduling_boundary_have_exactly_one_winner(
    runtime: Runtime,
    actor_ref: ActorRef[CancellableActor],
    log: list[str],
) -> None:
    """Race releasing the paused A against cancelling the queued B.

    Whichever side wins is recorded, but the invariant must always hold: either
    B is cancelled and never handled, or the cancel is too late and B is
    handled for real. There must be no case where a cancelled request is still
    handled, nor a case where a too-late cancel leaves the request both
    unhandled and without a failure.
    """
    winners: list[str] = []

    for _ in range(25):
        a_entered = runtime.event_class()
        a_release = runtime.event_class()

        future_a = actor_ref.ask(
            pause_message(runtime, "A", entered=a_entered, release=a_release),
            block=False,
        )
        assert a_entered.wait(5)

        future_b = actor_ref.ask(work_message("B"), block=False)
        future_c = actor_ref.ask(work_message("C"), block=False)

        cancel_won, _ = run_concurrently(future_b.cancel, a_release.set)
        assert cancel_won in (True, False)
        winners.append("cancel" if cancel_won else "actor")

        # Blocking, uncancelled call used as a sync point.
        assert actor_ref.ask(echo_message("sync"), timeout=5) == "sync"

        assert future_a.get(timeout=5) == "released"
        assert future_c.get(timeout=5) == "done:C"

        if cancel_won:
            # The handler never ran, and every reader agrees it was cancelled.
            assert read_outcomes(future_b) == ["cancelled", "cancelled"]
            assert "B" not in log
        else:
            # Too late, but the request really ran and produced its result.
            assert read_outcomes(future_b) == ["value:done:B", "value:done:B"]
            assert log.count("B") == 1

        assert log[0] == "A"
        assert log[-1] == "sync"
        # B, if handled, kept its place between A and C.
        assert log in (["A", "C", "sync"], ["A", "B", "C", "sync"])

        log.clear()

    # Both outcomes are legitimate; whichever side took the execution right on
    # each iteration is recorded here.
    assert len(winners) == 25
    assert set(winners) <= {"cancel", "actor"}


def test_stop_distinguishes_cancelled_requests_from_requests_that_never_ran(
    runtime: Runtime,
    actor_ref: ActorRef[CancellableActor],
    log: list[str],
) -> None:
    a_entered = runtime.event_class()
    a_release = runtime.event_class()

    future_a = actor_ref.ask(
        pause_message(runtime, "A", entered=a_entered, release=a_release),
        block=False,
    )
    assert a_entered.wait(5)

    future_b = actor_ref.ask(work_message("B"), block=False)
    future_c = actor_ref.ask(work_message("C"), block=False)

    stop_future = actor_ref.stop(block=False)
    # Queued after the stop request, so it is still pending when the actor stops.
    future_d = actor_ref.ask(work_message("D"), block=False)

    assert future_b.cancel() is True

    a_release.set()

    assert future_a.get(timeout=5) == "released"
    assert future_c.get(timeout=5) == "done:C"
    assert stop_future.get(timeout=5) is True

    # The explicitly cancelled request reports cancellation.
    assert read_outcomes(future_b) == ["cancelled", "cancelled"]

    # The request that never got to run because the actor stopped reports
    # ActorDeadError, which is distinguishable from the cancellation.
    assert read_outcomes(future_d) == ["error:ActorDeadError", "error:ActorDeadError"]

    assert log == ["A", "C"]


def _race_cancel_against_stop(
    runtime: Runtime,
    actor_class: type[CancellableActor],
) -> None:
    log: list[str] = []
    actor_ref = actor_class.start(log)

    a_entered = runtime.event_class()
    a_release = runtime.event_class()

    future_a = actor_ref.ask(
        pause_message(runtime, "A", entered=a_entered, release=a_release),
        block=False,
    )
    assert a_entered.wait(5)

    future_b = actor_ref.ask(work_message("B"), block=False)

    def release_and_stop() -> Future[Any]:
        # Release the paused A so the actor races towards B and the stop
        # request while the cancel is in flight.
        a_release.set()
        return actor_ref.stop(block=False)

    cancel_won, stop_future = run_concurrently(future_b.cancel, release_and_stop)
    assert cancel_won in (True, False)
    assert stop_future.get(timeout=5) is True

    assert future_a.get(timeout=5) == "released"

    if cancel_won:
        # The cancel won the race, so the handler must never have seen B.
        assert read_outcomes(future_b) == ["cancelled", "cancelled"]
        assert "B" not in log
    else:
        # The stop won the race, but B was queued before the stop request,
        # so the actor must have handled it for real.
        assert read_outcomes(future_b) == ["value:done:B", "value:done:B"]
        assert log.count("B") == 1


def test_cancel_raced_against_stop_never_yields_an_inconsistent_terminal_state(
    runtime: Runtime,
) -> None:
    actor_class = _cancellable_actor_class(runtime)

    for _ in range(25):
        _race_cancel_against_stop(runtime, actor_class)


def test_timeout_does_not_cancel_the_request(
    runtime: Runtime,
    actor_ref: ActorRef[CancellableActor],
    log: list[str],
) -> None:
    release = runtime.event_class()

    with pytest.raises(Timeout):
        actor_ref.ask(pause_message(runtime, "P", release=release), timeout=0)

    # The timeout did not withdraw the request: the handler still ran.
    release.set()
    assert actor_ref.ask(echo_message("sync"), timeout=5) == "sync"

    assert log == ["P", "sync"]


def test_cancel_is_false_for_requests_that_are_not_cancellable() -> None:
    assert Future().cancel() is False

    future: ThreadingFuture[int] = ThreadingFuture()
    future.set(1)
    assert future.cancel() is False


def test_blocking_ask_without_cancellation_still_works(
    actor_ref: ActorRef[CancellableActor],
) -> None:
    assert actor_ref.ask(echo_message("x")) == "x"
    assert actor_ref.ask(echo_message("y"), timeout=5) == "y"
