"""Measurement-only firmware write audit and local replay.

A final memory value and a static symbol table answer only where a value is
expected to live.  They cannot distinguish a write that reached a device and
was acknowledged from an allowed device failure that left storage unchanged.

This module records explicit write attempts, terminal confirmations or
failures, memory readings, run identity, and per-round counters.  The journal
is append-oriented and compact enough for the default one-mebibyte budget.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple, Protocol

from .elffile import ELFFile

SCHEMA_VERSION = 1
DEFAULT_MAX_JOURNAL_BYTES = 1024 * 1024
JOURNAL_MAGIC = b"FWDIAG01"

OUTCOME_CONFIRMED = "confirmed"
OUTCOME_FAILED = "failed"
OUTCOME_UNCONFIRMED = "unconfirmed"

OBSERVATION_COMPLETE = "complete"
OBSERVATION_PARTIAL = "partial"

RECORD_ATTEMPT = "attempt"
RECORD_CONFIRMATION = "confirmation"
RECORD_MEMORY_READ = "memory_read"
RECORD_WRITE_EVENT = "write_event"

_OUTCOME_CODES = {
    OUTCOME_CONFIRMED: 1,
    OUTCOME_FAILED: 2,
    OUTCOME_UNCONFIRMED: 3,
}
_CODE_OUTCOMES = {code: outcome for outcome, code in _OUTCOME_CODES.items()}

_FLAG_HAS_BEFORE = 1
_FLAG_HAS_PC = 2
_FLAG_HAS_AFTER = 1
_EVENT_FLAG_HAS_BEFORE = 1
_EVENT_FLAG_HAS_AFTER = 2


class WriteAuditError(Exception):
    """Base class for write-audit construction and replay errors."""


class ObservationBudgetExceeded(WriteAuditError):
    """The immutable journal header itself exceeds the record-space budget."""


class DeviceWriteError(Exception):
    """A device rejected a write through an explicitly allowed failure."""

    def __init__(
        self,
        code: str,
        message: str = "device write failed",
        *,
        allowed: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.allowed = allowed


@dataclass(frozen=True)
class MemoryReading:
    """One observed memory value at an address."""

    address: int
    value: int
    width: int = 4
    sequence: int = 0
    source: str = "local-memory"

    def to_dict(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "address_hex": f"0x{self.address:x}",
            "value": self.value,
            "value_hex": f"0x{self.value:x}",
            "width": self.width,
            "sequence": self.sequence,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MemoryReading:
        return cls(
            address=int(data["address"]),
            value=int(data["value"]),
            width=int(data.get("width", 4)),
            sequence=int(data.get("sequence", 0)),
            source=str(data.get("source", "local-memory")),
        )


@dataclass(frozen=True)
class AddressLayout:
    """Immutable address and storage-layout evidence from an ELF report."""

    address: int
    name: str | None = None
    size: int | None = None
    section_name: str | None = None
    section_address: int | None = None
    section_offset: int | None = None
    offset_in_section: int | None = None
    file_offset: int | None = None
    section_type: str | None = None
    section_flags: int | None = None
    segment_type: str | None = None
    segment_vaddr: int | None = None
    segment_offset: int | None = None
    segment_filesz: int | None = None
    segment_memsz: int | None = None
    address_kind: str = "ordinary"
    source: str = "elf-symbol-table"

    def to_dict(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "address_hex": f"0x{self.address:x}",
            "name": self.name,
            "size": self.size,
            "section_name": self.section_name,
            "section_address": self.section_address,
            "section_address_hex": (
                None if self.section_address is None else f"0x{self.section_address:x}"
            ),
            "section_offset": self.section_offset,
            "offset_in_section": self.offset_in_section,
            "file_offset": self.file_offset,
            "section_type": self.section_type,
            "section_flags": self.section_flags,
            "segment_type": self.segment_type,
            "segment_vaddr": self.segment_vaddr,
            "segment_offset": self.segment_offset,
            "segment_filesz": self.segment_filesz,
            "segment_memsz": self.segment_memsz,
            "address_kind": self.address_kind,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AddressLayout:
        fields = {
            key: data[key]
            for key in cls.__dataclass_fields__  # type: ignore[attr-defined]
            if key in data
        }
        for integer_field in (
            "address",
            "size",
            "section_address",
            "section_offset",
            "offset_in_section",
            "file_offset",
            "section_flags",
            "segment_vaddr",
            "segment_offset",
            "segment_filesz",
            "segment_memsz",
        ):
            if fields.get(integer_field) is not None:
                fields[integer_field] = int(fields[integer_field])
        return cls(**fields)

    def identity_key(self) -> tuple[Any, ...]:
        return (
            self.address,
            self.name,
            self.size,
            self.section_name,
            self.section_address,
            self.section_offset,
            self.offset_in_section,
            self.file_offset,
            self.section_type,
            self.segment_type,
            self.segment_vaddr,
            self.segment_offset,
            self.segment_filesz,
            self.segment_memsz,
        )


@dataclass(frozen=True)
class RunIdentity:
    """Checkable identity for one local measurement run."""

    run_id: str
    run_uuid: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    firmware_path: str | None = None
    firmware_sha256: str | None = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "run_uuid": self.run_uuid,
            "started_at": self.started_at,
            "firmware_path": self.firmware_path,
            "firmware_sha256": self.firmware_sha256,
            "schema_version": self.schema_version,
            "fingerprint": self.fingerprint(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunIdentity:
        return cls(
            run_id=str(data["run_id"]),
            run_uuid=str(data.get("run_uuid", uuid.uuid4().hex)),
            started_at=str(data.get("started_at", "")),
            firmware_path=data.get("firmware_path"),
            firmware_sha256=data.get("firmware_sha256"),
            schema_version=int(data.get("schema_version", SCHEMA_VERSION)),
        )

    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "run_id": self.run_id,
                "run_uuid": self.run_uuid,
                "started_at": self.started_at,
                "firmware_path": self.firmware_path,
                "firmware_sha256": self.firmware_sha256,
                "schema_version": self.schema_version,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class AttemptRecord:
    """An actual write attempt, recorded before its terminal result."""

    sequence: int
    run_id: str
    round_id: str
    attempt_id: str
    write_key: str
    address: int
    requested_value: int
    width: int = 4
    symbol: str | None = None
    retry_index: int = 0
    retry_of: str | None = None
    before: MemoryReading | None = None
    firmware_pc: int | None = None
    timestamp_ns: int = 0
    kind: str = RECORD_ATTEMPT

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "sequence": self.sequence,
            "run_id": self.run_id,
            "round_id": self.round_id,
            "attempt_id": self.attempt_id,
            "write_key": self.write_key,
            "address": self.address,
            "address_hex": f"0x{self.address:x}",
            "requested_value": self.requested_value,
            "requested_value_hex": f"0x{self.requested_value:x}",
            "width": self.width,
            "symbol": self.symbol,
            "retry_index": self.retry_index,
            "retry_of": self.retry_of,
            "before": self.before.to_dict() if self.before else None,
            "firmware_pc": self.firmware_pc,
            "timestamp_ns": self.timestamp_ns,
        }


@dataclass(frozen=True)
class ConfirmationRecord:
    """Terminal device result for one attempt."""

    sequence: int
    run_id: str
    round_id: str
    attempt_id: str
    outcome: str
    acknowledged: bool
    timestamp_ns: int = 0
    after: MemoryReading | None = None
    error_code: str | None = None
    error_message: str | None = None
    allowed_failure: bool = False
    ack_id: str | None = None
    observation_complete: bool = True
    kind: str = RECORD_CONFIRMATION

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "sequence": self.sequence,
            "run_id": self.run_id,
            "round_id": self.round_id,
            "attempt_id": self.attempt_id,
            "outcome": self.outcome,
            "acknowledged": self.acknowledged,
            "after": self.after.to_dict() if self.after else None,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "allowed_failure": self.allowed_failure,
            "ack_id": self.ack_id,
            "observation_complete": self.observation_complete,
            "timestamp_ns": self.timestamp_ns,
        }


@dataclass(frozen=True)
class MemoryReadRecord:
    """A standalone memory observation that may exist without a write result."""

    sequence: int
    run_id: str
    round_id: str
    reading: MemoryReading
    phase: str = "sample"
    timestamp_ns: int = 0
    kind: str = RECORD_MEMORY_READ

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "sequence": self.sequence,
            "run_id": self.run_id,
            "round_id": self.round_id,
            "phase": self.phase,
            "reading": self.reading.to_dict(),
            "timestamp_ns": self.timestamp_ns,
        }


@dataclass(frozen=True)
class WriteEventRecord:
    """Compact single-record evidence for one write attempt and its result."""

    sequence: int
    run_id: str
    round_id: str
    attempt_id: str
    write_key: str
    address: int
    requested_value: int
    outcome: str
    acknowledged: bool
    timestamp_ns: int = 0
    width: int = 4
    symbol: str | None = None
    retry_index: int = 0
    retry_of: str | None = None
    before_value: int | None = None
    after_value: int | None = None
    allowed_failure: bool = False
    error_code: str | None = None
    ack_id: str | None = None
    observation_complete: bool = True
    kind: str = RECORD_WRITE_EVENT

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "sequence": self.sequence,
            "run_id": self.run_id,
            "round_id": self.round_id,
            "attempt_id": self.attempt_id,
            "write_key": self.write_key,
            "address": self.address,
            "address_hex": f"0x{self.address:x}",
            "requested_value": self.requested_value,
            "requested_value_hex": f"0x{self.requested_value:x}",
            "outcome": self.outcome,
            "acknowledged": self.acknowledged,
            "width": self.width,
            "symbol": self.symbol,
            "retry_index": self.retry_index,
            "retry_of": self.retry_of,
            "before_value": self.before_value,
            "before_value_hex": (
                None if self.before_value is None else f"0x{self.before_value:x}"
            ),
            "after_value": self.after_value,
            "after_value_hex": (
                None if self.after_value is None else f"0x{self.after_value:x}"
            ),
            "allowed_failure": self.allowed_failure,
            "error_code": self.error_code,
            "ack_id": self.ack_id,
            "observation_complete": self.observation_complete,
            "timestamp_ns": self.timestamp_ns,
        }


ObservationRecord = (
    AttemptRecord | ConfirmationRecord | MemoryReadRecord | WriteEventRecord
)


class CompactWriteEvent(NamedTuple):
    """Lightweight event carrier used on the measured replay hot path."""

    sequence: int
    run_id: str
    round_id: str
    attempt_id: str
    write_key: str
    address: int
    requested_value: int
    outcome: str
    acknowledged: bool
    timestamp_ns: int
    width: int = 4
    symbol: str | None = None
    retry_index: int = 0
    retry_of: str | None = None
    before_value: int | None = None
    after_value: int | None = None
    allowed_failure: bool = False
    error_code: str | None = None
    ack_id: str | None = None
    observation_complete: bool = True
    kind: str = RECORD_WRITE_EVENT


@dataclass(frozen=True)
class DeviceAck:
    """Successful device confirmation for a write."""

    ack_id: str
    address: int
    value: int
    width: int = 4
    sequence: int | None = None


class WriteDevice(Protocol):
    def read(self, address: int, width: int = 4) -> int: ...

    def write(self, address: int, value: int, width: int = 4) -> DeviceAck: ...


FailurePolicy = Callable[[int, int, int], str | None]


def sequence_failure_policy(codes: Iterable[str | None]) -> FailurePolicy:
    """Return a policy that fails the first calls with the supplied codes."""

    scheduled = list(codes)

    def policy(call_index: int, address: int, value: int) -> str | None:
        del address, value
        return scheduled[call_index] if call_index < len(scheduled) else None

    return policy


class MemoryDevice:
    """Small local device/memory model used by measurements and replay tests."""

    def __init__(
        self,
        address: int = 0x40,
        initial_value: int = 0,
        width: int = 4,
        *,
        failure_policy: FailurePolicy | None = None,
        ack_prefix: str = "ACK",
    ) -> None:
        self.address = address
        self.width = width
        self.failure_policy = failure_policy
        self.ack_prefix = ack_prefix
        self._values: dict[int, int] = {address: self._mask(initial_value, width)}
        self.write_count = 0
        self.read_count = 0
        self.ack_count = 0

    @staticmethod
    def _mask(value: int, width: int) -> int:
        return int(value) & ((1 << (8 * width)) - 1)

    def read(self, address: int | None = None, width: int | None = 4) -> int:
        self.read_count += 1
        target = self.address if address is None else int(address)
        read_width = self.width if width is None else int(width)
        return self._mask(self._values.get(target, 0), read_width)

    def write(
        self,
        address: int | None = None,
        value: int = 0,
        width: int | None = None,
    ) -> DeviceAck:
        target = self.address if address is None else int(address)
        write_width = self.width if width is None else int(width or self.width)
        self.write_count += 1
        call_index = self.write_count - 1

        if self.failure_policy is not None:
            error_code = self.failure_policy(call_index, target, int(value))
            if error_code is not None:
                raise DeviceWriteError(
                    str(error_code),
                    f"Allowed device failure at 0x{target:x}: {error_code}",
                    allowed=True,
                )

        stored = self._mask(value, write_width)
        self._values[target] = stored
        self.ack_count += 1
        return DeviceAck(
            ack_id=f"{self.ack_prefix}-{self.ack_count:06d}",
            address=target,
            value=stored,
            width=write_width,
            sequence=self.ack_count,
        )


@dataclass
class CountSummary:
    """Cumulative counts; append-only records never revise these by deletion."""

    attempts: int = 0
    confirmed: int = 0
    failed: int = 0
    unconfirmed: int = 0
    allowed_failures: int = 0
    retries: int = 0
    failed_retries: int = 0
    successful_retries: int = 0
    recovered_write_chains: int = 0
    memory_reads: int = 0
    dropped_records: int = 0

    def to_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class AttemptObservation:
    """An attempt paired with its terminal confirmation, if observed."""

    attempt: AttemptRecord
    confirmation: ConfirmationRecord | None

    @property
    def outcome(self) -> str:
        if self.confirmation is None:
            return OUTCOME_UNCONFIRMED
        return self.confirmation.outcome

    @property
    def confirmed(self) -> bool | None:
        if self.confirmation is None:
            return None
        return self.confirmation.acknowledged and self.confirmation.outcome == OUTCOME_CONFIRMED

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.attempt.to_dict(),
            "confirmation": self.confirmation.to_dict() if self.confirmation else None,
            "outcome": self.outcome,
            "confirmed": self.confirmed,
        }


@dataclass
class RoundReport:
    """Independent counts and evidence for one round."""

    round_id: str
    counts: CountSummary
    attempts: list[AttemptObservation]
    readings: list[MemoryReadRecord]
    final_reading: MemoryReading | None
    complete: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "round_id": self.round_id,
            "complete": self.complete,
            "counts": self.counts.to_dict(),
            "final_reading": self.final_reading.to_dict() if self.final_reading else None,
            "readings": [reading.to_dict() for reading in self.readings],
            "attempts": [observation.to_dict() for observation in self.attempts],
        }


@dataclass
class RunReport:
    """Diagnostic report for one verifiable run identity."""

    identity: RunIdentity
    layout: AddressLayout | None
    rounds: dict[str, RoundReport]
    counts: CountSummary
    observation_complete: bool
    truncated: bool = False
    dropped_records: int = 0
    journal_bytes: int = 0

    @property
    def status(self) -> str:
        if not self.rounds or self.counts.attempts == 0:
            return OBSERVATION_PARTIAL
        if not self.observation_complete:
            return OUTCOME_UNCONFIRMED
        if self.counts.confirmed and self.counts.failed:
            return "mixed"
        if self.counts.confirmed:
            return OUTCOME_CONFIRMED
        if self.counts.failed:
            return OUTCOME_FAILED
        return OBSERVATION_PARTIAL

    def round(self, round_id: str) -> RoundReport:
        return self.rounds[round_id]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "identity": self.identity.to_dict(),
            "layout": self.layout.to_dict() if self.layout else None,
            "observation_complete": self.observation_complete,
            "status": self.status,
            "truncated": self.truncated,
            "dropped_records": self.dropped_records,
            "journal_bytes": self.journal_bytes,
            "counts": self.counts.to_dict(),
            "rounds": {
                round_id: round_report.to_dict()
                for round_id, round_report in self.rounds.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunReport:
        identity = RunIdentity.from_dict(data["identity"])
        layout = AddressLayout.from_dict(data["layout"]) if data.get("layout") else None
        rounds: dict[str, RoundReport] = {}
        for round_id, round_data in data.get("rounds", {}).items():
            counts = CountSummary(**{
                key: int(value)
                for key, value in round_data.get("counts", {}).items()
                if key in CountSummary.__dataclass_fields__  # type: ignore[attr-defined]
            })
            readings = [
                MemoryReadRecord(
                    sequence=int(item["sequence"]),
                    run_id=identity.run_id,
                    round_id=round_id,
                    reading=MemoryReading.from_dict(item["reading"]),
                    phase=str(item.get("phase", "sample")),
                    timestamp_ns=int(item.get("timestamp_ns", 0)),
                )
                for item in round_data.get("readings", [])
            ]
            attempts: list[AttemptObservation] = []
            for item in round_data.get("attempts", []):
                attempt_data = item["attempt"]
                before = (
                    MemoryReading.from_dict(attempt_data["before"])
                    if attempt_data.get("before")
                    else None
                )
                attempt = AttemptRecord(
                    sequence=int(attempt_data["sequence"]),
                    run_id=identity.run_id,
                    round_id=round_id,
                    attempt_id=str(attempt_data["attempt_id"]),
                    write_key=str(attempt_data["write_key"]),
                    address=int(attempt_data["address"]),
                    requested_value=int(attempt_data["requested_value"]),
                    width=int(attempt_data.get("width", 4)),
                    symbol=attempt_data.get("symbol"),
                    retry_index=int(attempt_data.get("retry_index", 0)),
                    retry_of=attempt_data.get("retry_of"),
                    before=before,
                    firmware_pc=attempt_data.get("firmware_pc"),
                    timestamp_ns=int(attempt_data.get("timestamp_ns", 0)),
                )
                confirmation_data = item.get("confirmation")
                confirmation = None
                if confirmation_data:
                    after = (
                        MemoryReading.from_dict(confirmation_data["after"])
                        if confirmation_data.get("after")
                        else None
                    )
                    confirmation = ConfirmationRecord(
                        sequence=int(confirmation_data["sequence"]),
                        run_id=identity.run_id,
                        round_id=round_id,
                        attempt_id=str(confirmation_data["attempt_id"]),
                        outcome=str(confirmation_data["outcome"]),
                        acknowledged=bool(confirmation_data["acknowledged"]),
                        timestamp_ns=int(confirmation_data.get("timestamp_ns", 0)),
                        after=after,
                        error_code=confirmation_data.get("error_code"),
                        error_message=confirmation_data.get("error_message"),
                        allowed_failure=bool(
                            confirmation_data.get("allowed_failure", False)
                        ),
                        ack_id=confirmation_data.get("ack_id"),
                        observation_complete=bool(
                            confirmation_data.get("observation_complete", True)
                        ),
                    )
                attempts.append(AttemptObservation(attempt, confirmation))
            final_reading_data = round_data.get("final_reading")
            final_reading = (
                MemoryReading.from_dict(final_reading_data)
                if final_reading_data
                else (readings[-1].reading if readings else None)
            )
            rounds[round_id] = RoundReport(
                round_id=round_id,
                counts=counts,
                attempts=attempts,
                readings=readings,
                final_reading=final_reading,
                complete=bool(round_data.get("complete", False)),
            )
        overall_counts = CountSummary(**{
            key: int(value)
            for key, value in data.get("counts", {}).items()
            if key in CountSummary.__dataclass_fields__  # type: ignore[attr-defined]
        })
        return cls(
            identity=identity,
            layout=layout,
            rounds=rounds,
            counts=overall_counts,
            observation_complete=bool(data.get("observation_complete", False)),
            truncated=bool(data.get("truncated", False)),
            dropped_records=int(data.get("dropped_records", 0)),
            journal_bytes=int(data.get("journal_bytes", 0)),
        )


@dataclass(frozen=True)
class WriteExecutionResult:
    """Result of running one logical write, including every retry."""

    run_id: str
    round_id: str
    write_key: str
    final_outcome: str
    final_value: int | None
    events: list[WriteEventRecord]

    @property
    def observations(self) -> list[AttemptObservation]:
        return [_observation_from_write_event(event) for event in self.events]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "round_id": self.round_id,
            "write_key": self.write_key,
            "final_outcome": self.final_outcome,
            "final_value": self.final_value,
            "attempts": [observation.to_dict() for observation in self.observations],
        }


def _pack_text(value: str | None) -> bytes:
    raw = ("" if value is None else str(value)).encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _unpack_text(data: bytes, position: int) -> tuple[str, int]:
    length = struct.unpack_from("<I", data, position)[0]
    position += 4
    end = position + length
    if end > len(data):
        raise WriteAuditError("Truncated journal string")
    return data[position:end].decode("utf-8"), end


def _encode_reading(reading: MemoryReading) -> bytes:
    payload = struct.pack(
        "<QQBI",
        reading.address,
        reading.value,
        reading.width,
        reading.sequence,
    )
    return payload + _pack_text(reading.source)


def _decode_reading(data: bytes, position: int) -> tuple[MemoryReading, int]:
    address, value, width, sequence = struct.unpack_from("<QQBI", data, position)
    position += struct.calcsize("<QQBI")
    source, position = _unpack_text(data, position)
    return MemoryReading(address, value, width, sequence, source), position


def encode_journal_header(identity: RunIdentity, layout: AddressLayout | None) -> bytes:
    layout_text = json.dumps(
        layout.to_dict(), sort_keys=True, separators=(",", ":")
    ) if layout is not None else ""
    return (
        JOURNAL_MAGIC
        + struct.pack("<BB", SCHEMA_VERSION, 0)
        + _pack_text(identity.run_id)
        + _pack_text(identity.run_uuid)
        + _pack_text(identity.started_at)
        + _pack_text(identity.firmware_path)
        + _pack_text(identity.firmware_sha256)
        + _pack_text(layout_text)
    )


def encode_record(record: ObservationRecord) -> bytes:
    if isinstance(record, AttemptRecord):
        flags = 0
        if record.before is not None:
            flags |= _FLAG_HAS_BEFORE
        if record.firmware_pc is not None:
            flags |= _FLAG_HAS_PC
        output = bytearray(
            struct.pack("<BBIQ", 1, flags, record.sequence, record.timestamp_ns)
        )
        output.extend(_pack_text(record.round_id))
        output.extend(_pack_text(record.attempt_id))
        output.extend(_pack_text(record.write_key))
        output.extend(struct.pack("<I", record.retry_index))
        output.extend(_pack_text(record.retry_of))
        output.extend(struct.pack("<QB", record.address, record.width))
        output.extend(struct.pack("<Q", record.requested_value))
        if record.before is not None:
            output.extend(_encode_reading(record.before))
        if record.firmware_pc is not None:
            output.extend(struct.pack("<Q", record.firmware_pc))
        return bytes(output)

    if isinstance(record, ConfirmationRecord):
        flags = _FLAG_HAS_AFTER if record.after is not None else 0
        outcome_code = _OUTCOME_CODES[record.outcome]
        output = bytearray(
            struct.pack("<BBIQ", 2, flags, record.sequence, record.timestamp_ns)
        )
        output.extend(_pack_text(record.round_id))
        output.extend(_pack_text(record.attempt_id))
        output.extend(_pack_text(record.ack_id))
        output.extend(_pack_text(record.error_code))
        output.extend(_pack_text(record.error_message))
        output.extend(struct.pack(
            "<BBBB",
            outcome_code,
            int(record.acknowledged),
            int(record.allowed_failure),
            int(record.observation_complete),
        ))
        if record.after is not None:
            output.extend(_encode_reading(record.after))
        return bytes(output)

    if isinstance(record, MemoryReadRecord):
        output = bytearray(
            struct.pack("<BBIQ", 3, 0, record.sequence, record.timestamp_ns)
        )
        output.extend(_pack_text(record.round_id))
        output.extend(_pack_text(record.phase))
        output.extend(_encode_reading(record.reading))
        return bytes(output)

    if isinstance(record, WriteEventRecord):
        flags = 0
        if record.before_value is not None:
            flags |= _EVENT_FLAG_HAS_BEFORE
        if record.after_value is not None:
            flags |= _EVENT_FLAG_HAS_AFTER
        output = bytearray(
            struct.pack("<BBIQ", 4, flags, record.sequence, record.timestamp_ns)
        )
        output.extend(_pack_text(record.round_id))
        output.extend(_pack_text(record.attempt_id))
        output.extend(_pack_text(record.write_key))
        output.extend(_pack_text(record.symbol))
        output.extend(struct.pack("<I", record.retry_index))
        output.extend(_pack_text(record.retry_of))
        output.extend(struct.pack("<QB", record.address, record.width))
        output.extend(struct.pack("<Q", record.requested_value))
        if record.before_value is not None:
            output.extend(struct.pack("<Q", record.before_value))
        if record.after_value is not None:
            output.extend(struct.pack("<Q", record.after_value))
        output.extend(struct.pack(
            "<BBBB",
            _OUTCOME_CODES[record.outcome],
            int(record.acknowledged),
            int(record.allowed_failure),
            int(record.observation_complete),
        ))
        output.extend(_pack_text(record.error_code))
        output.extend(_pack_text(record.ack_id))
        return bytes(output)

    raise WriteAuditError(f"Unknown record type: {type(record)!r}")


def encode_journal(
    identity: RunIdentity,
    records: Iterable[ObservationRecord],
    layout: AddressLayout | None = None,
) -> bytes:
    output = bytearray(encode_journal_header(identity, layout))
    for record in records:
        output.extend(encode_record(record))
    return bytes(output)


def decode_journal(data: bytes) -> tuple[RunIdentity, AddressLayout | None, list[ObservationRecord]]:
    if not data.startswith(JOURNAL_MAGIC):
        raise WriteAuditError("Invalid write-audit journal magic")
    position = len(JOURNAL_MAGIC)
    version, _header_flags = struct.unpack_from("<BB", data, position)
    position += 2
    if version != SCHEMA_VERSION:
        raise WriteAuditError(f"Unsupported journal schema version: {version}")

    run_id, position = _unpack_text(data, position)
    run_uuid, position = _unpack_text(data, position)
    started_at, position = _unpack_text(data, position)
    firmware_path, position = _unpack_text(data, position)
    firmware_sha256, position = _unpack_text(data, position)
    layout_text, position = _unpack_text(data, position)
    identity = RunIdentity(
        run_id=run_id,
        run_uuid=run_uuid,
        started_at=started_at,
        firmware_path=firmware_path or None,
        firmware_sha256=firmware_sha256 or None,
        schema_version=version,
    )
    layout = (
        AddressLayout.from_dict(json.loads(layout_text)) if layout_text else None
    )

    records: list[ObservationRecord] = []
    while position < len(data):
        kind, flags, sequence, timestamp_ns = struct.unpack_from(
            "<BBIQ", data, position
        )
        position += struct.calcsize("<BBIQ")

        if kind == 1:
            round_id, position = _unpack_text(data, position)
            attempt_id, position = _unpack_text(data, position)
            write_key, position = _unpack_text(data, position)
            (retry_index,) = struct.unpack_from("<I", data, position)
            position += 4
            retry_of, position = _unpack_text(data, position)
            address, width = struct.unpack_from("<QB", data, position)
            position += struct.calcsize("<QB")
            (requested_value,) = struct.unpack_from("<Q", data, position)
            position += 8
            before = None
            if flags & _FLAG_HAS_BEFORE:
                before, position = _decode_reading(data, position)
            firmware_pc = None
            if flags & _FLAG_HAS_PC:
                (firmware_pc,) = struct.unpack_from("<Q", data, position)
                position += 8
            records.append(AttemptRecord(
                sequence=sequence,
                run_id=run_id,
                round_id=round_id,
                attempt_id=attempt_id,
                write_key=write_key,
                address=address,
                requested_value=requested_value,
                width=width,
                retry_index=retry_index,
                retry_of=retry_of or None,
                before=before,
                firmware_pc=firmware_pc,
                timestamp_ns=timestamp_ns,
            ))
        elif kind == 2:
            round_id, position = _unpack_text(data, position)
            attempt_id, position = _unpack_text(data, position)
            ack_id, position = _unpack_text(data, position)
            error_code, position = _unpack_text(data, position)
            error_message, position = _unpack_text(data, position)
            outcome_code, acknowledged, allowed, complete = struct.unpack_from(
                "<BBBB", data, position
            )
            position += 4
            after = None
            if flags & _FLAG_HAS_AFTER:
                after, position = _decode_reading(data, position)
            records.append(ConfirmationRecord(
                sequence=sequence,
                run_id=run_id,
                round_id=round_id,
                attempt_id=attempt_id,
                outcome=_CODE_OUTCOMES[outcome_code],
                acknowledged=bool(acknowledged),
                timestamp_ns=timestamp_ns,
                after=after,
                error_code=error_code or None,
                error_message=error_message or None,
                allowed_failure=bool(allowed),
                ack_id=ack_id or None,
                observation_complete=bool(complete),
            ))
        elif kind == 3:
            round_id, position = _unpack_text(data, position)
            phase, position = _unpack_text(data, position)
            reading, position = _decode_reading(data, position)
            records.append(MemoryReadRecord(
                sequence=sequence,
                run_id=run_id,
                round_id=round_id,
                reading=reading,
                phase=phase,
                timestamp_ns=timestamp_ns,
            ))
        elif kind == 4:
            round_id, position = _unpack_text(data, position)
            attempt_id, position = _unpack_text(data, position)
            write_key, position = _unpack_text(data, position)
            symbol, position = _unpack_text(data, position)
            (retry_index,) = struct.unpack_from("<I", data, position)
            position += 4
            retry_of, position = _unpack_text(data, position)
            address, width = struct.unpack_from("<QB", data, position)
            position += struct.calcsize("<QB")
            (requested_value,) = struct.unpack_from("<Q", data, position)
            position += 8
            before_value = None
            if flags & _EVENT_FLAG_HAS_BEFORE:
                (before_value,) = struct.unpack_from("<Q", data, position)
                position += 8
            after_value = None
            if flags & _EVENT_FLAG_HAS_AFTER:
                (after_value,) = struct.unpack_from("<Q", data, position)
                position += 8
            outcome_code, acknowledged, allowed, complete = struct.unpack_from(
                "<BBBB", data, position
            )
            position += 4
            error_code, position = _unpack_text(data, position)
            ack_id, position = _unpack_text(data, position)
            records.append(WriteEventRecord(
                sequence=sequence,
                run_id=run_id,
                round_id=round_id,
                attempt_id=attempt_id,
                write_key=write_key,
                address=address,
                requested_value=requested_value,
                outcome=_CODE_OUTCOMES[outcome_code],
                acknowledged=bool(acknowledged),
                timestamp_ns=timestamp_ns,
                width=width,
                symbol=symbol or None,
                retry_index=retry_index,
                retry_of=retry_of or None,
                before_value=before_value,
                after_value=after_value,
                allowed_failure=bool(allowed),
                error_code=error_code or None,
                ack_id=ack_id or None,
                observation_complete=bool(complete),
            ))
        else:
            raise WriteAuditError(f"Unknown journal record kind: {kind}")

    return identity, layout, records


def _round_status(round_report: RoundReport) -> str:
    counts = round_report.counts
    if counts.attempts == 0 or counts.unconfirmed:
        return OBSERVATION_PARTIAL
    if counts.confirmed and counts.failed:
        return "mixed"
    if counts.confirmed:
        return OUTCOME_CONFIRMED
    if counts.failed:
        return OUTCOME_FAILED
    return OBSERVATION_PARTIAL


def _observation_from_write_event(event: WriteEventRecord) -> AttemptObservation:
    before = (
        MemoryReading(
            event.address,
            event.before_value,
            event.width,
            sequence=event.sequence,
            source="device-memory",
        )
        if event.before_value is not None
        else None
    )
    after = (
        MemoryReading(
            event.address,
            event.after_value,
            event.width,
            sequence=event.sequence,
            source="device-memory",
        )
        if event.after_value is not None
        else None
    )
    attempt = AttemptRecord(
        sequence=event.sequence,
        run_id=event.run_id,
        round_id=event.round_id,
        attempt_id=event.attempt_id,
        write_key=event.write_key,
        address=event.address,
        requested_value=event.requested_value,
        width=event.width,
        symbol=event.symbol,
        retry_index=event.retry_index,
        retry_of=event.retry_of,
        before=before,
        timestamp_ns=event.timestamp_ns,
    )
    if event.outcome == OUTCOME_UNCONFIRMED:
        confirmation = None
    else:
        confirmation = ConfirmationRecord(
            sequence=event.sequence,
            run_id=event.run_id,
            round_id=event.round_id,
            attempt_id=event.attempt_id,
            outcome=event.outcome,
            acknowledged=event.acknowledged,
            timestamp_ns=event.timestamp_ns,
            after=after,
            error_code=event.error_code,
            allowed_failure=event.allowed_failure,
            ack_id=event.ack_id,
            observation_complete=event.observation_complete,
        )
    return AttemptObservation(attempt, confirmation)


def build_run_report(
    identity: RunIdentity,
    records: Iterable[ObservationRecord],
    layout: AddressLayout | None = None,
    *,
    truncated: bool = False,
    dropped_records: int = 0,
    journal_bytes: int = 0,
) -> RunReport:
    """Pair attempt and confirmation records and compute stable counts."""

    all_records = list(records)
    round_order: list[str] = []
    records_by_round: dict[str, list[ObservationRecord]] = defaultdict(list)
    for record in all_records:
        if record.round_id not in records_by_round:
            round_order.append(record.round_id)
        records_by_round[record.round_id].append(record)

    rounds: dict[str, RoundReport] = {}
    overall = CountSummary(dropped_records=dropped_records)

    for round_id in round_order:
        round_records = records_by_round[round_id]
        attempts = [
            record for record in round_records if isinstance(record, AttemptRecord)
        ]
        confirmations = [
            record for record in round_records if isinstance(record, ConfirmationRecord)
        ]
        readings = [
            record for record in round_records if isinstance(record, MemoryReadRecord)
        ]
        confirmations_by_attempt: dict[str, ConfirmationRecord] = {}
        for confirmation in confirmations:
            confirmations_by_attempt.setdefault(confirmation.attempt_id, confirmation)

        observations = [
            AttemptObservation(
                attempt=attempt,
                confirmation=confirmations_by_attempt.get(attempt.attempt_id),
            )
            for attempt in attempts
        ]
        observations.extend(
            _observation_from_write_event(record)
            for record in round_records
            if isinstance(record, WriteEventRecord)
        )
        counts = CountSummary(memory_reads=len(readings))
        counts.attempts = len(observations)

        for observation in observations:
            attempt = observation.attempt
            confirmation = observation.confirmation
            if confirmation is None:
                counts.unconfirmed += 1
                continue
            if confirmation.outcome == OUTCOME_CONFIRMED:
                counts.confirmed += 1
            elif confirmation.outcome == OUTCOME_FAILED:
                counts.failed += 1
            if confirmation.allowed_failure:
                counts.allowed_failures += 1
            if attempt.retry_index > 0:
                counts.retries += 1
                if confirmation.outcome == OUTCOME_FAILED:
                    counts.failed_retries += 1
                elif confirmation.outcome == OUTCOME_CONFIRMED:
                    counts.successful_retries += 1

        chains: dict[str, list[AttemptObservation]] = defaultdict(list)
        for observation in observations:
            chains[observation.attempt.write_key].append(observation)
        for chain in chains.values():
            chain.sort(key=lambda item: item.attempt.sequence)
            saw_failure = False
            for observation in chain:
                if observation.outcome == OUTCOME_FAILED:
                    saw_failure = True
                elif observation.outcome == OUTCOME_CONFIRMED and saw_failure:
                    counts.recovered_write_chains += 1
                    break

        target_address = layout.address if layout is not None else None
        final_reading: MemoryReading | None = None
        matching_reads = [
            record.reading
            for record in readings
            if target_address is None or record.reading.address == target_address
        ]
        if matching_reads:
            final_reading = matching_reads[-1]
        else:
            for observation in reversed(observations):
                if observation.confirmation is not None and observation.confirmation.after:
                    final_reading = observation.confirmation.after
                    break
                if observation.attempt.before is not None:
                    final_reading = observation.attempt.before
                    break

        complete = bool(observations) and all(
            observation.confirmation is not None for observation in observations
        )
        rounds[round_id] = RoundReport(
            round_id=round_id,
            counts=counts,
            attempts=observations,
            readings=readings,
            final_reading=final_reading,
            complete=complete,
        )

        for field_name in (
            "attempts",
            "confirmed",
            "failed",
            "unconfirmed",
            "allowed_failures",
            "retries",
            "failed_retries",
            "successful_retries",
            "recovered_write_chains",
            "memory_reads",
        ):
            setattr(overall, field_name, getattr(overall, field_name) + getattr(counts, field_name))

    complete = bool(rounds) and all(round_report.complete for round_report in rounds.values())
    complete = complete and not truncated and dropped_records == 0
    return RunReport(
        identity=identity,
        layout=layout,
        rounds=rounds,
        counts=overall,
        observation_complete=complete,
        truncated=truncated,
        dropped_records=dropped_records,
        journal_bytes=journal_bytes,
    )


def report_from_journal(data: bytes) -> RunReport:
    identity, layout, records = decode_journal(data)
    return build_run_report(identity, records, layout, journal_bytes=len(data))


class DiagnosticRecorder:
    """Append in-memory observations and maintain a bounded compact journal."""

    def __init__(
        self,
        run_id: str,
        layout: AddressLayout | None = None,
        *,
        identity: RunIdentity | None = None,
        max_journal_bytes: int = DEFAULT_MAX_JOURNAL_BYTES,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
    ) -> None:
        if max_journal_bytes < len(encode_journal_header(
            identity or RunIdentity(run_id=run_id), layout
        )):
            raise ObservationBudgetExceeded(
                "Journal header is larger than the configured record budget"
            )
        self.identity = identity or RunIdentity(run_id=run_id)
        self.layout = layout
        self.max_journal_bytes = max_journal_bytes
        self._clock_ns = clock_ns
        self._sequence = 0
        self.records: list[ObservationRecord] = []
        self.truncated = False
        self.dropped_records = 0

    @property
    def journal_bytes(self) -> bytes:
        return self.serialize_journal()

    def serialize_journal(self) -> bytes:
        """Encode retained records and enforce the per-run byte budget."""

        output = bytearray(encode_journal_header(self.identity, self.layout))
        accepted = 0
        for record in self.records:
            frame = encode_record(record)
            if len(output) + len(frame) > self.max_journal_bytes:
                self.truncated = True
                self.dropped_records = len(self.records) - accepted
                break
            output.extend(frame)
            accepted += 1
        return bytes(output)

    def _next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    def _append(self, record: ObservationRecord) -> None:
        self.records.append(record)

    def record_memory_read(
        self,
        round_id: str,
        reading: MemoryReading | None = None,
        *,
        address: int | None = None,
        value: int = 0,
        width: int = 4,
        phase: str = "sample",
        source: str = "local-memory",
    ) -> MemoryReadRecord:
        sequence = self._next_sequence()
        if reading is None:
            if address is None:
                if self.layout is None:
                    raise WriteAuditError("A memory read requires an address or layout")
                address = self.layout.address
            reading = MemoryReading(address, value, width, source=source)
        record = MemoryReadRecord(
            sequence=sequence,
            run_id=self.identity.run_id,
            round_id=round_id,
            reading=reading,
            phase=phase,
            timestamp_ns=self._clock_ns(),
        )
        self._append(record)
        return record

    def record_attempt(
        self,
        round_id: str,
        *,
        address: int | None = None,
        requested_value: int,
        width: int = 4,
        symbol: str | None = None,
        write_key: str | None = None,
        retry_index: int = 0,
        retry_of: str | None = None,
        before: MemoryReading | None = None,
        firmware_pc: int | None = None,
    ) -> AttemptRecord:
        sequence = self._next_sequence()
        if address is None:
            if self.layout is None:
                raise WriteAuditError("An attempt requires an address or layout")
            address = self.layout.address
        if symbol is None and self.layout is not None:
            symbol = self.layout.name
        if width == 4 and self.layout is not None and self.layout.size is not None:
            width = self.layout.size
        if write_key is None:
            write_key = f"{symbol or 'address'}@{address:x}:w{width}"
        attempt_id = f"{self.identity.run_id}:{round_id}:attempt-{sequence:06d}"
        record = AttemptRecord(
            sequence=sequence,
            run_id=self.identity.run_id,
            round_id=round_id,
            attempt_id=attempt_id,
            write_key=write_key,
            address=int(address),
            requested_value=int(requested_value),
            width=int(width),
            symbol=symbol,
            retry_index=max(0, retry_index),
            retry_of=retry_of,
            before=before,
            firmware_pc=firmware_pc,
            timestamp_ns=self._clock_ns(),
        )
        self._append(record)
        return record

    def record_confirmation(
        self,
        attempt: AttemptRecord,
        outcome: str,
        *,
        after: MemoryReading | None = None,
        acknowledged: bool | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        allowed_failure: bool = False,
        ack_id: str | None = None,
        observation_complete: bool = True,
    ) -> ConfirmationRecord:
        if outcome not in _OUTCOME_CODES or outcome == OUTCOME_UNCONFIRMED:
            raise WriteAuditError(f"Invalid terminal outcome: {outcome!r}")
        if acknowledged is None:
            acknowledged = outcome == OUTCOME_CONFIRMED
        sequence = self._next_sequence()
        record = ConfirmationRecord(
            sequence=sequence,
            run_id=self.identity.run_id,
            round_id=attempt.round_id,
            attempt_id=attempt.attempt_id,
            outcome=outcome,
            acknowledged=bool(acknowledged),
            timestamp_ns=self._clock_ns(),
            after=after,
            error_code=error_code,
            error_message=error_message,
            allowed_failure=allowed_failure,
            ack_id=ack_id,
            observation_complete=observation_complete,
        )
        self._append(record)
        return record

    def record_write_event(
        self,
        round_id: str,
        *,
        address: int | None = None,
        requested_value: int,
        outcome: str,
        acknowledged: bool | None = None,
        before_value: int | None = None,
        after_value: int | None = None,
        width: int = 4,
        symbol: str | None = None,
        write_key: str | None = None,
        retry_index: int = 0,
        retry_of: str | None = None,
        error_code: str | None = None,
        ack_id: str | None = None,
        observation_complete: bool = True,
        attempt_id: str | None = None,
        allowed_failure: bool | None = None,
    ) -> WriteEventRecord:
        """Record one compact attempt/result event on the fast path."""

        if outcome not in _OUTCOME_CODES:
            raise WriteAuditError(f"Invalid write outcome: {outcome!r}")
        sequence = self._next_sequence()
        if address is None:
            if self.layout is None:
                raise WriteAuditError("A write event requires an address or layout")
            address = self.layout.address
        if symbol is None and self.layout is not None:
            symbol = self.layout.name
        if width == 4 and self.layout is not None and self.layout.size is not None:
            width = self.layout.size
        if write_key is None:
            write_key = f"{symbol or 'address'}@{address:x}:w{width}"
        if attempt_id is None:
            attempt_id = f"{self.identity.run_id}:{round_id}:attempt-{sequence:06d}"
        if acknowledged is None:
            acknowledged = outcome == OUTCOME_CONFIRMED
        if allowed_failure is None:
            allowed_failure = outcome == OUTCOME_FAILED and bool(error_code)
        record = WriteEventRecord(
            sequence=sequence,
            run_id=self.identity.run_id,
            round_id=round_id,
            attempt_id=attempt_id,
            write_key=write_key,
            address=int(address),
            requested_value=int(requested_value),
            outcome=outcome,
            acknowledged=bool(acknowledged),
            timestamp_ns=self._clock_ns(),
            width=int(width),
            symbol=symbol,
            retry_index=max(0, retry_index),
            retry_of=retry_of,
            before_value=None if before_value is None else int(before_value),
            after_value=None if after_value is None else int(after_value),
            allowed_failure=bool(allowed_failure),
            error_code=error_code,
            ack_id=ack_id,
            observation_complete=observation_complete,
        )
        self._append(record)
        return record

    def report(self) -> RunReport:
        return build_run_report(
            self.identity,
            self.records,
            self.layout,
            truncated=self.truncated,
            dropped_records=self.dropped_records,
            journal_bytes=len(self.journal_bytes),
        )

    def save_report_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.report().to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return target


def encode_bounded_journal(
    identity: RunIdentity,
    records: Iterable[ObservationRecord],
    layout: AddressLayout | None,
    max_bytes: int,
) -> tuple[bytes, int]:
    """Encode records in order until the byte budget is reached."""

    record_list = list(records)
    output = bytearray(encode_journal_header(identity, layout))
    accepted = 0
    for record in record_list:
        frame = encode_record(record)
        if len(output) + len(frame) > max_bytes:
            return bytes(output), len(record_list) - accepted
        output.extend(frame)
        accepted += 1
    return bytes(output), 0


class CompactWriteAudit:
    """Low-overhead recorder for normal local replay loops.

    Hot-path events are compact NamedTuples.  Rich report objects and binary
    encoding are materialized only when a report or journal is requested.
    """

    def __init__(
        self,
        run_id: str,
        layout: AddressLayout | None = None,
        *,
        identity: RunIdentity | None = None,
        max_journal_bytes: int = DEFAULT_MAX_JOURNAL_BYTES,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
    ) -> None:
        self.identity = identity or RunIdentity(run_id=run_id)
        self.layout = layout
        self.max_journal_bytes = max_journal_bytes
        self._clock_ns = clock_ns
        self._sequence = 0
        self.events: list[CompactWriteEvent] = []
        self.round_counts: dict[str, CountSummary] = {}
        self.truncated = False
        self.dropped_records = 0

    def record_write_event(
        self,
        round_id: str,
        *,
        address: int | None = None,
        requested_value: int,
        outcome: str,
        acknowledged: bool | None = None,
        before_value: int | None = None,
        after_value: int | None = None,
        width: int = 4,
        symbol: str | None = None,
        write_key: str | None = None,
        retry_index: int = 0,
        retry_of: str | None = None,
        error_code: str | None = None,
        ack_id: str | None = None,
        observation_complete: bool = True,
        attempt_id: str | None = None,
        allowed_failure: bool | None = None,
    ) -> CompactWriteEvent:
        if outcome not in _OUTCOME_CODES:
            raise WriteAuditError(f"Invalid write outcome: {outcome!r}")
        self._sequence += 1
        sequence = self._sequence
        if address is None:
            if self.layout is None:
                raise WriteAuditError("A write event requires an address or layout")
            address = self.layout.address
        if symbol is None and self.layout is not None:
            symbol = self.layout.name
        if width == 4 and self.layout is not None and self.layout.size is not None:
            width = self.layout.size
        if write_key is None:
            write_key = f"{symbol or 'address'}@{address:x}:w{width}"
        if attempt_id is None:
            attempt_id = f"a{sequence:08d}"
        if acknowledged is None:
            acknowledged = outcome == OUTCOME_CONFIRMED
        if allowed_failure is None:
            allowed_failure = outcome == OUTCOME_FAILED and bool(error_code)

        event = CompactWriteEvent(
            sequence,
            self.identity.run_id,
            round_id,
            attempt_id,
            write_key,
            int(address),
            int(requested_value),
            outcome,
            bool(acknowledged),
            self._clock_ns(),
            int(width),
            symbol,
            max(0, retry_index),
            retry_of,
            None if before_value is None else int(before_value),
            None if after_value is None else int(after_value),
            bool(allowed_failure),
            error_code,
            ack_id,
            bool(observation_complete),
        )
        self.events.append(event)

        counts = self.round_counts.setdefault(round_id, CountSummary())
        counts.attempts += 1
        if outcome == OUTCOME_CONFIRMED:
            counts.confirmed += 1
        elif outcome == OUTCOME_FAILED:
            counts.failed += 1
        else:
            counts.unconfirmed += 1
        if allowed_failure:
            counts.allowed_failures += 1
        if retry_index > 0:
            counts.retries += 1
            if outcome == OUTCOME_FAILED:
                counts.failed_retries += 1
            elif outcome == OUTCOME_CONFIRMED:
                counts.successful_retries += 1
        return event

    def _rich_records(self) -> list[WriteEventRecord]:
        return [WriteEventRecord(**event._asdict()) for event in self.events]

    @property
    def journal_bytes(self) -> bytes:
        data, dropped = encode_bounded_journal(
            self.identity,
            self._rich_records(),
            self.layout,
            self.max_journal_bytes,
        )
        self.dropped_records = dropped
        self.truncated = bool(dropped)
        return data

    def report(self) -> RunReport:
        journal_size = len(self.journal_bytes)
        return build_run_report(
            self.identity,
            self._rich_records(),
            self.layout,
            truncated=self.truncated,
            dropped_records=self.dropped_records,
            journal_bytes=journal_size,
        )

    def save_report_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.report().to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return target


def execute_write(
    recorder: DiagnosticRecorder,
    round_id: str,
    device: WriteDevice,
    *,
    value: int,
    address: int | None = None,
    width: int | None = None,
    symbol: str | None = None,
    retries: int = 0,
    retry_delay: float = 0.0,
    sleep: Callable[[float], None] = time.sleep,
) -> WriteExecutionResult:
    """Execute one logical write and record every attempt and terminal result."""

    if address is None and recorder.layout is not None:
        address = recorder.layout.address
    if address is None:
        raise WriteAuditError("execute_write requires an address or recorder layout")
    if width is None:
        width = recorder.layout.size if recorder.layout is not None and recorder.layout.size else 4
    if symbol is None and recorder.layout is not None:
        symbol = recorder.layout.name

    events: list[Any] = []
    previous_attempt_id: str | None = None
    write_key = f"{symbol or 'address'}@{address:x}:w{width}"
    final_outcome = OUTCOME_UNCONFIRMED
    final_value: int | None = None

    for retry_index in range(max(0, retries) + 1):
        before_value = int(device.read(address, width))

        try:
            ack = device.write(address, int(value), width)
        except DeviceWriteError as exc:
            after_value = int(device.read(address, width))
            event = recorder.record_write_event(
                round_id,
                address=address,
                requested_value=value,
                outcome=OUTCOME_FAILED,
                before_value=before_value,
                after_value=after_value,
                width=width,
                symbol=symbol,
                write_key=write_key,
                retry_index=retry_index,
                retry_of=(
                    previous_attempt_id
                ),
                error_code=exc.code,
                allowed_failure=exc.allowed,
            )
            events.append(event)
            final_outcome = OUTCOME_FAILED
            final_value = after_value
            if retry_index < retries:
                previous_attempt_id = event.attempt_id
                if retry_delay:
                    sleep(retry_delay)
                continue
            break
        except Exception as exc:
            after_value = int(device.read(address, width))
            event = recorder.record_write_event(
                round_id,
                address=address,
                requested_value=value,
                outcome=OUTCOME_FAILED,
                before_value=before_value,
                after_value=after_value,
                width=width,
                symbol=symbol,
                write_key=write_key,
                retry_index=retry_index,
                error_code=type(exc).__name__,
                allowed_failure=False,
            )
            events.append(event)
            raise

        after_value = int(device.read(address, width))
        event = recorder.record_write_event(
            round_id,
            address=address,
            requested_value=value,
            outcome=OUTCOME_CONFIRMED,
            before_value=before_value,
            after_value=after_value,
            width=width,
            symbol=symbol,
            write_key=write_key,
            retry_index=retry_index,
            retry_of=(
                    previous_attempt_id
            ),
            ack_id=getattr(ack, "ack_id", None),
        )
        events.append(event)
        previous_attempt_id = event.attempt_id
        final_outcome = OUTCOME_CONFIRMED
        final_value = after_value
        break

    return WriteExecutionResult(
        run_id=recorder.identity.run_id,
        round_id=round_id,
        write_key=write_key,
        final_outcome=final_outcome,
        final_value=final_value,
        events=events,
    )


@dataclass(frozen=True)
class ComparisonRow:
    run_id: str
    round_id: str
    address: int | None
    symbol: str | None
    final_value: int | None
    status: str
    counts: CountSummary

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "round_id": self.round_id,
            "address": self.address,
            "address_hex": None if self.address is None else f"0x{self.address:x}",
            "symbol": self.symbol,
            "final_value": self.final_value,
            "final_value_hex": (
                None if self.final_value is None else f"0x{self.final_value:x}"
            ),
            "status": self.status,
            "counts": self.counts.to_dict(),
        }


@dataclass(frozen=True)
class ComparisonReport:
    rows: list[ComparisonRow]
    address: int | None
    same_address: bool
    layout_matches: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "same_address": self.same_address,
            "layout_matches": self.layout_matches,
            "address": self.address,
            "address_hex": None if self.address is None else f"0x{self.address:x}",
            "rows": [row.to_dict() for row in self.rows],
        }

    def render_table(self) -> str:
        headers = (
            "run_id",
            "round",
            "address",
            "symbol",
            "final",
            "attempts",
            "ok",
            "failed",
            "failed_retries",
            "status",
        )
        table_rows: list[tuple[str, ...]] = []
        for row in self.rows:
            table_rows.append((
                row.run_id,
                row.round_id,
                "" if row.address is None else f"0x{row.address:x}",
                row.symbol or "-",
                "" if row.final_value is None else f"0x{row.final_value:x}",
                str(row.counts.attempts),
                str(row.counts.confirmed),
                str(row.counts.failed),
                str(row.counts.failed_retries),
                row.status,
            ))
        widths = [len(header) for header in headers]
        for row in table_rows:
            for index, cell in enumerate(row):
                widths[index] = max(widths[index], len(cell))
        lines = [" | ".join(
            header.ljust(widths[index]) for index, header in enumerate(headers)
        )]
        lines.append("-+-".join("-" * width for width in widths))
        for row in table_rows:
            lines.append(" | ".join(
                cell.ljust(widths[index]) for index, cell in enumerate(row)
            ))
        return "\n".join(lines)


def compare_run_reports(reports: Iterable[RunReport]) -> ComparisonReport:
    """Build a side-by-side view while preserving each round's own counts."""

    report_list = list(reports)
    rows: list[ComparisonRow] = []
    addresses: list[int] = []
    layout_keys: list[tuple[Any, ...]] = []

    for report in report_list:
        if report.layout is not None:
            addresses.append(report.layout.address)
            layout_keys.append(report.layout.identity_key())
        for round_id, round_report in report.rounds.items():
            final_value = (
                round_report.final_reading.value
                if round_report.final_reading is not None
                else None
            )
            rows.append(ComparisonRow(
                run_id=report.identity.run_id,
                round_id=round_id,
                address=report.layout.address if report.layout is not None else None,
                symbol=report.layout.name if report.layout is not None else None,
                final_value=final_value,
                status=_round_status(round_report),
                counts=round_report.counts,
            ))

    return ComparisonReport(
        rows=rows,
        address=addresses[0] if addresses else None,
        same_address=len(set(addresses)) <= 1,
        layout_matches=len(set(layout_keys)) <= 1,
    )


