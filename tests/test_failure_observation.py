from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from pykka import (
    ActorDeadError,
    ActorRegistry,
    FailureEvent,
    FailureKind,
    ThreadingActor,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

pytestmark = pytest.mark.usefixtures("_stop_all")


def wait_for(condition: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class RegistryReadingObserver:
    """Observer that reentrantly reads the registry while observing."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.log: list[tuple[FailureEvent, bool]] = []

    def __call__(self, event: FailureEvent) -> None:
        # Reentrant registry read from inside the actor's execution context.
        registered = ActorRegistry.get_by_urn(event.actor_ref.actor_urn) is not None
        with self.lock:
            self.log.append((event, registered))

    def events(self) -> list[FailureEvent]:
        with self.lock:
            return [event for event, _ in self.log]

    def registrations(self) -> list[bool]:
        with self.lock:
            return [registered for _, registered in self.log]


class RaisingObserver:
    def __call__(self, event: FailureEvent) -> None:
        msg = f"observer itself failed on {event.kind}"
        raise RuntimeError(msg)


class ObservedActor(ThreadingActor):
    """Actor with a ValueError-raising handler and a ping handler."""

    def __init__(
        self,
        *,
        observer: RegistryReadingObserver | RaisingObserver | None = None,
        fail_on_failure: bool = False,
        handler_started: threading.Event | None = None,
        handler_gate: threading.Event | None = None,
        on_failure_log: list[BaseException | None] | None = None,
    ) -> None:
        super().__init__()
        self.failure_observer = observer
        self.fail_on_failure = fail_on_failure
        self.handler_started = handler_started
        self.handler_gate = handler_gate
        self.on_failure_log = on_failure_log

    def on_receive(self, message: Any) -> Any:
        if message == "explode":
            if self.handler_started is not None:
                self.handler_started.set()
            if self.handler_gate is not None:
                self.handler_gate.wait(timeout=5)
            raise ValueError("handler boom")
        if message == "ping":
            return "pong"
        return super().on_receive(message)

    def on_failure(
        self,
        exception_type: type[BaseException] | None,
        exception_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.on_failure_log is not None:
            self.on_failure_log.append(exception_value)
        if self.fail_on_failure:
            raise RuntimeError("on_failure boom")


@pytest.fixture
def observer() -> RegistryReadingObserver:
    return RegistryReadingObserver()


@pytest.fixture
def handler_started() -> threading.Event:
    return threading.Event()


@pytest.fixture
def handler_gate() -> threading.Event:
    return threading.Event()


@pytest.fixture
def on_failure_log() -> list[BaseException | None]:
    return []


class TestAskFailure:
    def test_ask_future_gets_original_exception_and_actor_survives(
        self,
        observer: RegistryReadingObserver,
    ) -> None:
        ref = ObservedActor.start(observer=observer)

        with pytest.raises(ValueError, match="handler boom"):
            ref.ask("explode")

        # The failure only ended this one request; the actor is still alive.
        assert ref.ask("ping") == "pong"
        assert ref.is_alive()
        assert ref in ActorRegistry.get_all()

    def test_ask_failure_is_observed_as_ask_reply(
        self,
        observer: RegistryReadingObserver,
    ) -> None:
        ref = ObservedActor.start(observer=observer)

        with pytest.raises(ValueError, match="handler boom"):
            ref.ask("explode")

        events = observer.events()
        assert len(events) == 1
        (event,) = events
        assert event.actor_ref is ref
        assert event.kind is FailureKind.ASK_REPLY
        assert event.message == "explode"
        assert event.exception_type is ValueError
        assert isinstance(event.exception_value, ValueError)
        assert event.traceback is not None
        assert event.hook is None
        # The actor survives an ask failure, so it is still registered
        # when the observer (reentrantly) reads the registry.
        assert observer.registrations() == [True]


class TestTellFailure:
    def test_tell_failure_stops_actor_and_drains_queued_ping(
        self,
        observer: RegistryReadingObserver,
        handler_started: threading.Event,
        handler_gate: threading.Event,
        on_failure_log: list[BaseException | None],
    ) -> None:
        ref = ObservedActor.start(
            observer=observer,
            handler_started=handler_started,
            handler_gate=handler_gate,
            on_failure_log=on_failure_log,
        )
        assert ref in ActorRegistry.get_all()

        ref.tell("explode")
        assert handler_started.wait(timeout=5)

        # Enqueued behind the failing tell, so it is never handled.
        ping_future = ref.ask("ping", block=False)

        handler_gate.set()

        # The already accepted ping sees the actor terminate.
        with pytest.raises(ActorDeadError, match="stopped before handling"):
            ping_future.get(timeout=5)

        assert wait_for(lambda: not ref.is_alive())
        assert wait_for(lambda: ref not in ActorRegistry.get_all())

        # The failure callback ran with the handler's original exception.
        assert wait_for(lambda: len(on_failure_log) == 1)
        assert isinstance(on_failure_log[0], ValueError)

    def test_tell_failure_event_sequence(
        self,
        observer: RegistryReadingObserver,
        handler_started: threading.Event,
        handler_gate: threading.Event,
    ) -> None:
        ref = ObservedActor.start(
            observer=observer,
            handler_started=handler_started,
            handler_gate=handler_gate,
        )
        ref.tell("explode")
        assert handler_started.wait(timeout=5)
        ping_future = ref.ask("ping", block=False)
        handler_gate.set()

        with pytest.raises(ActorDeadError):
            ping_future.get(timeout=5)

        assert wait_for(lambda: len(observer.events()) == 2)

        # The observable sequence is:
        # 1. TELL_FAILURE for the handler's ValueError, emitted after the
        #    actor was unregistered, before on_failure runs.
        # 2. DRAINED_REQUEST for the queued ping, failed with ActorDeadError
        #    during shutdown draining.
        events = observer.events()
        assert [event.kind for event in events] == [
            FailureKind.TELL_FAILURE,
            FailureKind.DRAINED_REQUEST,
        ]

        tell_event, drained_event = events
        assert tell_event.actor_ref is ref
        assert tell_event.message == "explode"
        assert tell_event.exception_type is ValueError
        assert isinstance(tell_event.exception_value, ValueError)
        assert tell_event.hook is None

        assert drained_event.actor_ref is ref
        assert drained_event.message == "ping"
        assert drained_event.exception_type is ActorDeadError
        assert isinstance(drained_event.exception_value, ActorDeadError)
        assert drained_event.hook is None

        # Registry cleanup has already happened when the tell failure is
        # observed, and stays done while the inbox is drained.
        assert observer.registrations() == [False, False]


class TestFailingOnFailureHook:
    def test_handler_and_hook_exceptions_are_observed_separately(
        self,
        observer: RegistryReadingObserver,
        handler_started: threading.Event,
        handler_gate: threading.Event,
        on_failure_log: list[BaseException | None],
    ) -> None:
        ref = ObservedActor.start(
            observer=observer,
            fail_on_failure=True,
            handler_started=handler_started,
            handler_gate=handler_gate,
            on_failure_log=on_failure_log,
        )
        ref.tell("explode")
        assert handler_started.wait(timeout=5)
        ping_future = ref.ask("ping", block=False)
        handler_gate.set()

        # The accepted ping still gets its final outcome: ActorDeadError.
        with pytest.raises(ActorDeadError):
            ping_future.get(timeout=5)

        assert wait_for(lambda: len(observer.events()) == 3)
        assert wait_for(lambda: ref not in ActorRegistry.get_all())

        # The observable sequence is:
        # 1. TELL_FAILURE with the handler's ValueError (hook=None).
        # 2. TELL_FAILURE with on_failure's own RuntimeError
        #    (hook="on_failure").
        # 3. DRAINED_REQUEST for the queued ping.
        events = observer.events()
        assert [event.kind for event in events] == [
            FailureKind.TELL_FAILURE,
            FailureKind.TELL_FAILURE,
            FailureKind.DRAINED_REQUEST,
        ]
        assert [event.hook for event in events] == [None, "on_failure", None]

        handler_event, hook_event, drained_event = events
        assert isinstance(handler_event.exception_value, ValueError)
        assert handler_event.message == "explode"
        assert isinstance(hook_event.exception_value, RuntimeError)
        assert hook_event.message == "explode"
        assert isinstance(drained_event.exception_value, ActorDeadError)
        assert drained_event.message == "ping"

        # The registry state of this round is preserved: the actor is
        # already unregistered at every observation point.
        assert observer.registrations() == [False, False, False]

        # The failure hook ran once, with the handler's original exception.
        assert len(on_failure_log) == 1
        assert isinstance(on_failure_log[0], ValueError)


class TestObserverErrors:
    def test_raising_observer_does_not_change_ask_result(self) -> None:
        ref = ObservedActor.start(observer=RaisingObserver())

        with pytest.raises(ValueError, match="handler boom"):
            ref.ask("explode")

        # The published request result is unchanged and the actor survives.
        assert ref.ask("ping") == "pong"

    def test_raising_observer_does_not_change_tell_failure_handling(
        self,
        handler_started: threading.Event,
        handler_gate: threading.Event,
    ) -> None:
        ref = ObservedActor.start(
            observer=RaisingObserver(),
            handler_started=handler_started,
            handler_gate=handler_gate,
        )
        ref.tell("explode")
        assert handler_started.wait(timeout=5)
        ping_future = ref.ask("ping", block=False)
        handler_gate.set()

        with pytest.raises(ActorDeadError):
            ping_future.get(timeout=5)

        assert wait_for(lambda: ref not in ActorRegistry.get_all())
        assert wait_for(lambda: not ref.is_alive())


class TestDefaultBehaviorWithoutObserver:
    def test_ask_failure_without_observer(self) -> None:
        ref = ObservedActor.start()

        with pytest.raises(ValueError, match="handler boom"):
            ref.ask("explode")

        assert ref.ask("ping") == "pong"
        assert ref in ActorRegistry.get_all()

    def test_tell_failure_without_observer(
        self,
        handler_started: threading.Event,
        handler_gate: threading.Event,
        on_failure_log: list[BaseException | None],
    ) -> None:
        ref = ObservedActor.start(
            handler_started=handler_started,
            handler_gate=handler_gate,
            on_failure_log=on_failure_log,
        )
        ref.tell("explode")
        assert handler_started.wait(timeout=5)
        ping_future = ref.ask("ping", block=False)
        handler_gate.set()

        with pytest.raises(ActorDeadError):
            ping_future.get(timeout=5)

        assert wait_for(lambda: ref not in ActorRegistry.get_all())
        assert wait_for(lambda: len(on_failure_log) == 1)
        assert isinstance(on_failure_log[0], ValueError)
