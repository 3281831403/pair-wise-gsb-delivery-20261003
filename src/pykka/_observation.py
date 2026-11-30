from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from types import TracebackType

    from pykka import ActorRef

__all__ = ["FailureEvent", "FailureKind", "FailureObserver"]


class FailureKind(enum.Enum):
    """The kinds of request failures an actor can report to a failure observer.

    The kind tells the caller-facing outcome of a single request without
    changing how the failure itself is handled:

    - [`ASK_REPLY`][pykka.FailureKind.ASK_REPLY]: the request was made with
      [`ask()`][pykka.ActorRef.ask], the message handler raised, and the
      exception was set on the reply future. The actor is still alive and
      keeps processing messages.
    - [`TELL_FAILURE`][pykka.FailureKind.TELL_FAILURE]: the request was made
      with [`tell()`][pykka.ActorRef.tell], the message handler raised, and
      the actor is stopping. The actor has already been unregistered from
      the [`ActorRegistry`][pykka.ActorRegistry] when this event is emitted.
    - [`DRAINED_REQUEST`][pykka.FailureKind.DRAINED_REQUEST]: the request was
      accepted into the inbox, but the actor stopped before handling it, and
      the reply future was failed with
      [`ActorDeadError`][pykka.ActorDeadError] during shutdown draining.
    """

    ASK_REPLY = "ask_reply"
    TELL_FAILURE = "tell_failure"
    DRAINED_REQUEST = "drained_request"


@dataclass(frozen=True)
class FailureEvent:
    """A single observed request failure on a single actor.

    Failure events are emitted synchronously from the actor's own execution
    context, after the request's outcome (reply future value or exception,
    registry cleanup) has been settled. There is no global error queue: each
    event is delivered only to the observing actor's own
    [`failure_observer`][pykka.Actor.failure_observer], if any.
    """

    actor_ref: ActorRef[Any]
    """The actor the failed request was sent to."""

    kind: FailureKind
    """Which caller-facing outcome the failure had."""

    message: Any
    """The message of the failed request."""

    exception_type: type[BaseException] | None
    """The type of the exception that caused this event."""

    exception_value: BaseException | None
    """The exception instance that caused this event."""

    traceback: TracebackType | None
    """The traceback of the exception that caused this event."""

    hook: Literal["on_failure"] | None = None
    """The hook that raised, if the exception did not come from the handler.

    `None` means the exception was raised by the message handler itself.
    `"on_failure"` means the message handler's exception had already been
    reported, and this event reports the exception raised by the actor's own
    [`on_failure()`][pykka.Actor.on_failure] hook while handling it.
    """


class FailureObserver(Protocol):
    """Protocol for per-actor failure observers.

    An observer is a callable taking a single
    [`FailureEvent`][pykka.FailureEvent]. It is called synchronously from the
    actor's own execution context. Exceptions raised by the observer are
    logged and swallowed; they never change the outcome already published to
    the requester.
    """

    def __call__(self, event: FailureEvent) -> None: ...