def layout_from_elf(elf: ELFFile, symbol_name: str) -> AddressLayout:
    """Resolve a symbol's ordinary address and unchanged section layout."""

    matches: list[tuple[Any, Any]] = []
    for section in elf.iter_sections():
        get_by_name = getattr(section, "get_symbol_by_name", None)
        if not callable(get_by_name):
            continue
        try:
            symbols = get_by_name(symbol_name)
        except Exception:
            continue
        if symbols:
            for symbol in symbols:
                matches.append((section, symbol))

    if not matches:
        raise KeyError(f"Symbol {symbol_name!r} was not found in the ELF symbol tables")

    def ranking(item: tuple[Any, Any]) -> tuple[Any, ...]:
        section, symbol = item
        shndx = symbol["st_shndx"]
        defined = isinstance(shndx, int) and shndx != 0
        is_object = False
        try:
            is_object = symbol["st_info"]["type"] == "OBJECT"
        except Exception:
            pass
        return (
            section.name == ".symtab",
            is_object,
            defined,
            int(symbol["st_size"] or 0) > 0,
        )

    section, symbol = max(matches, key=ranking)
    address = int(symbol["st_value"])
    size_value = int(symbol["st_size"] or 0)
    shndx = symbol["st_shndx"]

    section_name = None
    section_address = None
    section_offset = None
    offset_in_section = None
    file_offset = None
    section_type = None
    section_flags = None

    if isinstance(shndx, int) and 0 < shndx < elf.num_sections():
        target_section = elf.get_section(shndx)
        section_name = target_section.name
        section_address = int(target_section["sh_addr"])
        section_offset = int(target_section["sh_offset"])
        section_type = str(target_section["sh_type"])
        section_flags = int(target_section["sh_flags"])
        offset_in_section = address - section_address
        if section_type != "SHT_NOBITS":
            file_offset = section_offset + offset_in_section

    segment_type = None
    segment_vaddr = None
    segment_offset = None
    segment_filesz = None
    segment_memsz = None
    for segment in elf.iter_segments():
        vaddr = int(segment["p_vaddr"])
        memsz = int(segment["p_memsz"])
        if vaddr <= address < vaddr + memsz:
            segment_type = str(segment["p_type"])
            segment_vaddr = vaddr
            segment_offset = int(segment["p_offset"])
            segment_filesz = int(segment["p_filesz"])
            segment_memsz = memsz
            break

    return AddressLayout(
        address=address,
        name=symbol_name,
        size=size_value or None,
        section_name=section_name if section_name is not None else str(shndx),
        section_address=section_address,
        section_offset=section_offset,
        offset_in_section=offset_in_section,
        file_offset=file_offset,
        section_type=section_type,
        section_flags=section_flags,
        segment_type=segment_type,
        segment_vaddr=segment_vaddr,
        segment_offset=segment_offset,
        segment_filesz=segment_filesz,
        segment_memsz=segment_memsz,
        address_kind="ordinary",
        source="elf-symbol-table",
    )


