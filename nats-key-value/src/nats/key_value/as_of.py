"""Point-in-time (as-of revision), read-only lookups for Key-Value buckets.

``KeyValue.get`` resolves a key to its *current* value. The helpers here answer
a different question: which single stored record covered a key **as of a fixed
stream revision**, where that revision is an inclusive upper bound?

Only records with ``revision <= bound`` participate, so a value published after
the bound can never fill in a missing answer. One ordered, read-only scan is
shared by every key in the batch, giving all answers a single consistent view
even while the live stream keeps receiving later messages during the query.

Per-key outcomes are kept distinct:

* ``AsOfStatus.VALUE``   - a PUT record covered the key; the entry is returned.
* ``AsOfStatus.DELETED`` / ``AsOfStatus.PURGED`` - a tombstone covered the key.
* ``AsOfStatus.ABSENT``  - no record exists at or before the bound and the full
  history from sequence 1 is visible, so the key genuinely never appeared.
* ``AsOfStatus.UNKNOWN`` - no record exists at or before the bound, but older
  records have been cleaned (or the bound precedes the visible range), so
  absence cannot be proven from the visible window.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from nats.jetstream.consumer import OrderedConsumerConfig
from nats.jetstream.message import Message

if TYPE_CHECKING:
    from nats.jetstream import JetStream

    from nats.key_value import KeyValueEntry


class AsOfStatus(Enum):
    """Outcome of an as-of lookup for a single key."""

    VALUE = "value"
    """A PUT record covered the key at the bound."""

    DELETED = "deleted"
    """A delete tombstone covered the key at the bound."""

    PURGED = "purged"
    """A purge tombstone covered the key at the bound."""

    ABSENT = "absent"
    """No record covered the key, and the complete history is visible."""

    UNKNOWN = "unknown"
    """No record covered the key, but cleaned history makes absence unprovable."""


@dataclass(frozen=True, slots=True)
class HistoryRange:
    """The stream-sequence window an as-of read was able to observe."""

    first_sequence: int
    """First sequence still retained in the stream at query time."""

    last_sequence: int
    """Last sequence retained in the stream at query time."""

    bound: int
    """Inclusive upper bound applied while scanning (capped at the retained end)."""

    @property
    def truncated(self) -> bool:
        """True when records below ``first_sequence`` have been cleaned away."""
        return self.first_sequence > 1

    @property
    def empty(self) -> bool:
        """True when the stream held no retained records at query time."""
        return self.last_sequence < self.first_sequence


@dataclass(frozen=True, slots=True)
class AsOfQuery:
    """One as-of lookup. Repeating a key creates a separate, independent query."""

    key: str
    """The key to resolve."""

    revision: int | None = None
    """Optional per-query inclusive upper bound; defaults to the stream's end."""


@dataclass(frozen=True, slots=True)
class KeyValueAsOfResult:
    """Answer for one :class:`AsOfQuery`.

    ``entry`` is set only for the ``VALUE`` status. ``covering_revision`` is set
    whenever a real stored record covered the key (including tombstones) and
    identifies which record actually wins at the bound. It is ``None`` for
    ``ABSENT``/``UNKNOWN``, where no covering record is visible.
    """

    key: str
    status: AsOfStatus
    bound: int
    entry: KeyValueEntry | None
    covering_revision: int | None
    note: str
    range: HistoryRange


@dataclass(frozen=True, slots=True)
class AsOfBatchResult:
    """All answers for an as-of batch plus the shared visible range."""

    results: list[KeyValueAsOfResult]
    range: HistoryRange


@dataclass(frozen=True, slots=True)
class StreamSnapshot:
    """The retained stream window captured before scanning."""

    first_sequence: int
    last_sequence: int


class AsOfMessageSource(Protocol):
    """A read-only, sequence-ordered source of stored KV messages.

    Implemented over a JetStream ordered consumer by
    :class:`_OrderedConsumerSource` and, for deterministic tests without a
    server, by :class:`nats.key_value.testing.InMemoryMessageSource`.
    """

    async def snapshot(self) -> StreamSnapshot:
        """Capture the retained stream window before any messages are read."""
        ...

    async def open(self, subjects: list[str], snapshot: StreamSnapshot) -> None:
        """Start a read-only delivery restricted to ``subjects``."""
        ...

    def messages(self) -> AsyncIterator[Message]:
        """Return the in-order message iterator opened by :meth:`open`."""
        ...

    async def close(self) -> None:
        """Release any underlying consumer or iterator."""
        ...


class _OrderedConsumerSource:
    """Message source backed by a read-only JetStream ordered consumer."""

    def __init__(self, js: JetStream, stream_name: str) -> None:
        self._js = js
        self._stream_name = stream_name
        self._consumer = None
        self._messages: AsyncIterator[Message] | None = None

    async def snapshot(self) -> StreamSnapshot:
        info = await self._js.get_stream_info(self._stream_name)
        state = info.state
        return StreamSnapshot(
            first_sequence=state.first_sequence,
            last_sequence=state.last_sequence,
        )

    async def open(self, subjects: list[str], snapshot: StreamSnapshot) -> None:
        config = OrderedConsumerConfig(
            filter_subjects=subjects,
            deliver_policy="all",
        )
        consumer = await self._js.ordered_consumer(self._stream_name, config)
        batch = await consumer.messages()
        self._consumer = consumer
        self._messages = batch.__aiter__()

    def messages(self) -> AsyncIterator[Message]:
        if self._messages is None:
            raise RuntimeError("message source has not been opened")
        return self._messages

    async def close(self) -> None:
        if self._consumer is not None:
            await self._consumer.close()
        self._consumer = None
        self._messages = None


