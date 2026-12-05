"""Per-stream deduplication and byte-budget ledger for 103 Early Hints."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum

DUPLICATE_REPRESENTATION = "duplicate_representation"
BUDGET_EXCEEDED = "early_hint_budget_exceeded"
DELIVERY_UNCONFIRMED = "early_hint_delivery_unconfirmed"


class HintStatus(str, Enum):
    ADMITTED = "admitted"
    SENT = "sent"
    DUPLICATE = "duplicate"
    BUDGET_EXCEEDED = "budget_exceeded"
    DELIVERY_FAILED = "delivery_failed"


@dataclass(frozen=True)
class LinkRepresentation:
    """A parsed ``Link`` header value and its dedup identity."""

    raw: bytes
    target: bytes
    parameters: tuple[tuple[bytes, bytes], ...]
    identity: bytes
    key: tuple[bytes, tuple[tuple[bytes, bytes], ...]]
    size: int


@dataclass
class HintRecord:
    """The ledger entry for a single Link submitted by the application."""

    sequence: int
    round: int
    raw: bytes
    identity: bytes
    size: int
    status: HintStatus
    reason: str | None = None
    detail: str | None = None


@dataclass
class HintBatch:
    """The links accepted from one ``http.response.early_hint`` message."""

    round: int
    accepted: list[tuple[LinkRepresentation, HintRecord]] = field(default_factory=list)

    @property
    def links(self) -> list[LinkRepresentation]:
        return [representation for representation, _record in self.accepted]

    @property
    def records(self) -> list[HintRecord]:
        return [record for _representation, record in self.accepted]


def _split_parameters(remainder: bytes) -> list[bytes]:
    """Split the parameter portion of a Link value on top-level ``;``."""
    segments: list[bytes] = []
    start = 0
    in_quotes = False
    escaped = False
    for index, char in enumerate(remainder):
        if in_quotes:
            if escaped:
                escaped = False
            elif char == 0x5C:  # backslash, introduces a quoted pair
                escaped = True
            elif char == 0x22:  # double quote
                in_quotes = False
        elif char == 0x22:  # double quote starts a quoted string
            in_quotes = True
        elif char == 0x3B:  # semicolon separates parameters
            segments.append(remainder[start:index])
            start = index + 1
    segments.append(remainder[start:])
    return segments


def _unquote_quoted(value: bytes) -> bytes:
    result = bytearray()
    escaped = False
    for char in value:
        if escaped:
            result.append(char)
            escaped = False
        elif char == 0x5C:
            escaped = True
        else:
            result.append(char)
    if escaped:
        result.append(0x5C)
    return bytes(result)


def _parse_parameter(segment: bytes) -> tuple[bytes, bytes]:
    segment = segment.strip(b" \t")
    if not segment:
        return b"", b""
    name, separator, value = segment.partition(b"=")
    name = name.strip(b" \t").lower()
    if not separator:
        return name, b""
    value = value.strip(b" \t")
    if len(value) >= 2 and value[:1] == b'"' and value[-1:] == b'"':
        value = _unquote_quoted(value[1:-1])
    return name, value


def parse_link_representation(value: bytes) -> LinkRepresentation:
    """Parse a Link header value.

    Two values share an identity when they carry the same target reference
    and the same link parameters regardless of parameter order or quoted /
    unquoted value spelling. Parameter names are compared case insensitively
    while parameter values (including ``media`` and ``as``) keep their
    meaning, so a ``media=print`` variant is never merged with the
    ``media=all`` or no-media representation.
    """
    raw = bytes(value).strip()
    if raw[:1] != b"<":
        identity = b"raw:" + raw.lower()
        return LinkRepresentation(
            raw=raw,
            target=raw,
            parameters=(),
            identity=identity,
            key=(raw, ()),
            size=len(raw),
        )

    closing = raw.find(b">", 1)
    if closing == -1:
        target = raw[1:]
        remainder = b""
    else:
        target = raw[1:closing]
        remainder = raw[closing + 1 :]

    parameters: list[tuple[bytes, bytes]] = []
    for segment in _split_parameters(remainder):
        name, param_value = _parse_parameter(segment)
        if name:
            parameters.append((name, param_value))
    canonical_parameters = tuple(sorted(parameters, key=lambda item: (item[0], item[1])))

    identity = b"<" + target + b">"
    if canonical_parameters:
        identity += b";" + b";".join(
            name + b"=" + param_value for name, param_value in canonical_parameters
        )

    return LinkRepresentation(
        raw=raw,
        target=target,
        parameters=canonical_parameters,
        identity=identity,
        key=(target, canonical_parameters),
        size=len(raw),
    )


class EarlyHintLedger:
    """A finite, per-stream send ledger for HTTP Early Hints.

    The ledger decides which submitted Link representations are emitted on
    the wire. Equivalent representations (same target, relation and
    variants, only parameter order differing) are recorded once. A cumulative
    encoded-byte budget bounds the hints confirmed as sent for the stream.
    Links that are duplicates or that exceed the budget keep an auditable
    record with a stable reason. A block is only charged as sent after the
    transport send coroutine completes successfully; a failed delivery is
    never recorded as sent and does not consume budget.
    """

    def __init__(self, *, merge: bool = True, max_bytes: int | None = 256) -> None:
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("max_bytes must be a non-negative integer or None")
        self.merge = merge
        self.max_bytes = max_bytes
        self.round = 0
        self.records: list[HintRecord] = []
        self.sent: dict[tuple[bytes, tuple[tuple[bytes, bytes], ...]], HintRecord] = {}
        self.used_bytes = 0
        self._sequence = 0

    @property
    def passthrough(self) -> bool:
        """True when both optional controls are disabled (old contract)."""
        return not self.merge and self.max_bytes is None

    def submit(self, links: Iterable[bytes]) -> HintBatch:
        """Plan the 103 block for one application early-hint message."""
        self.round += 1
        batch = HintBatch(round=self.round)
        batch_reserved = 0
        admitted_identities: set[tuple[bytes, tuple[tuple[bytes, bytes], ...]]] = set()

        for link in links:
            representation = parse_link_representation(bytes(link))
            self._sequence += 1
            sequence = self._sequence

            if self.merge and representation.key in self.sent:
                self.records.append(
                    HintRecord(
                        sequence=sequence,
                        round=self.round,
                        raw=representation.raw,
                        identity=representation.identity,
                        size=representation.size,
                        status=HintStatus.DUPLICATE,
                        reason=DUPLICATE_REPRESENTATION,
                        detail=(
                            "An equivalent Link hint with the same target, relation and "
                            "parameters was already confirmed as sent on this stream."
                        ),
                    )
                )
                continue

            if self.merge and representation.key in admitted_identities:
                self.records.append(
                    HintRecord(
                        sequence=sequence,
                        round=self.round,
                        raw=representation.raw,
                        identity=representation.identity,
                        size=representation.size,
                        status=HintStatus.DUPLICATE,
                        reason=DUPLICATE_REPRESENTATION,
                        detail="An equivalent Link hint is already included in this 103 block.",
                    )
                )
                continue

            if (
                self.max_bytes is not None
                and self.used_bytes + batch_reserved + representation.size > self.max_bytes
            ):
                remaining = max(0, self.max_bytes - self.used_bytes - batch_reserved)
                self.records.append(
                    HintRecord(
                        sequence=sequence,
                        round=self.round,
                        raw=representation.raw,
                        identity=representation.identity,
                        size=representation.size,
                        status=HintStatus.BUDGET_EXCEEDED,
                        reason=BUDGET_EXCEEDED,
                        detail=(
                            f"Link hint is {representation.size} encoded bytes but only "
                            f"{remaining} byte(s) remain of the {self.max_bytes} byte "
                            "per-stream early-hint budget."
                        ),
                    )
                )
                continue

            record = HintRecord(
                sequence=sequence,
                round=self.round,
                raw=representation.raw,
                identity=representation.identity,
                size=representation.size,
                status=HintStatus.ADMITTED,
            )
            self.records.append(record)
            batch.accepted.append((representation, record))
            admitted_identities.add(representation.key)
            batch_reserved += representation.size

        return batch

    def confirm(self, batch: HintBatch) -> None:
        """Mark a successfully delivered block as sent and charge its bytes."""
        for representation, record in batch.accepted:
            record.status = HintStatus.SENT
            record.reason = None
            record.detail = None
            self.sent[representation.key] = record
            self.used_bytes += representation.size

    def mark_delivery_failed(
        self, batch: HintBatch, error: BaseException | None = None
    ) -> None:
        """Record that a block was not confirmed by the transport.

        The affected links stay out of ``sent`` and their bytes are not
        charged, so a later submission may still issue the same hint.
        """
        detail = "The 103 hint block was not confirmed by the transport."
        if error is not None:
            detail = f"{detail} ({type(error).__name__}: {error})"
        for _representation, record in batch.accepted:
            record.status = HintStatus.DELIVERY_FAILED
            record.reason = DELIVERY_UNCONFIRMED
            record.detail = detail

    @property
    def sent_records(self) -> list[HintRecord]:
        return [record for record in self.records if record.status is HintStatus.SENT]

    @property
    def duplicate_records(self) -> list[HintRecord]:
        return [record for record in self.records if record.status is HintStatus.DUPLICATE]

    @property
    def rejected_records(self) -> list[HintRecord]:
        return [record for record in self.records if record.status is HintStatus.BUDGET_EXCEEDED]

    @property
    def failed_records(self) -> list[HintRecord]:
        return [record for record in self.records if record.status is HintStatus.DELIVERY_FAILED]

    def reason_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in self.records:
            if record.reason is not None:
                counts[record.reason] = counts.get(record.reason, 0) + 1
        return counts