def resolve_address_layout(
    elf_path: str | Path, symbol_name: str = "counter"
) -> AddressLayout:
    path = Path(elf_path)
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        return layout_from_elf(elf, symbol_name)


def resolve_symbol_address(elf_path: str | Path, symbol_name: str = "counter") -> int:
    return resolve_address_layout(elf_path, symbol_name).address


DEFAULT_ELF_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "test"
    / "testfiles_for_readelf"
    / "riscv-relocs.o.elf"
)


@dataclass(frozen=True)
class ReferenceScenario:
    reports: list[RunReport]
    comparison: ComparisonReport
    output_dir: Path | None
    bundle_paths: list[Path]
    comparison_path: Path | None


def safe_run_filename(run_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", run_id) or "run"


def save_run_bundle(
    output_dir: str | Path, recorder: DiagnosticRecorder, report: RunReport | None = None
) -> tuple[Path, Path]:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stem = safe_run_filename(recorder.identity.run_id)
    journal_path = directory / f"{stem}.fwdiag"
    report_path = directory / f"{stem}.report.json"
    journal_path.write_bytes(recorder.journal_bytes)
    current_report = report or recorder.report()
    report_path.write_text(
        json.dumps(current_report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return journal_path, report_path


def build_reference_scenario(
    *,
    elf_path: str | Path = DEFAULT_ELF_FIXTURE,
    output_dir: str | Path | None = None,
    same_value: int = 42,
    symbol: str = "counter",
) -> ReferenceScenario:
    """Create the same-address success/failure/retry measurement scenario."""

    fixture = Path(elf_path)
    if fixture.exists():
        layout = resolve_address_layout(fixture, symbol)
    else:
        layout = AddressLayout(
            address=0x40,
            name=symbol,
            size=4,
            section_name=".bss",
            section_address=0,
            section_offset=0x148,
            offset_in_section=0x40,
            section_type="SHT_NOBITS",
            source="synthetic-local-layout",
        )
    width = layout.size or 4

    success_recorder = DiagnosticRecorder("reference-confirmed", layout)
    success_device = MemoryDevice(
        layout.address, same_value, width, ack_prefix="CONFIRMED"
    )
    execute_write(
        success_recorder,
        "counter-write",
        success_device,
        value=same_value,
        width=width,
            symbol=symbol,
    )

    failure_recorder = DiagnosticRecorder("reference-allowed-failure", layout)
    failure_device = MemoryDevice(
        layout.address,
        same_value,
        width,
        failure_policy=sequence_failure_policy(["E_DEVICE_ALLOWED_FAILURE"]),
        ack_prefix="FAILURE",
    )
    execute_write(
        failure_recorder,
        "counter-write",
        failure_device,
        value=same_value,
        width=width,
            symbol=symbol,
    )

    retry_recorder = DiagnosticRecorder("reference-failed-retries-then-success", layout)
    retry_device = MemoryDevice(
        layout.address,
        same_value,
        width,
        failure_policy=sequence_failure_policy(["E_BUSY", "E_BUSY", "E_BUSY"]),
        ack_prefix="RECOVERED",
    )
    execute_write(
        retry_recorder,
        "counter-write",
        retry_device,
        value=same_value,
        width=width,
            symbol=symbol,
        retries=3,
    )

    recorders = [success_recorder, failure_recorder, retry_recorder]
    reports = [recorder.report() for recorder in recorders]
    comparison = compare_run_reports(reports)

    bundle_paths: list[Path] = []
    comparison_path: Path | None = None
    if output_dir is not None:
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        for recorder in recorders:
            journal_path, report_path = save_run_bundle(output_path, recorder)
            bundle_paths.extend((journal_path, report_path))
        comparison_path = output_path / "comparison.json"
        comparison_path.write_text(
            json.dumps(comparison.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        index_path = output_path / "index.json"
        index_path.write_text(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "runs": [report.identity.to_dict() for report in reports],
                    "comparison": comparison.to_dict(),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    return ReferenceScenario(
        reports=reports,
        comparison=comparison,
        output_dir=Path(output_dir) if output_dir is not None else None,
        bundle_paths=bundle_paths,
        comparison_path=comparison_path,
    )


def load_reports_from_directory(directory: str | Path) -> list[RunReport]:
    root = Path(directory)
    reports: list[RunReport] = []
    for report_path in sorted(root.glob("*.report.json")):
        data = json.loads(report_path.read_text(encoding="utf-8"))
        reports.append(RunReport.from_dict(data))
    return reports


# Descriptive aliases for callers that prefer the domain vocabulary.
WriteAuditRecorder = DiagnosticRecorder
FirmwareWriteAuditor = DiagnosticRecorder
FastWriteAudit = CompactWriteAudit
run_firmware_write = execute_write
analyze_write_runs = compare_run_reports
load_write_reports = load_reports_from_directory


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Record and diagnose measurement-only firmware counter writes."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    demo = subparsers.add_parser("demo", help="Run the local success/failure scenario")
    demo.add_argument("--elf", default=str(DEFAULT_ELF_FIXTURE), help="ELF with counter symbol")
    demo.add_argument("--symbol", default="counter")
    demo.add_argument("--value", type=lambda text: int(text, 0), default=42)
    demo.add_argument("--output", default=None, help="Directory for journals and JSON reports")

    layout = subparsers.add_parser("layout", help="Print an ELF symbol layout as JSON")
    layout.add_argument("elf")
    layout.add_argument("--symbol", default="counter")

    replay = subparsers.add_parser("replay", help="Decode a compact .fwdiag journal")
    replay.add_argument("journal")

    compare = subparsers.add_parser(
        "compare", help="Read *.report.json files from a directory side by side"
    )
    compare.add_argument("directory")
    compare.add_argument("--json", action="store_true", help="Print comparison JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "layout":
        print(json.dumps(resolve_address_layout(args.elf, args.symbol).to_dict(), indent=2))
        return 0

    if args.command == "replay":
        report = report_from_journal(Path(args.journal).read_bytes())
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "compare":
        reports = load_reports_from_directory(args.directory)
        comparison = compare_run_reports(reports)
        if args.json:
            print(json.dumps(comparison.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(comparison.render_table())
        return 0

    if args.command == "demo":
        scenario = build_reference_scenario(
            elf_path=args.elf,
            output_dir=args.output,
            same_value=args.value,
            symbol=args.symbol,
        )
        print(scenario.comparison.render_table())
        if scenario.output_dir is not None:
            print(f"\nWrote reports and journals to {scenario.output_dir}")
            if scenario.comparison_path is not None:
                print(f"Comparison: {scenario.comparison_path}")
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
