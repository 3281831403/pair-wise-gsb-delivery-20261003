"""Read-only GDB session wrapper built on top of :class:`GdbController`.

The adapter owns the pumping loop but performs no target mutation itself.
Evidence reads go through a strict allow-list of inspection commands; any
request that could write memory, alter registers or change the inferior flow is
rejected with :class:`ReadOnlyViolation` before reaching GDB.  Session control
(run/continue/interrupt) is intentionally separate from evidence reads so the
"no writes to the guest" guarantee applies to every value captured here.
"""

import time
from typing import Any, Dict, List, Optional

from pygdbmi.gdbcontroller import GdbController
from pygdbmi.stop_evidence.coordinator import StopCoordinator
from pygdbmi.stop_evidence.journal import HistoryJournal
from pygdbmi.stop_evidence.models import (
    EvidenceStatus,
    ReadOnlyViolation,
    StopEvidence,
    StopState,
)


# Every evidence command must be a pure inspection command.  Anything not
# matching one of these prefixes is refused up-front.
_READ_ONLY_COMMANDS = (
    "-data-evaluate-expression",
    "-data-list-register-names",
    "-data-list-register-values",
    "-data-read-memory",
    "-data-read-memory-bytes",
    "-file-list-exec-source-files",
    "-stack-info-frame",
    "-symbol-info-functions",
    "-symbol-info-variables",
    "-thread-info",
    "-thread-list-ids",
    "-var-create",
    "-var-evaluate-expression",
    "-var-info-path-expression",
    "-var-list-children",
    "-var-show-attributes",
    "-var-show-format",
)

class ReadOnlyGdbSession:
    def __init__(
        self,
        gdb: Optional[GdbController] = None,
        journal: Optional[HistoryJournal] = None,
        max_inflight: int = 64,
        pump_timeout_sec: float = 0.2,
    ) -> None:
        self.gdb = gdb if gdb is not None else GdbController()
        self.journal = journal
        self.coordinator = StopCoordinator(max_inflight=max_inflight)
        self.pump_timeout_sec = pump_timeout_sec
        self._persisted: set = set()

    def read_field(
        self,
        field_name: str,
        address: int,
        size: int,
        batch_id: Optional[str] = None,
    ) -> int:
        """Schedule a read-only memory fetch bound to the current stop."""

        token, command = self.coordinator.request_memory_read(
            field_name, address, size, batch_id=batch_id
        )
        self._send_read_command(command)
        return token

    def restart_batch(self, batch_id: str) -> List[int]:
        """Void a batch's pending reads so a fresh batch can replace it."""

        return self.coordinator.cancel_batch(batch_id)

    def pump(self, timeout_sec: Optional[float] = None) -> List[Dict[str, Any]]:
        """Drain currently available GDB records without blocking a new batch."""

        effective_timeout = (
            self.pump_timeout_sec if timeout_sec is None else timeout_sec
        )
        records = self.gdb.get_gdb_response(
            timeout_sec=effective_timeout,
            raise_error_on_timeout=False,
        )
        self.coordinator.on_records(records)
        self._persist_finalized_stops()
        return records

    def wait_for_token(
        self, token: int, timeout_sec: float = 1.0
    ) -> StopEvidence:
        """Pump until a specific token settles or the stop moves on."""

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            self.pump(timeout_sec=min(0.1, max(0.0, deadline - time.monotonic())))
            stop = self._stop_for_token(token)
            if stop is not None and self._token_settled(stop, token):
                return stop
        raise TimeoutError("token %d did not settle within timeout" % token)

    def wait_for_stop(self, timeout_sec: float = 1.0) -> StopEvidence:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            self.pump(timeout_sec=min(0.1, max(0.0, deadline - time.monotonic())))
            if self.coordinator.active_stop_id is not None:
                return self.coordinator.active_stop()
        raise TimeoutError("target did not stop within timeout")

    def finish_active_stop(self) -> StopEvidence:
        stop = self.coordinator.finalize_stop()
        self._persist(stop)
        return stop

    def detach(self, stop_id: str) -> None:
        """Release a finalized stop's live memory, keeping its journal entry."""

        stop = self.coordinator.detach_stop(stop_id)
        if self.journal is not None:
            self._persist(stop)

    def history(self) -> List[StopEvidence]:
        if self.journal is None:
            return []
        return self.journal.load()

    def close(self) -> None:
        for stop in self.coordinator.stops():
            if stop.state == StopState.OPEN:
                self.coordinator.finalize_stop(stop.stop_id)
            self._persist(stop)
        self.gdb.exit()

    def _send_read_command(self, command: str) -> None:
        _ensure_read_only(command)
        self.gdb.write(command, read_response=False)

    def _persist_finalized_stops(self) -> None:
        if self.journal is None:
            return
        for stop in self.coordinator.stops():
            if stop.state != StopState.OPEN:
                self._persist(stop)

    def _persist(self, stop: StopEvidence) -> None:
        if self.journal is None:
            return
        revision_key = (stop.stop_id, stop.state.value, self.journal.digest(stop))
        if revision_key in self._persisted:
            return
        self.journal.append_stop(stop)
        self._persisted.add(revision_key)

    def _stop_for_token(self, token: int) -> Optional[StopEvidence]:
        for stop in self.coordinator.stops():
            for field_read in stop.fields.values():
                if any(fragment.token == token for fragment in field_read.fragments):
                    return stop
            if any(
                fragment.token == token for fragment in stop.orphan_fragments
            ):
                return stop
        return None

    @staticmethod
    def _token_settled(stop: StopEvidence, token: int) -> bool:
        for field_read in stop.fields.values():
            for fragment in field_read.fragments:
                if fragment.token != token:
                    continue
                return fragment.status != EvidenceStatus.PENDING
        return token in {fragment.token for fragment in stop.orphan_fragments}


def _ensure_read_only(command: str) -> None:
    stripped = command.strip()
    # An optional MI token prefixes the command, e.g. "7-data-read-memory-bytes".
    tokenless = stripped.lstrip("0123456789")
    if not tokenless.startswith("-"):
        raise ReadOnlyViolation(
            "only MI inspection commands are allowed: %r" % command
        )
    if not any(
        tokenless.startswith(prefix) for prefix in _READ_ONLY_COMMANDS
    ):
        raise ReadOnlyViolation(
            "command is not on the read-only allow-list: %r" % command
        )
    lowered = tokenless.lower()
    if "=" in lowered.split(maxsplit=1)[0]:
        raise ReadOnlyViolation(
            "assignment through the debugger is refused: %r" % command
        )
