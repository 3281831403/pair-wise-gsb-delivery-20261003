"""Evidence-preserving reports for repeated ELF call traces.

The module keeps three kinds of evidence separate:

* runtime records, which preserve run identity and capture order;
* static ELF/DWARF image locations, which preserve exact return-address
  offsets and report the available precision;
* static candidate call sites, which are hypotheses unless a record proves
  that one of them was entered.

Recording is intentionally stream-oriented and performs no ELF parsing on the
observation path.  All expensive image resolution happens while building the
offline report.
"""

from __future__ import annotations

import bisect
import json
import os
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any, BinaryIO

from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile

SCHEMA_NAME = "elf-call-trace"
SCHEMA_VERSION = 1

# A diagnostic file for one replay round is bounded to one MiB.  Recorders use
# this as a hard ceiling; loaders report a violation instead of silently
# treating an over-limit file as complete evidence.
MAX_RUN_RECORD_BYTES = 1024 * 1024

CALL_RECORD_TYPES = {
    "call",
    "call_enter",
    "read_call",
    "measurement_read",
    "shared_read",
}


class TraceReportError(Exception):
    """Base class for trace-record and report errors."""


class TraceRecordError(TraceReportError):
    """A trace record cannot be encoded or decoded."""


def format_address(address: int | None) -> str | None:
    if address is None:
        return None
    return f"0x{address:x}"


