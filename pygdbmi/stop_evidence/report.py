"""Human/JSON reports built strictly from stop-attributed evidence."""

from typing import Any, Dict, List

from pygdbmi.stop_evidence.journal import HistoryJournal, field_value
from pygdbmi.stop_evidence.models import EvidenceStatus, StopEvidence


def build_row(stop: StopEvidence) -> Dict[str, Any]:
    """Return one report row for a single, real stop event."""

    fields: Dict[str, Any] = {}
    for name, field_read in sorted(stop.fields.items()):
        raw = field_value(field_read)
        fields[name] = {
            "status": field_read.status.value,
            "address": "0x%x" % field_read.start,
            "size": field_read.size,
            "covered": [_hex_range(*rng) for rng in field_read.covered],
            "missing": [_hex_range(*rng) for rng in field_read.missing],
            "raw_bytes_hex": field_read.raw_bytes_hex,
            "value_int": _unsigned_int(raw) if raw is not None else None,
            "fragments": [fragment.token for fragment in field_read.fragments],
            "co_stop": stop.stop_id,
            "co_thread": stop.thread_id,
            "co_frame_addr": stop.frame_addr,
            "co_frame_func": stop.frame_func,
        }
    return {
        "stop_id": stop.stop_id,
        "sequence": stop.sequence,
        "state": stop.state.value,
        "reason": stop.reason,
        "thread_id": stop.thread_id,
        "frame": {
            "addr": stop.frame_addr,
            "func": stop.frame_func,
            "file": stop.frame_file,
            "line": stop.frame_line,
        },
        "fields": fields,
        "voided_fragments": [
            {
                "token": fragment.token,
                "error": fragment.error,
                "missing": [_hex_range(*rng) for rng in fragment.missing],
            }
            for fragment in _field_fragments(stop)
            if fragment.status == EvidenceStatus.VOIDED
        ],
        "digest_sha256": HistoryJournal.digest(stop),
    }


def build_report(stops: List[StopEvidence]) -> Dict[str, Any]:
    rows = [build_row(stop) for stop in stops]
    return {
        "schema_version": 1,
        "stop_count": len(rows),
        "rows": rows,
        "attribution_rule": (
            "every fragment carries the stop_id active when its read was "
            "issued; fragments settling after a resume are voided and never "
            "merged into a different stop"
        ),
    }


def render_text_report(stops: List[StopEvidence]) -> str:
    lines: List[str] = []
    for stop in stops:
        lines.append(
            "%s seq=%d state=%s reason=%s thread=%s %s %s"
            % (
                stop.stop_id,
                stop.sequence,
                stop.state.value,
                stop.reason,
                stop.thread_id,
                stop.frame_func,
                stop.frame_addr,
            )
        )
        for name, field_read in sorted(stop.fields.items()):
            missing = ",".join(_hex_range(*rng) for rng in field_read.missing)
            lines.append(
                "  - %s: status=%s bytes=%s missing=[%s]"
                % (
                    name,
                    field_read.status.value,
                    field_read.raw_bytes_hex or "-",
                    missing,
                )
            )
    return "\n".join(lines)


def _field_fragments(stop: StopEvidence):
    for field_read in stop.fields.values():
        for fragment in field_read.fragments:
            yield fragment


def _hex_range(start: int, end: int) -> str:
    return "0x%x-0x%x" % (start, end)


def _unsigned_int(raw: bytes) -> int:
    return int.from_bytes(raw, byteorder="little", signed=False)
