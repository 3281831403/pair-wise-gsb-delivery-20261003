"""Data model for stop-bound read-only evidence.

A :class:`StopEvidence` row describes one real target halt.  Each
:class:`FieldRead` groups the raw memory fragments that belong to *that same
halt* for a single logical field (sequence number, clock, sensor, ...).  A
fragment records the byte ranges actually received and the ranges still
missing, so a partially observed field can never be silently completed with
bytes taken from another halt.
"""

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class EvidenceStatus(str, Enum):
    """Lifecycle of a single read, a field or an entire stop row."""

    PENDING = "pending"
    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"
    VOIDED = "voided"


class StopState(str, Enum):
    """Coarse state of a stop, stable across history re-open."""

    OPEN = "open"
    UNFINISHED = "unfinished"
    COMPLETE = "complete"
    VOIDED = "voided"


class ReadOnlyViolation(PermissionError):
    """Raised when a command that could mutate the target is requested."""


@dataclass
class ReadFragment:
    """One contiguous byte range returned by a single GDB read command.

    ``start``/``end`` are absolute target addresses; the half-open interval
    ``[start, end)`` describes the range the caller intended to read while
    ``covered`` lists the sub-ranges actually present in ``raw_bytes_hex``.
    """

    token: int
    start: int
    end: int
    covered: List[List[int]]
    missing: List[List[int]]
    raw_bytes_hex: str
    status: EvidenceStatus
    thread_id: Optional[str]
    frame_addr: Optional[str]
    frame_func: Optional[str]
    batch_id: Optional[str]
    stop_id: Optional[str]
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ReadFragment":
        payload = dict(data)
        payload["status"] = EvidenceStatus(payload["status"])
        return cls(**payload)


@dataclass
class FieldRead:
    """All fragments collected for one field within one stop."""

    name: str
    start: int
    size: int
    fragments: List[ReadFragment] = field(default_factory=list)

    @property
    def end(self) -> int:
        return self.start + self.size

    @property
    def covered(self) -> List[List[int]]:
        ranges: List[List[int]] = []
        for fragment in self.fragments:
            ranges = _union_ranges(ranges, fragment.covered)
        return ranges

    @property
    def missing(self) -> List[List[int]]:
        return _invert_ranges(self.covered, self.start, self.end)

    @property
    def raw_bytes_hex(self) -> str:
        ordered = sorted(
            (
                (rng_start, byte)
                for fragment in self.fragments
                for rng_start, rng_end in fragment.covered
                for byte in _bytes_for_range(fragment, rng_start, rng_end)
            ),
            key=lambda item: item[0],
        )
        return "".join(byte for _, byte in ordered)

    @property
    def status(self) -> EvidenceStatus:
        fragment_states = {fragment.status for fragment in self.fragments}
        if not self.fragments or EvidenceStatus.PENDING in fragment_states:
            return EvidenceStatus.PENDING
        if fragment_states == {EvidenceStatus.VOIDED}:
            return EvidenceStatus.VOIDED
        if not self.missing and EvidenceStatus.FAILED not in fragment_states:
            return EvidenceStatus.COMPLETE
        if self.covered:
            return EvidenceStatus.PARTIAL
        return EvidenceStatus.FAILED

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "start": self.start,
            "size": self.size,
            "fragments": [fragment.to_dict() for fragment in self.fragments],
            "covered": self.covered,
            "missing": self.missing,
            "raw_bytes_hex": self.raw_bytes_hex,
            "status": self.status.value,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FieldRead":
        field_read = cls(
            name=data["name"],
            start=data["start"],
            size=data["size"],
            fragments=[
                ReadFragment.from_dict(fragment)
                for fragment in data.get("fragments", [])
            ],
        )
        return field_read


@dataclass
class StopEvidence:
    """A single, real target halt and the reads that genuinely belong to it."""

    stop_id: str
    reason: Optional[str]
    thread_id: Optional[str]
    frame_addr: Optional[str]
    frame_func: Optional[str]
    frame_file: Optional[str]
    frame_line: Optional[str]
    state: StopState
    sequence: int
    fields: Dict[str, FieldRead] = field(default_factory=dict)
    orphan_fragments: List[ReadFragment] = field(default_factory=list)
    raw_events: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stop_id": self.stop_id,
            "reason": self.reason,
            "thread_id": self.thread_id,
            "frame_addr": self.frame_addr,
            "frame_func": self.frame_func,
            "frame_file": self.frame_file,
            "frame_line": self.frame_line,
            "state": self.state.value,
            "sequence": self.sequence,
            "fields": {
                name: field_read.to_dict()
                for name, field_read in self.fields.items()
            },
            "orphan_fragments": [
                fragment.to_dict() for fragment in self.orphan_fragments
            ],
            "raw_events": self.raw_events,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StopEvidence":
        return cls(
            stop_id=data["stop_id"],
            reason=data.get("reason"),
            thread_id=data.get("thread_id"),
            frame_addr=data.get("frame_addr"),
            frame_func=data.get("frame_func"),
            frame_file=data.get("frame_file"),
            frame_line=data.get("frame_line"),
            state=StopState(data["state"]),
            sequence=data["sequence"],
            fields={
                name: FieldRead.from_dict(field_read)
                for name, field_read in data.get("fields", {}).items()
            },
            orphan_fragments=[
                ReadFragment.from_dict(fragment)
                for fragment in data.get("orphan_fragments", [])
            ],
            raw_events=list(data.get("raw_events", [])),
        )


def _union_ranges(
    left: List[List[int]], right: List[List[int]]
) -> List[List[int]]:
    merged = sorted(left + right)
    result: List[List[int]] = []
    for rng_start, rng_end in merged:
        if result and rng_start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], rng_end)
        else:
            result.append([rng_start, rng_end])
    return result


def _invert_ranges(
    covered: List[List[int]], start: int, end: int
) -> List[List[int]]:
    missing: List[List[int]] = []
    cursor = start
    for rng_start, rng_end in covered:
        if rng_start > cursor:
            missing.append([cursor, min(rng_start, end)])
        cursor = max(cursor, rng_end)
        if cursor >= end:
            break
    if cursor < end:
        missing.append([cursor, end])
    return missing


def _bytes_for_range(
    fragment: ReadFragment, rng_start: int, rng_end: int
) -> List[str]:
    base = fragment.start
    hex_text = fragment.raw_bytes_hex
    begin = (rng_start - base) * 2
    finish = (rng_end - base) * 2
    window = hex_text[begin:finish]
    return [window[index : index + 2] for index in range(0, len(window), 2)]