def parse_optional_int(value: Any) -> int | None:
    """Parse an address/counter represented as an int or numeric string."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text, 0)
        except ValueError as exc:
            raise TraceRecordError(f"Invalid integer value: {value!r}") from exc
    raise TraceRecordError(f"Invalid integer value: {value!r}")


def coerce_record_value(value: Any) -> Any:
    """Normalize numeric-looking scalar values while preserving opaque values."""
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return int(text, 0)
            except ValueError:
                return value
    return value


def address_from_field(value: Any) -> int | None:
    if isinstance(value, dict):
        for key in ("address", "value", "pc", "addr"):
            if key in value and value[key] is not None:
                return parse_optional_int(value[key])
        return None
    return parse_optional_int(value)


def _first_field(obj: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in obj and obj[name] is not None:
            return obj[name]
    return None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


@dataclass(frozen=True)
class ReportIssue:
    code: str
    message: str
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "line": self.line,
        }


@dataclass
class CallRecord:
    """One observed entry/call occurrence.

    ``order_index`` is the zero-based position in the source diagnostic file.
    It is the authoritative capture order when sequence numbers are absent or
    duplicated.  Distinct records with identical addresses and return values
    remain separate objects.
    """

    run_id: str
    order_index: int
    sequence: int | None = None
    line_number: int | None = None
    callee_address: int | None = None
    return_address: int | None = None
    return_value: Any = None
    source_id: str | None = None
    timestamp_ns: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def occurrence_id(self) -> str:
        identity = self.sequence if self.sequence is not None else self.order_index + 1
        line = self.line_number if self.line_number is not None else self.order_index + 1
        return f"{self.run_id}:line-{line}:seq-{identity}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "order": self.order_index + 1,
            "sequence": self.sequence,
            "line_number": self.line_number,
            "occurrence_id": self.occurrence_id(),
            "callee_address": format_address(self.callee_address),
            "callee_address_int": self.callee_address,
            "return_address": format_address(self.return_address),
            "return_address_int": self.return_address,
            "return_value": self.return_value,
            "return_value_hex": format_address(self.return_value)
            if isinstance(self.return_value, int) and not isinstance(self.return_value, bool)
            else None,
            "source_id": self.source_id,
            "timestamp_ns": self.timestamp_ns,
            **self.extra,
        }


@dataclass
class TraceRun:
    run_id: str
    source_path: str | None
    calls: list[CallRecord]
    header: dict[str, Any]
    issues: list[ReportIssue]
    diagnostic_bytes: int = 0
    max_bytes: int = MAX_RUN_RECORD_BYTES
    limit_reached: bool = False

    @property
    def evidence_complete(self) -> bool:
        return (
            not self.limit_reached
            and self.diagnostic_bytes <= self.max_bytes
            and not any(issue.code == "invalid_json" for issue in self.issues)
        )


@dataclass(frozen=True)
class CallCandidate:
    candidate_id: str
    source_file: str | None = None
    source_line: int | None = None
    call_address: int | None = None
    return_address: int | None = None
    caller_symbol: str | None = None
    callee_symbol: str | None = None
    note: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CallCandidate":
        candidate_id = _text(_first_field(data, "candidate_id", "id", "name"))
        if not candidate_id:
            raise TraceRecordError("A static candidate requires candidate_id or id")
        return cls(
            candidate_id=candidate_id,
            source_file=_text(_first_field(data, "source_file", "file")),
            source_line=parse_optional_int(_first_field(data, "source_line", "line")),
            call_address=address_from_field(_first_field(data, "call_address", "call_addr")),
            return_address=address_from_field(
                _first_field(data, "return_address", "return_addr", "lr")
            ),
            caller_symbol=_text(_first_field(data, "caller_symbol", "caller", "symbol")),
            callee_symbol=_text(_first_field(data, "callee_symbol", "callee")),
            note=_text(data.get("note")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "call_address": format_address(self.call_address),
            "call_address_int": self.call_address,
            "return_address": format_address(self.return_address),
            "return_address_int": self.return_address,
            "caller_symbol": self.caller_symbol,
            "callee_symbol": self.callee_symbol,
            "note": self.note,
        }


@dataclass(frozen=True)
class ImageLocation:
    image_path: str
    address: int | None
    precision: str
    section: str | None = None
    file_offset: int | None = None
    symbol: str | None = None
    symbol_address: int | None = None
    symbol_offset: int | None = None
    symbol_size: int | None = None
    source_file: str | None = None
    source_line: int | None = None
    source_column: int | None = None
    load_bias: int = 0
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "image_path": self.image_path,
            "address": format_address(self.address),
            "address_int": self.address,
            "precision": self.precision,
            "section": self.section,
            "file_offset": format_address(self.file_offset)
            if self.file_offset is not None
            else None,
            "file_offset_int": self.file_offset,
            "symbol": self.symbol,
            "symbol_address": format_address(self.symbol_address),
            "symbol_address_int": self.symbol_address,
            "symbol_offset": format_address(self.symbol_offset)
            if self.symbol_offset is not None
            else None,
            "symbol_offset_int": self.symbol_offset,
            "symbol_size": self.symbol_size,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "source_column": self.source_column,
            "load_bias": format_address(self.load_bias),
            "notes": list(self.notes),
        }


@dataclass
class TraceReport:
    image: str | None
    runs: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    cross_run: dict[str, Any]
    warnings: list[str]
    schema: str = SCHEMA_NAME
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "image": self.image,
            "runs": self.runs,
            "candidates": self.candidates,
            "cross_run": self.cross_run,
            "warnings": self.warnings,
        }

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(
            self.to_dict(), ensure_ascii=False, indent=indent, sort_keys=False
        )


def _call_from_object(
    obj: dict[str, Any],
    *,
    line_number: int,
    order_index: int,
    fallback_run_id: str,
) -> CallRecord:
    run_id = _text(_first_field(obj, "run_id", "run")) or fallback_run_id
    sequence = parse_optional_int(_first_field(obj, "sequence", "seq", "order_sequence"))
    timestamp = parse_optional_int(
        _first_field(obj, "timestamp_ns", "timestamp", "ts", "time_ns")
    )
    callee = address_from_field(
        _first_field(
            obj,
            "callee_address",
            "callee_addr",
            "callee",
            "target_address",
            "called_address",
        )
    )
    return_address = address_from_field(
        _first_field(
            obj,
            "return_address",
            "return_addr",
            "return_address_int",
            "lr",
            "link_register",
            "caller_return_address",
        )
    )
    return_value = coerce_record_value(
        _first_field(obj, "return_value", "result", "read_value", "value", "retval")
    )
    source_id = _text(
        _first_field(obj, "source_id", "source", "entry_source", "caller_source", "site")
    )

    known = {
        "type",
        "record_type",
        "schema",
        "schema_version",
        "run_id",
        "run",
        "sequence",
        "seq",
        "order_sequence",
        "line_number",
        "timestamp_ns",
        "timestamp",
        "ts",
        "time_ns",
        "callee_address",
        "callee_addr",
        "callee",
        "target_address",
        "called_address",
        "return_address",
        "return_addr",
        "return_address_int",
        "lr",
        "link_register",
        "caller_return_address",
        "return_value",
        "result",
        "read_value",
        "value",
        "retval",
        "source_id",
        "source",
        "entry_source",
        "caller_source",
        "site",
    }
    extra = {key: value for key, value in obj.items() if key not in known}
    return CallRecord(
        run_id=run_id,
        order_index=order_index,
        sequence=sequence,
        line_number=line_number,
        callee_address=callee,
        return_address=return_address,
        return_value=return_value,
        source_id=source_id,
        timestamp_ns=timestamp,
        extra=extra,
    )


def load_trace_file(
    path: str | Path,
    *,
    max_bytes: int = MAX_RUN_RECORD_BYTES,
) -> TraceRun:
    """Load one JSONL/NDJSON replay-round diagnostic file.

    Malformed lines become issues and do not prevent later confirmed records
    from being reported.  The file's line order is retained as capture order.
    """
    file_path = Path(path)
    run = TraceRun(
        run_id=file_path.stem,
        source_path=str(file_path),
        calls=[],
        header={},
        issues=[],
        max_bytes=max_bytes,
    )

    with file_path.open("rb") as stream:
        for line_number, raw_line in enumerate(stream, start=1):
            run.diagnostic_bytes += len(raw_line)
            if not raw_line.strip():
                continue

            try:
                obj = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                run.issues.append(
                    ReportIssue(
                        code="invalid_json",
                        message=f"Cannot decode diagnostic line: {exc}",
                        line=line_number,
                    )
                )
                continue

            if not isinstance(obj, dict):
                run.issues.append(
                    ReportIssue(
                        code="invalid_record",
                        message="Diagnostic record must be a JSON object",
                        line=line_number,
                    )
                )
                continue

            record_type = str(obj.get("type") or obj.get("record_type") or "call")
            if record_type in {"run", "run_header", "header", "metadata"}:
                run.header.update(obj)
                declared_run_id = _text(_first_field(obj, "run_id", "id"))
                if declared_run_id:
                    run.run_id = declared_run_id
                declared_limit = parse_optional_int(
                    _first_field(obj, "record_limit_bytes", "max_bytes", "max_record_bytes")
                )
                if declared_limit is not None:
                    run.max_bytes = min(max_bytes, declared_limit)
                continue

            if record_type in {"limit", "truncation", "record_limit"}:
                run.limit_reached = True
                run.issues.append(
                    ReportIssue(
                        code="record_limit_marker",
                        message="Recorder reached its per-run diagnostic byte limit",
                        line=line_number,
                    )
                )
                continue

            is_call_type = record_type in CALL_RECORD_TYPES
            has_address = any(
                key in obj
                for key in (
                    "callee_address",
                    "callee_addr",
                    "callee",
                    "target_address",
                    "called_address",
                    "return_address",
                    "return_addr",
                    "lr",
                    "link_register",
                )
            )
            if not is_call_type and not has_address:
                run.issues.append(
                    ReportIssue(
                        code="unknown_record_type",
                        message=f"Unrecognized diagnostic record type {record_type!r}",
                        line=line_number,
                    )
                )
                continue

            try:
                call = _call_from_object(
                    obj,
                    line_number=line_number,
                    order_index=len(run.calls),
                    fallback_run_id=run.run_id,
                )
            except TraceRecordError as exc:
                run.issues.append(
                    ReportIssue(
                        code="invalid_record_fields",
                        message=str(exc),
                        line=line_number,
                    )
                )
                continue

            if call.run_id != run.run_id and run.header.get("run_id"):
                run.issues.append(
                    ReportIssue(
                        code="run_id_mismatch",
                        message=(
                            f"Record run_id {call.run_id!r} does not match run "
                            f"header {run.run_id!r}; retaining record identity"
                        ),
                        line=line_number,
                    )
                )
            run.calls.append(call)

    if run.diagnostic_bytes > run.max_bytes:
        run.issues.append(
            ReportIssue(
                code="record_size_limit_exceeded",
                message=(
                    f"Diagnostic file is {run.diagnostic_bytes} bytes; "
                    f"the per-run limit is {run.max_bytes} bytes"
                ),
            )
        )
    return run


def load_trace_paths(paths: list[str | Path]) -> list[TraceRun]:
    """Load explicit files and JSONL files beneath directories."""
    runs: list[TraceRun] = []
    for raw_path in paths:
        path = Path(raw_path)
        if path.is_dir():
            children = sorted(
                child
                for child in path.iterdir()
                if child.is_file() and child.suffix.lower() in {".jsonl", ".ndjson"}
            )
            if not children:
                raise TraceRecordError(f"No .jsonl/.ndjson records found in {path}")
            runs.extend(load_trace_file(child) for child in children)
        elif path.is_file():
            runs.append(load_trace_file(path))
        else:
            raise TraceRecordError(f"Trace record path does not exist: {path}")
    if not runs:
        raise TraceRecordError("No trace records were supplied")
    return runs


def load_candidates(path: str | Path) -> list[CallCandidate]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        items = data.get("candidates") or data.get("sites") or []
    elif isinstance(data, list):
        items = data
    else:
        raise TraceRecordError("Candidate file must contain a list or {'candidates': [...]}")
    return [CallCandidate.from_dict(item) for item in items]


class TraceRecorder:
    """Append compact JSONL call records with a hard per-run byte budget.

    The recorder only serializes scalar event data and performs buffered I/O.
    It never opens the ELF or resolves symbols, keeping observation overhead
    proportional to the number of recorded calls.
    """

    def __init__(
        self,
        path: str | Path,
        run_id: str,
        *,
        image: str | Path | None = None,
        max_bytes: int = MAX_RUN_RECORD_BYTES,
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if max_bytes > MAX_RUN_RECORD_BYTES:
            raise ValueError(f"max_bytes cannot exceed {MAX_RUN_RECORD_BYTES}")
        self.path = Path(path)
        self.run_id = run_id
        self.max_bytes = max_bytes
        self._stream: BinaryIO = self.path.open("wb")
        self._bytes_written = 0
        self._sequence = 0
        self.recorded_count = 0
        self.dropped_count = 0
        self.limit_reached = False
        self._write_json(
            {
                "type": "run",
                "schema": SCHEMA_NAME,
                "schema_version": SCHEMA_VERSION,
                "run_id": run_id,
                "image": str(image) if image is not None else None,
                "record_limit_bytes": max_bytes,
            }
        )

    def _write_raw(self, payload: bytes) -> None:
        self._stream.write(payload)
        self._bytes_written += len(payload)

    def _write_json(self, obj: dict[str, Any]) -> None:
        payload = (
            json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            + b"\n"
        )
        if self._bytes_written + len(payload) > self.max_bytes:
            raise TraceRecordError(
                "Diagnostic header/control record exceeds the per-run byte limit"
            )
        self._write_raw(payload)

    def _write_limit_marker(self, next_sequence: int) -> None:
        marker = {
            "type": "limit",
            "reason": "maximum_diagnostic_bytes",
            "sequence": next_sequence,
            "bytes_limit": self.max_bytes,
            "bytes_written": self._bytes_written,
        }
        payload = (
            json.dumps(marker, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            + b"\n"
        )
        if self._bytes_written + len(payload) <= self.max_bytes:
            self._write_raw(payload)
            return
        minimal = b'{"type":"limit"}\n'
        if self._bytes_written + len(minimal) <= self.max_bytes:
            self._write_raw(minimal)

    def record_call(
        self,
        *,
        callee_address: int | str | None = None,
        return_address: int | str | None = None,
        return_value: Any = None,
        source_id: str | None = None,
        timestamp_ns: int | None = None,
        **extra: Any,
    ) -> bool:
        """Record one call occurrence.

        Returns ``True`` when the event was retained.  Once the byte budget is
        exhausted, later calls are dropped and a limit marker is written.
        """
        if self.limit_reached:
            self.dropped_count += 1
            return False

        next_sequence = self._sequence + 1
        event: dict[str, Any] = {
            "type": "call",
            "schema": SCHEMA_NAME,
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
            "sequence": next_sequence,
        }
        callee = address_from_field(callee_address)
        ret_addr = address_from_field(return_address)
        if callee is not None:
            event["callee_address"] = callee
        if ret_addr is not None:
            event["return_address"] = ret_addr
        if return_value is not None:
            event["return_value"] = coerce_record_value(return_value)
        if source_id is not None:
            event["source_id"] = source_id
        if timestamp_ns is not None:
            event["timestamp_ns"] = timestamp_ns
        for key, value in extra.items():
            if value is not None:
                event[key] = value

        payload = (
            json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            + b"\n"
        )
        if self._bytes_written + len(payload) > self.max_bytes:
            self.limit_reached = True
            self.dropped_count += 1
            self._write_limit_marker(next_sequence)
            return False

        self._write_raw(payload)
        self._sequence = next_sequence
        self.recorded_count += 1
        return True

    def flush(self) -> None:
        self._stream.flush()

    def close(self) -> None:
        if not self._stream.closed:
            self._stream.close()

    def __enter__(self) -> "TraceRecorder":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


@dataclass(frozen=True)
class _SymbolRef:
    name: str
    value: int
    size: int
    type: str | None


@dataclass(frozen=True)
class _LineRow:
    address: int
    source_file: str | None
    line: int | None
    column: int | None
    end_sequence: bool


class ImageResolver:
    """Resolve runtime/image addresses using the existing pyelftools API."""

    def __init__(self, image_path: str | Path) -> None:
        self.image_path = str(image_path)
        self._stream: BinaryIO = Path(self.image_path).open("rb")
        try:
            self.elf = ELFFile(self._stream)
        except Exception:
            self._stream.close()
            raise
        self._symbols = self._build_symbols()
        self._line_rows: list[_LineRow] | None = None
        self._line_addresses: list[int] = []
        self._line_error: str | None = None

    def _build_symbols(self) -> list[_SymbolRef]:
        symbols: list[_SymbolRef] = []
        for section_name in (".symtab", ".dynsym"):
            section = self.elf.get_section_by_name(section_name)
            if section is None:
                continue
            for symbol in section.iter_symbols():
                value = int(symbol["st_value"])
                name = symbol.name
                shndx = symbol["st_shndx"]
                if not value or not name or shndx == "SHN_UNDEF" or shndx == 0:
                    continue
                symbols.append(
                    _SymbolRef(
                        name=name,
                        value=value,
                        size=int(symbol["st_size"] or 0),
                        type=symbol["st_info"]["type"],
                    )
                )
        return symbols

    def _section_for(self, address: int) -> str | None:
        for section in self.elf.iter_sections():
            section_address = int(section["sh_addr"])
            section_size = int(section["sh_size"])
            if section_address and section_size and (
                section_address <= address < section_address + section_size
            ):
                return section.name
        return None

    def _file_offset_for(self, address: int) -> int | None:
        try:
            offsets = list(self.elf.address_offsets(address, 1))
        except ELFError:
            return None
        return offsets[0] if offsets else None

    def _symbol_for(self, address: int) -> _SymbolRef | None:
        containing: list[_SymbolRef] = []
        preceding: list[_SymbolRef] = []
        for symbol in self._symbols:
            if symbol.value > address:
                continue
            preceding.append(symbol)
            if symbol.size > 0 and address < symbol.value + symbol.size:
                containing.append(symbol)

        if containing:
            return max(
                containing,
                key=lambda symbol: (
                    symbol.value,
                    -symbol.size,
                    1 if symbol.type == "STT_FUNC" else 0,
                ),
            )
        if preceding:
            return max(
                preceding,
                key=lambda symbol: (
                    symbol.value,
                    1 if symbol.type == "STT_FUNC" else 0,
                    symbol.size,
                ),
            )
        return None

    def _ensure_line_index(self) -> None:
        if self._line_rows is not None:
            return
        rows: list[_LineRow] = []
        try:
            has_debug = self.elf.has_section(".debug_info") or self.elf.has_section(
                ".zdebug_info"
            )
            if has_debug:
                dwarf = self.elf.get_dwarf_info()
                for cu in dwarf.iter_CUs():
                    line_program = dwarf.line_program_for_CU(cu)
                    if line_program is None:
                        continue
                    version = int(line_program.header["version"])
                    file_delta = 1 if version < 5 else 0
                    for entry in line_program.get_entries():
                        state = entry.state
                        if state is None:
                            continue
                        source_file = None
                        try:
                            if version < 5:
                                index = state.file - file_delta
                                file_entry = line_program["file_entry"][index]
                                raw_name = file_entry["name"]
                            else:
                                file_names = line_program.header["file_names"]
                                file_entry = file_names[state.file - file_delta]
                                raw_name = file_entry.get("name")
                            source_file = _text(raw_name)
                        except (IndexError, KeyError, TypeError, AttributeError):
                            source_file = None
                        rows.append(
                            _LineRow(
                                address=int(state.address),
                                source_file=source_file,
                                line=int(state.line) if state.line is not None else None,
                                column=int(state.column) if state.column else None,
                                end_sequence=bool(state.end_sequence),
                            )
                        )
        except Exception as exc:  # A malformed line table must not hide symbol evidence.
            self._line_error = f"{type(exc).__name__}: {exc}"

        rows.sort(key=lambda row: row.address)
        self._line_rows = rows
        self._line_addresses = [row.address for row in rows]

    def _line_for(self, address: int) -> _LineRow | None:
        self._ensure_line_index()
        if not self._line_rows:
            return None
        index = bisect.bisect_right(self._line_addresses, address) - 1
        if index < 0:
            return None
        row = self._line_rows[index]
        if row.end_sequence:
            return None
        return row

    def resolve(
        self,
        address: int | None,
        *,
        load_bias: int = 0,
    ) -> ImageLocation:
        if address is None:
            return ImageLocation(
                image_path=self.image_path,
                address=None,
                precision="address",
                notes=("Record does not contain a return address.",),
            )

        image_address = address - load_bias
        section = self._section_for(image_address)
        file_offset = self._file_offset_for(image_address)
        symbol = self._symbol_for(image_address)
        line_row = self._line_for(image_address)
        notes: list[str] = []
        if self._line_error:
            notes.append(f"DWARF line resolution failed: {self._line_error}")
        if load_bias:
            notes.append(
                f"Runtime address {format_address(address)} minus load bias "
                f"{format_address(load_bias)} maps to image address "
                f"{format_address(image_address)}"
            )

        source_file = None
        source_line = None
        source_column = None
        if line_row is not None and line_row.line is not None:
            precision = "source-line"
            source_file = line_row.source_file
            source_line = line_row.line
            source_column = line_row.column or None
        elif symbol is not None:
            precision = "symbol"
            notes.append("源码行信息不可用；当前仅能确认符号级精度")
        else:
            precision = "address"
            notes.append("未找到包含该地址的符号或源码行；仅能确认映像地址")

        offset = image_address - symbol.value if symbol is not None else None
        if symbol is not None and symbol.size > 0 and offset is not None:
            if offset < 0 or offset >= symbol.size:
                notes.append(
                    f"Return-address offset {format_address(offset)} is outside "
                    f"{symbol.name} size {symbol.size} bytes"
                )

        return ImageLocation(
            image_path=self.image_path,
            address=image_address,
            precision=precision,
            section=section,
            file_offset=file_offset,
            symbol=symbol.name if symbol is not None else None,
            symbol_address=symbol.value if symbol is not None else None,
            symbol_offset=offset,
            symbol_size=symbol.size if symbol is not None else None,
            source_file=source_file,
            source_line=source_line,
            source_column=source_column,
            load_bias=load_bias,
            notes=tuple(notes),
        )

    def close(self) -> None:
        self._stream.close()

    def __enter__(self) -> "ImageResolver":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


def _same_source_file(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    left_norm = os.path.normcase(os.path.normpath(left))
    right_norm = os.path.normcase(os.path.normpath(right))
    return left_norm == right_norm or os.path.basename(left_norm) == os.path.basename(
        right_norm
    )


def attribute_call(
    call: CallRecord,
    location: ImageLocation | None,
    candidates: list[CallCandidate],
    load_bias: int = 0,
) -> dict[str, Any]:
    """Attribute one observed call without inferring unproven candidates."""
    if call.source_id is not None:
        matches = [candidate for candidate in candidates if candidate.candidate_id == call.source_id]
        if len(matches) == 1:
            candidate = matches[0]
            if (
                candidate.return_address is not None
                and call.return_address is not None
                and call.return_address - load_bias != candidate.return_address
            ):
                return {
                    "status": "conflict",
                    "candidate_id": candidate.candidate_id,
                    "evidence": "runtime-source-id",
                    "reason": (
                        "Runtime source identifier names the candidate, but its "
                        "return address does not match the static candidate address"
                    ),
                }
            return {
                "status": "confirmed",
                "candidate_id": candidate.candidate_id,
                "evidence": "runtime-source-id",
                "reason": "Run record explicitly identifies this entry source",
            }
        if not matches:
            return {
                "status": "confirmed",
                "candidate_id": call.source_id,
                "evidence": "runtime-source-id",
                "reason": "Run record explicitly identifies this entry source; no matching static candidate file entry",
            }
        return {
            "status": "ambiguous",
            "candidate_id": None,
            "evidence": "runtime-source-id",
            "reason": (
                f"Source identifier {call.source_id!r} matches multiple static candidates"
            ),
            "candidate_ids": [candidate.candidate_id for candidate in matches],
        }

    matches: dict[str, str] = {}
    for candidate in candidates:
        if (
            candidate.return_address is not None
            and call.return_address is not None
            and call.return_address - load_bias == candidate.return_address
        ):
            matches[candidate.candidate_id] = "exact-return-address"
            continue

        call_address = parse_optional_int(call.extra.get("call_address"))
        if (
            candidate.call_address is not None
            and call_address is not None
            and call_address - load_bias == candidate.call_address
        ):
            matches[candidate.candidate_id] = "exact-call-address"
            continue

        if location is None:
            continue
        if (
            candidate.source_file is not None
            and candidate.source_line is not None
            and location.source_line is not None
            and candidate.source_line == location.source_line
            and _same_source_file(candidate.source_file, location.source_file)
        ):
            matches[candidate.candidate_id] = "source-file-line"
            continue
        if (
            candidate.caller_symbol is not None
            and location.symbol is not None
            and candidate.caller_symbol == location.symbol
        ):
            matches[candidate.candidate_id] = f"symbol:{location.precision}"

    if len(matches) == 1:
        candidate_id, evidence = next(iter(matches.items()))
        return {
            "status": "confirmed",
            "candidate_id": candidate_id,
            "evidence": evidence,
            "reason": "Observed return location uniquely matches one static candidate",
        }
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "candidate_id": None,
            "evidence": "static-location",
            "reason": (
                "Observed location matches multiple candidates; the record does "
                "not distinguish which upstream site entered the routine"
            ),
            "candidate_ids": sorted(matches),
            "match_evidence": matches,
        }
    return {
        "status": "unproven",
        "candidate_id": None,
        "evidence": "none",
        "reason": (
            "No runtime source identifier or unique image-location match is "
            "available; static candidate count alone does not prove an occurrence"
        ),
    }


def _payload_groups(calls: list[CallRecord]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for call in calls:
        value_key = json.dumps(call.return_value, sort_keys=True, default=str)
        key = f"{call.callee_address!r}:{value_key}"
        group = groups.setdefault(
            key,
            {
                "callee_address": format_address(call.callee_address),
                "return_value": call.return_value,
                "occurrence_orders": [],
                "occurrence_count": 0,
            },
        )
        group["occurrence_orders"].append(call.order_index + 1)
        group["occurrence_count"] += 1
    return list(groups.values())


def build_report(
    runs: list[TraceRun],
    *,
    elf_path: str | Path | None = None,
    resolver: ImageResolver | None = None,
    candidates: list[CallCandidate] | None = None,
    load_bias: int | None = None,
) -> TraceReport:
    """Build a multi-run report while keeping each run's identity and order."""
    candidate_list = list(candidates or [])
    owned_resolver: ImageResolver | None = None
    if resolver is None and elf_path is not None:
        resolver = ImageResolver(elf_path)
        owned_resolver = resolver

    warnings: list[str] = []
    run_reports: list[dict[str, Any]] = []
    try:
        for run in runs:
            run_bias = load_bias
            if run_bias is None:
                run_bias = parse_optional_int(
                    run.header.get("load_bias", run.header.get("image_base", 0))
                ) or 0

            call_reports: list[dict[str, Any]] = []
            proven_order: list[str] = []
            for call in run.calls:
                return_location = (
                    resolver.resolve(call.return_address, load_bias=run_bias)
                    if resolver is not None and call.return_address is not None
                    else None
                )
                callee_location = (
                    resolver.resolve(call.callee_address, load_bias=run_bias)
                    if resolver is not None and call.callee_address is not None
                    else None
                )
                attribution = attribute_call(
                    call, return_location, candidate_list, run_bias
                )
                call_report = {
                    **call.to_dict(),
                    "return_location": return_location.to_dict()
                    if return_location is not None
                    else None,
                    "callee_location": callee_location.to_dict()
                    if callee_location is not None
                    else None,
                    "attribution": attribution,
                }
                call_reports.append(call_report)
                if attribution["status"] == "confirmed" and attribution.get("candidate_id"):
                    label = str(attribution["candidate_id"])
                elif call.source_id:
                    label = str(call.source_id)
                else:
                    label = (
                        f"unattributed:{format_address(call.return_address) or call.order_index + 1}"
                    )
                proven_order.append(str(label))

            run_report = {
                "run_id": run.run_id,
                "source_path": run.source_path,
                "diagnostic_bytes": run.diagnostic_bytes,
                "record_limit_bytes": run.max_bytes,
                "within_record_limit": run.diagnostic_bytes <= run.max_bytes,
                "limit_marker_seen": run.limit_reached,
                "evidence_complete": run.evidence_complete,
                "call_count": len(run.calls),
                "calls": call_reports,
                "proven_order": proven_order,
                "payload_groups": _payload_groups(run.calls),
                "issues": [issue.to_dict() for issue in run.issues],
            }
            run_reports.append(run_report)

            if not run.evidence_complete:
                warnings.append(
                    f"运行 {run.run_id} 的诊断证据不完整；报告只列出已成功解析的调用"
                )
            ambiguous_count = sum(
                call["attribution"]["status"] == "ambiguous" for call in call_reports
            )
            if ambiguous_count:
                warnings.append(
                    f"运行 {run.run_id} 有 {ambiguous_count} 次调用只能给出候选集合，"
                    "不能据此声称某个候选点必然发生"
                )
            unproven_count = sum(
                call["attribution"]["status"] == "unproven" for call in call_reports
            )
            if unproven_count and candidate_list:
                warnings.append(
                    f"运行 {run.run_id} 有 {unproven_count} 次调用未能唯一匹配静态候选；"
                    "候选数量或其他轮次的相同返回值不能补齐这些调用的来源"
                )

        candidate_reports: list[dict[str, Any]] = []
        for candidate in candidate_list:
            confirmed_matches: list[dict[str, Any]] = []
            ambiguous_matches: list[dict[str, Any]] = []
            for run_report in run_reports:
                for call_report in run_report["calls"]:
                    attribution = call_report["attribution"]
                    match_entry = {
                        "run_id": run_report["run_id"],
                        "occurrence_id": call_report["occurrence_id"],
                        "order": call_report["order"],
                    }
                    if (
                        attribution.get("status") == "confirmed"
                        and attribution.get("candidate_id") == candidate.candidate_id
                    ):
                        confirmed_matches.append(match_entry)
                    elif candidate.candidate_id in attribution.get("candidate_ids", []):
                        ambiguous_matches.append(match_entry)
            candidate_dict = candidate.to_dict()
            candidate_dict["observed"] = bool(confirmed_matches)
            candidate_dict["confirmed_matches"] = confirmed_matches
            candidate_dict["ambiguous_matches"] = ambiguous_matches
            candidate_reports.append(candidate_dict)

        run_order_summary = [
            {
                "run_id": run_report["run_id"],
                "call_count": run_report["call_count"],
                "proven_order": run_report["proven_order"],
                "evidence_complete": run_report["evidence_complete"],
            }
            for run_report in run_reports
        ]
        pairwise: list[dict[str, Any]] = []
        for left, right in combinations(run_order_summary, 2):
            left_order = left["proven_order"]
            right_order = right["proven_order"]
            if left_order == right_order:
                relation = "same-order"
            elif sorted(left_order) == sorted(right_order) and len(left_order) == len(
                right_order
            ):
                relation = "different-order"
            else:
                relation = "incomparable-evidence"
            pairwise.append(
                {
                    "run_ids": [left["run_id"], right["run_id"]],
                    "relation": relation,
                    "left_order": left_order,
                    "right_order": right_order,
                }
            )

        if resolver is not None and getattr(resolver, "_line_error", None):
            warnings.append(
                f"ELF 行表解析出现问题，部分地址可能只有符号级精度: {resolver._line_error}"
            )
        if resolver is None:
            warnings.append("未提供 ELF 映像；保留原始地址但未做静态映像解析")
        if not candidate_list:
            warnings.append("未提供静态候选调用点；记录中的 source_id 仍可证明进入来源")

        return TraceReport(
            image=str(elf_path) if elf_path is not None else (
                resolver.image_path if resolver is not None else None
            ),
            runs=run_reports,
            candidates=candidate_reports,
            cross_run={
                "runs": run_order_summary,
                "pairwise_order_comparisons": pairwise,
                "note": "Runs are never merged into one sequence; equal callee/value do not deduplicate occurrences.",
            },
            warnings=warnings,
        )
    finally:
        if owned_resolver is not None:
            owned_resolver.close()


