"""Deterministic, I/O-free state machine binding reads to real stops.

The coordinator consumes parsed GDB/MI records one pump batch at a time.  It
owns the MI token counter, so every read command is tagged before it is sent
and every result can be attributed to the stop that was active when the read
started.  A lifecycle transition inside a batch takes precedence over buffered
result records: a read still outstanding when the target resumes (or when a
later stop begins) is voided rather than attached to either stop, even if GDB
flushed its result ahead of the ``*running`` notification.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from pygdbmi.stop_evidence.models import (
    EvidenceStatus,
    FieldRead,
    ReadFragment,
    StopEvidence,
    StopState,
)


@dataclass
class PendingRead:
    """A read command already sent to GDB whose result has not arrived."""

    token: int
    command: str
    field_name: str
    start: int
    size: int
    batch_id: Optional[str]
    stop_id: str
    stop_sequence: int
    thread_id: Optional[str]
    frame_addr: Optional[str]
    frame_func: Optional[str]


class StopCoordinator:
    """Correlate read requests/results with concrete ``*stopped`` events."""

    def __init__(self, max_inflight: int = 64) -> None:
        if max_inflight < 1:
            raise ValueError("max_inflight must be positive")
        self._max_inflight = max_inflight
        self._next_token = 1
        self._stop_counter = 0
        self._active_stop_id: Optional[str] = None
        self._stops: Dict[str, StopEvidence] = {}
        self._inflight: Dict[int, PendingRead] = {}
        self._batches: Dict[str, List[int]] = {}
        self._orphans: List[ReadFragment] = []

    @property
    def active_stop_id(self) -> Optional[str]:
        return self._active_stop_id

    @property
    def inflight_count(self) -> int:
        return len(self._inflight)

    @property
    def max_inflight(self) -> int:
        return self._max_inflight

    def active_stop(self) -> StopEvidence:
        if self._active_stop_id is None:
            raise RuntimeError("target is not stopped; no stop is active")
        return self._stops[self._active_stop_id]

    def get_stop(self, stop_id: str) -> StopEvidence:
        return self._stops[stop_id]

    def stops(self) -> List[StopEvidence]:
        return [
            self._stops[key]
            for key in sorted(self._stops, key=lambda stop: self._stops[stop].sequence)
        ]

    def orphans(self) -> List[ReadFragment]:
        """Results that cannot be routed to any live stop (late/unknown token)."""

        return list(self._orphans)

    def request_memory_read(
        self,
        field_name: str,
        address: int,
        size: int,
        batch_id: Optional[str] = None,
    ) -> Tuple[int, str]:
        """Reserve a token and build the read command for the active stop.

        Returns ``(token, mi_command)``.  The reservation is attached to the
        current stop, so a late answer is still recognisable even if the
        target has moved on by the time it arrives.
        """

        if size <= 0:
            raise ValueError("read size must be positive")
        if address < 0:
            raise ValueError("address must be non-negative")
        if len(self._inflight) >= self._max_inflight:
            raise OverflowError(
                "in-flight read limit (%d) reached" % self._max_inflight
            )
        stop = self.active_stop()
        token = self._next_token
        self._next_token += 1
        command = "%d-data-read-memory-bytes 0x%x %d" % (token, address, size)
        pending = PendingRead(
            token=token,
            command=command,
            field_name=field_name,
            start=address,
            size=size,
            batch_id=batch_id,
            stop_id=stop.stop_id,
            stop_sequence=stop.sequence,
            thread_id=stop.thread_id,
            frame_addr=stop.frame_addr,
            frame_func=stop.frame_func,
        )
        self._inflight[token] = pending
        if batch_id is not None:
            self._batches.setdefault(batch_id, []).append(token)
        field_read = stop.fields.setdefault(
            field_name, FieldRead(name=field_name, start=address, size=size)
        )
        field_read.fragments.append(
            ReadFragment(
                token=token,
                start=address,
                end=address + size,
                covered=[],
                missing=[[address, address + size]],
                raw_bytes_hex="",
                status=EvidenceStatus.PENDING,
                thread_id=stop.thread_id,
                frame_addr=stop.frame_addr,
                frame_func=stop.frame_func,
                batch_id=batch_id,
                stop_id=stop.stop_id,
            )
        )
        return token, command

    def restart_batch(self, batch_id: str) -> List[int]:
        """Void still-pending reads of a batch that must be restarted.

        Already-settled reads are left untouched; only requests without an
        answer are marked voided.  The voided tokens are returned so callers
        can discard their late results without unblocking the new batch.
        """

        tokens = self._batches.pop(batch_id, [])
        voided: List[int] = []
        for token in tokens:
            pending = self._inflight.pop(token, None)
            if pending is None:
                continue
            voided.append(token)
            stop = self._stops[pending.stop_id]
            self._mark_pending_fragment(
                stop,
                pending,
                EvidenceStatus.VOIDED,
                error="batch %r restarted before read completed" % batch_id,
            )
        return voided

    # Explicit, descriptive alias used by callers that think in terms of
    # cancelling an abandoned batch rather than starting a new one.
    cancel_batch = restart_batch

    def on_record(self, record: Dict[str, Any]) -> List[ReadFragment]:
        """Feed one parsed GDB/MI record; return fragments settled by it.

        A single record is treated as a one-record batch.  Prefer
        :meth:`on_records` for records drained together, since a read result
        can be buffered in GDB ahead of the ``*running`` notification that
        actually invalidates it.
        """

        return self.on_records([record])

    def on_records(self, records: List[Dict[str, Any]]) -> List[ReadFragment]:
        """Process a batch of records drained from GDB in one pump.

        If the batch contains a lifecycle transition (resume or a new stop),
        every read still outstanding from the stop being left is voided
        *before* any buffered result records are settled.  This models the
        real target state rather than the order GDB chose to flush buffered
        output, so a result queued ahead of ``*running`` cannot be claimed by
        either the old or the new stop.
        """

        settled: List[ReadFragment] = []
        transition_index = self._first_transition_index(records)
        if transition_index is not None:
            transition = records[transition_index]
            if transition.get("message") == "stopped":
                # A new stop implies leaving the previous one first.
                self._leave_active_stop(transition)
                self._open_stop(transition)
            else:
                self._leave_active_stop(transition)
        for index, record in enumerate(records):
            if index == transition_index:
                continue
            record_type = record.get("type")
            if record_type == "notify" and record.get("message") == "stopped":
                self._open_stop(record)
            elif record_type in ("notify", "result") and record.get(
                "message"
            ) == "running":
                self._leave_active_stop(record)
            elif record_type == "result":
                settled.extend(self._settle_result(record))
        return settled

    @staticmethod
    def _first_transition_index(
        records: List[Dict[str, Any]],
    ) -> Optional[int]:
        for index, record in enumerate(records):
            message = record.get("message")
            if record.get("type") == "notify" and message in (
                "stopped",
                "running",
            ):
                return index
        return None

    def finalize_stop(self, stop_id: Optional[str] = None) -> StopEvidence:
        """Mark a stop finished once the caller stops pumping it."""

        target_id = stop_id or self._active_stop_id
        if target_id is None:
            raise RuntimeError("no stop to finalize")
        stop = self._stops[target_id]
        if stop.state == StopState.OPEN:
            stop.state = (
                StopState.COMPLETE
                if stop.fields
                and all(
                    field_read.status == EvidenceStatus.COMPLETE
                    for field_read in stop.fields.values()
                )
                else StopState.UNFINISHED
            )
        if self._active_stop_id == target_id:
            self._active_stop_id = None
        return stop

    def detach_stop(self, stop_id: str) -> StopEvidence:
        """Remove a finalized stop from live memory; its journal entry remains."""

        stop = self._stops[stop_id]
        if stop.state == StopState.OPEN:
            raise RuntimeError("cannot detach an open stop")
        if self._active_stop_id == stop_id:
            self._active_stop_id = None
        return self._stops.pop(stop_id)

    def _open_stop(self, record: Dict[str, Any]) -> None:
        if self._active_stop_id is not None:
            self._leave_active_stop(record)
        self._stop_counter += 1
        payload = record.get("payload") or {}
        frame = payload.get("frame") or {}
        stop_id = "stop-%04d" % self._stop_counter
        stop = StopEvidence(
            stop_id=stop_id,
            reason=payload.get("reason"),
            thread_id=_as_optional_str(payload.get("thread-id")),
            frame_addr=_as_optional_str(frame.get("addr")),
            frame_func=_as_optional_str(frame.get("func")),
            frame_file=_as_optional_str(frame.get("file")),
            frame_line=_as_optional_str(frame.get("line")),
            state=StopState.OPEN,
            sequence=self._stop_counter,
            raw_events=[_serializable(record)],
        )
        self._stops[stop_id] = stop
        self._active_stop_id = stop_id

    def _leave_active_stop(self, record: Dict[str, Any]) -> None:
        if self._active_stop_id is None:
            return
        stop = self._stops[self._active_stop_id]
        stop.raw_events.append(_serializable(record))
        pending_items = list(self._inflight.values())
        for pending in pending_items:
            if pending.stop_id != stop.stop_id:
                continue
            self._inflight.pop(pending.token, None)
            self._remove_batch_token(pending.batch_id, pending.token)
            self._mark_pending_fragment(
                stop,
                pending,
                EvidenceStatus.VOIDED,
                error="target resumed before read completed",
            )
        stop.state = StopState.UNFINISHED
        self._active_stop_id = None

    def _settle_result(self, record: Dict[str, Any]) -> List[ReadFragment]:
        token = record.get("token")
        if token is None:
            return []
        if token not in self._inflight:
            self._record_unknown_token_result(token, record)
            return []
        pending = self._inflight.pop(token)
        self._remove_batch_token(pending.batch_id, token)
        stop = self._stops[pending.stop_id]
        message = record.get("message")
        if message == "error":
            fragment = self._mark_pending_fragment(
                stop,
                pending,
                EvidenceStatus.FAILED,
                error=_extract_error(record),
            )
            return [fragment]
        if message != "done":
            fragment = self._mark_pending_fragment(
                stop,
                pending,
                EvidenceStatus.FAILED,
                error="unexpected MI result %r" % message,
            )
            return [fragment]
        return [self._apply_memory_result(stop, pending, record)]

    def _record_unknown_token_result(
        self, token: int, record: Dict[str, Any]
    ) -> None:
        payload = record.get("payload") or {}
        memory = payload.get("memory") or []
        covered: List[List[int]] = []
        hex_parts: List[str] = []
        start = None
        for chunk in memory:
            chunk_start = _parse_address(chunk.get("begin", "0x0"))
            hex_text = str(chunk.get("contents", "")).replace("\\x", "")
            length = len(hex_text) // 2
            if length <= 0:
                continue
            if start is None:
                start = chunk_start
            covered = _union_ranges(
                covered, [[chunk_start, chunk_start + length]]
            )
            hex_parts.append(hex_text)
        if start is None:
            start = 0
        end = max((rng_end for _, rng_end in covered), default=start)
        self._orphans.append(
            ReadFragment(
                token=token,
                start=start,
                end=end,
                covered=covered,
                missing=[],
                raw_bytes_hex="".join(hex_parts),
                status=EvidenceStatus.VOIDED,
                thread_id=None,
                frame_addr=None,
                frame_func=None,
                batch_id=None,
                stop_id=None,
                error="no in-flight read owns token %d; result not attributable"
                % token,
            )
        )

    def _apply_memory_result(
        self, stop: StopEvidence, pending: PendingRead, record: Dict[str, Any]
    ) -> ReadFragment:
        payload = record.get("payload") or {}
        memory = payload.get("memory") or []
        covered: List[List[int]] = []
        hex_parts: List[str] = []
        for chunk in memory:
            chunk_start = _parse_address(chunk.get("begin", "0x0"))
            hex_text = str(chunk.get("contents", "")).replace("\\x", "")
            length = len(hex_text) // 2
            chunk_end = chunk_start + length
            if length <= 0:
                continue
            covered = _union_ranges(covered, [[chunk_start, chunk_end]])
            hex_parts.append(hex_text)
        requested_end = pending.start + pending.size
        clipped = [
            [max(rng_start, pending.start), min(rng_end, requested_end)]
            for rng_start, rng_end in covered
            if rng_end > pending.start and rng_start < requested_end
        ]
        covered = _union_ranges([], clipped)
        missing = _invert_ranges(covered, pending.start, requested_end)
        status = EvidenceStatus.COMPLETE if not missing else EvidenceStatus.PARTIAL
        fragment = self._find_pending_fragment(stop, pending)
        fragment.covered = covered
        fragment.missing = missing
        fragment.raw_bytes_hex = "".join(hex_parts)
        fragment.status = status
        return fragment

    def _mark_pending_fragment(
        self,
        stop: StopEvidence,
        pending: PendingRead,
        status: EvidenceStatus,
        error: Optional[str] = None,
    ) -> ReadFragment:
        fragment = self._find_pending_fragment(stop, pending)
        fragment.status = status
        fragment.error = error
        return fragment

    def _find_pending_fragment(
        self, stop: StopEvidence, pending: PendingRead
    ) -> ReadFragment:
        field_read = stop.fields[pending.field_name]
        for fragment in field_read.fragments:
            if fragment.token == pending.token:
                return fragment
        raise KeyError("pending fragment for token %d not found" % pending.token)

    def _remove_batch_token(
        self, batch_id: Optional[str], token: int
    ) -> None:
        if batch_id is None or batch_id not in self._batches:
            return
        self._batches[batch_id] = [
            item for item in self._batches[batch_id] if item != token
        ]
        if not self._batches[batch_id]:
            del self._batches[batch_id]


def _parse_address(text: Any) -> int:
    return int(str(text), 16)


def _extract_error(record: Dict[str, Any]) -> str:
    payload = record.get("payload") or {}
    message = payload.get("msg")
    return str(message) if message is not None else "GDB returned an error"


def _as_optional_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    return str(value)


def _serializable(record: Dict[str, Any]) -> Dict[str, Any]:
    return dict(record)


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
