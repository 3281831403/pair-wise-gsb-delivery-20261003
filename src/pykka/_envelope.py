from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any, Generic, TypeVar

if TYPE_CHECKING:
    from pykka import Future


T = TypeVar("T")


class Envelope(Generic[T]):
    """Envelope to add metadata to a message.

    This is an internal type and is not part of the public API.
    """

    # Using slots speeds up envelope creation with ~20%
    __slots__ = ["message", "reply_to"]

    message: T
    """The message to send."""

    reply_to: Future[Any] | None
    """The future to reply to if there is a response."""

    def __init__(
        self,
        message: T,
        reply_to: Future[Any] | None = None,
        *,
        snapshot: bool = False,
    ) -> None:
        if snapshot:
            # Take the snapshot before the envelope is put in the inbox, so that
            # the actor sees the message as it was at the time of submission, and
            # not any changes made by the sender while the message was queued.
            # The reply future is intentionally not copied, as it is a channel
            # for the reply and not part of the message payload.
            message = copy.deepcopy(message)
        self.message = message
        self.reply_to = reply_to

    def __repr__(self) -> str:
        return f"Envelope(message={self.message!r}, reply_to={self.reply_to!r})"