async def run_as_of(
    source: AsOfMessageSource,
    *,
    prefix: str,
    bucket: str,
    queries: list[AsOfQuery],
) -> AsOfBatchResult:
    """Resolve every query against one shared, revision-bounded read-only scan.

    The scan never reads past the largest requested bound, so messages stored
    after the bound cannot influence any answer.
    """
    from nats.key_value import _key_valid, _op_from_headers
    from nats.key_value import KeyValueEntry, KeyValueOp
    from nats.key_value.errors import InvalidKeyError

    if not queries:
        raise ValueError("at least one key is required for an as-of read")

    normalized: list[AsOfQuery] = []
    for query in queries:
        if not _key_valid(query.key):
            raise InvalidKeyError(query.key)
        if query.revision is not None and query.revision < 1:
            raise ValueError("revision bound must be a positive stream sequence")
        normalized.append(query)

    # The snapshot fixes the visible window. Later arrivals are ignored even if
    # the stream keeps growing while the scan runs.
    snapshot = await source.snapshot()

    requested_bound = max(
        query.revision if query.revision is not None else snapshot.last_sequence for query in normalized
    )
    bound = min(requested_bound, snapshot.last_sequence)

    history = HistoryRange(
        first_sequence=snapshot.first_sequence,
        last_sequence=snapshot.last_sequence,
        bound=bound,
    )

    subject_set = {f"{prefix}{query.key}" for query in normalized}
    subjects = sorted(subject_set)

    seen: dict[str, list[Message]] = {subject: [] for subject in subject_set}
    if not history.empty:
        await source.open(subjects, snapshot)
        try:
            async for msg in source.messages():
                seq = msg.metadata.sequence.stream
                if seq > bound:
                    break
                subject = msg.subject
                if subject in seen:
                    seen[subject].append(msg)
        finally:
            await source.close()

    results: list[KeyValueAsOfResult] = []
    for query in normalized:
        subject = f"{prefix}{query.key}"
        effective_bound = min(
            query.revision if query.revision is not None else snapshot.last_sequence,
            snapshot.last_sequence,
        )

        covering: Message | None = None
        for msg in reversed(seen[subject]):
            if msg.metadata.sequence.stream <= effective_bound:
                covering = msg
                break

        if covering is None:
            results.append(
                _missing_result(
                    query.key,
                    effective_bound,
                    snapshot,
                    history,
                )
            )
            continue

        operation = _op_from_headers(covering.headers)
        revision = covering.metadata.sequence.stream
        entry = KeyValueEntry(
            bucket=bucket,
            key=query.key,
            value=covering.data,
            revision=revision,
            created=covering.metadata.timestamp,
            delta=0,
            operation=operation,
        )

        if operation == KeyValueOp.PUT:
            status = AsOfStatus.VALUE
            note = f"covered by {bucket}/{query.key} revision {revision} (PUT)"
            results.append(
                KeyValueAsOfResult(
                    key=query.key,
                    status=status,
                    bound=effective_bound,
                    entry=entry,
                    covering_revision=revision,
                    note=note,
                    range=history,
                )
            )
        else:
            status = AsOfStatus.DELETED if operation == KeyValueOp.DELETE else AsOfStatus.PURGED
            note = f"covered by {bucket}/{query.key} revision {revision} tombstone ({status.value})"
            results.append(
                KeyValueAsOfResult(
                    key=query.key,
                    status=status,
                    bound=effective_bound,
                    entry=None,
                    covering_revision=revision,
                    note=note,
                    range=history,
                )
            )

    return AsOfBatchResult(results=results, range=history)


def _missing_result(
    key: str,
    effective_bound: int,
    snapshot: StreamSnapshot,
    history: HistoryRange,
) -> KeyValueAsOfResult:
    """Build an ABSENT or UNKNOWN result when no covering record is visible."""
    if history.empty:
        status = AsOfStatus.UNKNOWN
        note = (
            f"no retained records were visible at query time "
            f"(first sequence {snapshot.first_sequence}); cannot determine whether {key} existed"
        )
    elif effective_bound < snapshot.first_sequence:
        status = AsOfStatus.UNKNOWN
        note = (
            f"bound {effective_bound} precedes the visible history starting at "
            f"{snapshot.first_sequence}; cannot determine whether {key} existed"
        )
    elif snapshot.first_sequence == 1:
        status = AsOfStatus.ABSENT
        note = f"no record at or before revision {effective_bound}; full history is visible, {key} never appeared"
    else:
        status = AsOfStatus.UNKNOWN
        note = (
            f"no visible record at or before revision {effective_bound}; records before "
            f"{snapshot.first_sequence} were cleaned, absence of {key} cannot be proven"
        )

    return KeyValueAsOfResult(
        key=key,
        status=status,
        bound=effective_bound,
        entry=None,
        covering_revision=None,
        note=note,
        range=history,
    )


__all__ = [
    "AsOfBatchResult",
    "AsOfMessageSource",
    "AsOfQuery",
    "AsOfStatus",
    "HistoryRange",
    "KeyValueAsOfResult",
    "StreamSnapshot",
    "run_as_of",
]
