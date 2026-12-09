"""Append-only, re-openable persistence of stop-bound evidence.

Each stop is stored as one JSON object per line.  Re-saving a stop appends a
new revision; loading the file keeps the latest revision per ``stop_id`` so a
history re-opened after a crash still reports ``complete``, ``voided`` or
``unfinished`` accurately.  Nothing is ever written to the target: this journal
only describes reads performed through the debugger.
"""

import hashlib
import json
import os
import tempfile
from typing import Any, Dict, List, Optional

from pygdbmi.stop_evidence.models import (
    FieldRead,
    StopEvidence,
    StopState,
)


class HistoryJournal:
    def __init__(self, path: str) -> None:
        self.path = path

    def append_stop(self, stop: StopEvidence) -> None:
        document = self._build_document(stop)
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(document, sort_keys=True))
            handle.write("\n")

    def load(self) -> List[StopEvidence]:
        revisions: Dict[str, StopEvidence] = {}
        if not os.path.exists(self.path):
            return []
        with open(self.path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                document = json.loads(line)
                stop = StopEvidence.from_dict(document["stop"])
                revisions[stop.stop_id] = stop
        return [
            revisions[stop_id]
            for stop_id in sorted(
                revisions, key=lambda key: revisions[key].sequence
            )
        ]

    def state_summary(self) -> Dict[str, str]:
        return {stop.stop_id: stop.state.value for stop in self.load()}

    def rewrite(self, stops: List[StopEvidence]) -> None:
        """Atomically compact the journal (useful after detaching old stops)."""

        documents = [self._build_document(stop) for stop in stops]
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".journal-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for document in documents:
                    handle.write(json.dumps(document, sort_keys=True))
                    handle.write("\n")
            os.replace(tmp_path, self.path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    @staticmethod
    def digest(stop: StopEvidence) -> str:
        hasher = hashlib.sha256()
        for field_name in sorted(stop.fields):
            field_read = stop.fields[field_name]
            hasher.update(field_name.encode("utf-8"))
            hasher.update(field_read.raw_bytes_hex.encode("ascii"))
        for fragment in stop.orphan_fragments:
            hasher.update(fragment.raw_bytes_hex.encode("ascii"))
        return hasher.hexdigest()

    def _build_document(self, stop: StopEvidence) -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "digest_sha256": self.digest(stop),
            "stop": stop.to_dict(),
        }


def field_value(field_read: FieldRead) -> Optional[bytes]:
    """Return the raw bytes of a complete field, else ``None``."""

    if field_read.missing:
        return None
    return bytes.fromhex(field_read.raw_bytes_hex)


def is_terminal_state(state: StopState) -> bool:
    return state in (StopState.COMPLETE, StopState.VOIDED, StopState.UNFINISHED)