def _location_description(location: dict[str, Any] | None) -> str:
    if location is None:
        return "无映像解析"
    parts = [f"精度={location['precision']}"]
    if location["symbol"]:
        offset = location.get("symbol_offset_int")
        parts.append(f"{location['symbol']}+{offset:#x}" if offset is not None else location["symbol"])
    if location["source_file"] and location["source_line"] is not None:
        parts.append(f"{location['source_file']}:{location['source_line']}")
    if location["section"]:
        parts.append(f"section={location['section']}")
    if location["file_offset_int"] is not None:
        parts.append(f"file_offset={location['file_offset']}")
    return " ".join(parts)


def render_text(report: TraceReport) -> str:
    lines: list[str] = []
    lines.append("ELF 共享例程调用顺序报告")
    lines.append(f"Schema: {report.schema}/{report.schema_version}")
    lines.append(f"映像: {report.image or '未提供'}")
    lines.append("")

    for run in report.runs:
        lines.append(f"运行身份: {run['run_id']}")
        lines.append(f"  记录文件: {run['source_path'] or '-'}")
        lines.append(
            f"  诊断大小: {run['diagnostic_bytes']} / {run['record_limit_bytes']} 字节；"
            f"上限内={run['within_record_limit']}；证据完整={run['evidence_complete']}"
        )
        lines.append(f"  已确认调用次数: {run['call_count']}（相同被调地址/返回值不去重）")
        for issue in run["issues"]:
            location = f" 行 {issue['line']}" if issue.get("line") else ""
            lines.append(f"  问题[{issue['code']}]{location}: {issue['message']}")

        for call in run["calls"]:
            lines.append(
                f"  #{call['order']} occurrence={call['occurrence_id']} "
                f"seq={call['sequence']}"
            )
            lines.append(
                "    callee="
                f"{call.get('callee_address') or '-'} "
                f"return={call.get('return_address') or '-'} "
                f"value={call.get('return_value')}"
            )
            lines.append(f"    映像位置: {_location_description(call.get('return_location'))}")
            attribution = call["attribution"]
            lines.append(
                "    来源归属: "
                f"{attribution['status']} "
                f"candidate={attribution.get('candidate_id') or '-'} "
                f"evidence={attribution.get('evidence') or '-'}"
            )
            lines.append(f"    归属理由: {attribution['reason']}")
            for note in (call.get("return_location") or {}).get("notes", []):
                lines.append(f"    精度说明: {note}")

        lines.append("  已证实进入顺序: " + " -> ".join(run["proven_order"]))
        if run["payload_groups"]:
            lines.append("  相同载荷分组（仅用于核对，不减少次数）:")
            for group in run["payload_groups"]:
                lines.append(
                    "    "
                    f"callee={group['callee_address']} value={group['return_value']} "
                    f"count={group['occurrence_count']} orders={group['occurrence_orders']}"
                )
        lines.append("")

    lines.append("多轮对照（保留各轮身份与顺序）")
    for summary in report.cross_run["runs"]:
        lines.append(
            f"  {summary['run_id']}: " + " -> ".join(summary["proven_order"])
        )
    for comparison in report.cross_run["pairwise_order_comparisons"]:
        lines.append(
            f"  {comparison['run_ids'][0]} vs {comparison['run_ids'][1]}: "
            f"{comparison['relation']}"
        )
    lines.append("")

    lines.append("静态候选调用点")
    if not report.candidates:
        lines.append("  未提供候选清单")
    for candidate in report.candidates:
        status = "已证实出现" if candidate["observed"] else "未被本轮记录证实"
        lines.append(
            f"  - {candidate['candidate_id']}: {status} "
            f"file={candidate['source_file'] or '-'}:"
            f"{candidate['source_line'] or '-'} "
            f"ret={candidate['return_address'] or '-'} "
            f"symbol={candidate['caller_symbol'] or '-'}"
        )
        if candidate["confirmed_matches"]:
            matches = ", ".join(
                f"{match['run_id']}#{match['order']}"
                for match in candidate["confirmed_matches"]
            )
            lines.append(f"    证实位置: {matches}")
        if candidate["ambiguous_matches"]:
            matches = ", ".join(
                f"{match['run_id']}#{match['order']}"
                for match in candidate["ambiguous_matches"]
            )
            lines.append(f"    仅模糊匹配: {matches}（不能计为该候选已发生）")
    lines.append("")

    lines.append("证据边界")
    lines.append("  报告只汇总记录中实际存在的调用；其他轮次的相同返回值不用于补全缺失顺序。")
    lines.append("  源码行不可用时，映像位置明确降级为符号级或地址级精度。")
    lines.append(
        "  静态候选只表示可能位置；仅知道文件中有两个候选时，不能据此声称某个候选点必然发生。"
    )
    for warning in report.warnings:
        lines.append(f"  警告: {warning}")
    return "\n".join(lines)
