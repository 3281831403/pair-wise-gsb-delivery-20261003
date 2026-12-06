"""Deterministic, in-process stand-ins for as-of reads.

These helpers do not talk to a NATS server. They model the backing stream as an
ordered list of stored messages, so tests can pin exact stream sequences,
simulate purged/truncated history, and append a "late" message while a query is
in flight.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from nats.client.message import Headers
from nats.jetstream.message import Message, Metadata, SequencePair

from nats.key_value.as_of import StreamSnapshot


@dataclass(slots=True)
class StoredMessage:
    """One message occupying a fixed stream sequence."""

    sequence: int
    subject: str
    data: bytes = b""
    headers: Headers | None = None
    time: datetime = field(default_factory=lambda: datetime.now(UTC))


class InMemoryMessageSource:
    """An :class:`~nats.key_value.as_of.AsOfMessageSource` over a local list.

    The stored messages must be sorted by sequence. Sequences below
    ``first_sequence`` model history that was already cleaned by the stream;
    they are simply not present in the retained message list.
    """

    def __init__(
        self,
        messages: list[StoredMessage],
        *,
        first_sequence: int = 1,
        snapshot_hook: Callable[[StreamSnapshot], Awaitable[None]] | None = None,
    ) -> None:
        self._messages = messages
        self._first_sequence = first_sequence
        self._snapshot_hook = snapshot_hook
        self._subjects: list[str] | None = None
        self._snapshot: StreamSnapshot | None = None
        self._opened = False

    @property
    def stored_messages(self) -> list[StoredMessage]:
        """The retained messages; tests may append a late arrival in place."""
        return self._messages

    async def snapshot(self) -> StreamSnapshot:
        snapshot = StreamSnapshot(
            first_sequence=self._first_sequence,
            last_sequence=self._messages[-1].sequence if self._messages else self._first_sequence - 1,
        )
        self._snapshot = snapshot
        if self._snapshot_hook is not None:
            await self._snapshot_hook(snapshot)
        return snapshot

    async def open(self, subjects: list[str], snapshot: StreamSnapshot) -> None:
        if self._opened:
            raise RuntimeError("InMemoryMessageSource is already open")
        self._opened = True
        self._subjects = subjects

    async def messages_iter(self) -> AsyncIterator[Message]:
        if not self._opened or self._subjects is None or self._snapshot is None:
            raise RuntimeError("InMemoryMessageSource must be opened before iterating")

        allowed = set(self._subjects)
        # Only messages already retained at snapshot time are deliverable. A late
        # arrival appended after the snapshot is outside the query's view.
        visible_end = self._snapshot.last_sequence
        for stored in self._messages:
            if stored.sequence > visible_end:
                break
            if stored.subject not in allowed:
                continue
            yield self._to_message(stored)

    # Match the AsOfMessageSource protocol name.
    def messages(self) -> AsyncIterator[Message]:
        return self.messages_iter()

    async def close(self) -> None:
        self._opened = False
        self._subjects = None

    @staticmethod
    def _to_message(stored: StoredMessage) -> Message:
        return Message(
            data=stored.data,
            subject=stored.subject,
            reply=None,
            headers=stored.headers,
            metadata=Metadata(
                sequence=SequencePair(consumer=stored.sequence, stream=stored.sequence),
                num_delivered=1,
                num_pending=0,
                timestamp=stored.time,
                stream="KV_TEST",
                consumer="test",
            ),
        )


__all__ = ["InMemoryMessageSource", "StoredMessage"]
