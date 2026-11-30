from __future__ import annotations

import queue
import threading
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from pykka._exceptions import RequestCancelled

if TYPE_CHECKING:
    from _thread import LockType

    from pykka import Future


T = TypeVar("T")


class _EnvelopeState(Enum):
    PENDING = auto()
    CLAIMED = auto()
    CANCELLED = auto()


class Envelope(Generic[T]):
    """Envelope to add metadata to a message.

    This is an internal type and is not part of the public API.

    Each envelope is handed from the sender to the actor exactly once. Before
    the actor starts handling the message it *claims* the envelope. The sender
    may *cancel* the envelope instead, but only as long as it has not been
    claimed. Both transitions are guarded by the same lock, so exactly one of
    them wins: either the actor handles the message, or the message is never
    delivered to the actor at all.
    """

    # Using slots speeds up envelope creation with ~20%
    __slots__ = ["_lock", "_state", "message", "reply_to"]

    message: T
    """The message to send."""

    reply_to: Future[Any] | None
    """The future to reply to if there is a response."""

    _lock: LockType | None
    _state: _EnvelopeState

    def __init__(self, message: T, reply_to: Future[Any] | None = None) -> None:
        self.message = message
        self.reply_to = reply_to
        # Only messages sent with ask() can be cancelled. Fire-and-forget
        # messages avoids paying for a lock.
        self._lock = threading.Lock() if reply_to is not None else None
        self._state = _EnvelopeState.PENDING

    def claim(self) -> bool:
        """Claim the envelope for handling by the actor.

        Returns `True` if the actor may handle the message, or `False` if the
        envelope was cancelled by the sender first. A claimed envelope can no
        longer be cancelled.
        """
        if self._lock is None:
            # Not cancellable, so nothing can race with the claim.
            return True
        with self._lock:
            if self._state is not _EnvelopeState.PENDING:
                return False
            self._state = _EnvelopeState.CLAIMED
            return True

    def cancel(self) -> bool:
        """Cancel the envelope if the actor has not claimed it yet.

        Returns `True` if the request is cancelled and the actor will never
        see the message, or `False` if the actor already claimed it, in which
        case the message is being, or will be, handled normally.

        Cancelling is idempotent: repeated cancels of an already cancelled
        envelope return `True` without touching the reply future again.
        """
        if self._lock is None:
            return False
        with self._lock:
            if self._state is _EnvelopeState.CANCELLED:
                return True
            if self._state is not _EnvelopeState.PENDING:
                return False
            assert self.reply_to is not None
            try:
                self.reply_to.set_exception(
                    exc_info=(
                        RequestCancelled,
                        RequestCancelled(
                            "Request was cancelled before the actor handled it"
                        ),
                        None,
                    )
                )
            except queue.Full:
                # The reply future was already resolved by someone else,
                # so it is too late to cancel.
                return False
            self._state = _EnvelopeState.CANCELLED
            return True

    def __repr__(self) -> str:
        return f"Envelope(message={self.message!r}, reply_to={self.reply_to!r})"
