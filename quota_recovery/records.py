"""JSONL review-record persistence."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .core import QuotaEvaluation


def records_to_jsonl(records: Iterable[Mapping[str, Any]]) -> str:
    lines = [
        json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for record in records
    ]
    return "".join(line + "\n" for line in lines)


def write_jsonl(
    path: str | Path,
    records: Iterable[Mapping[str, Any]],
) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = records_to_jsonl(records)
    destination.write_text(payload, encoding="utf-8", newline="\n")
    return destination


def write_evaluations_jsonl(
    path: str | Path,
    evaluations: Iterable[QuotaEvaluation],
) -> Path:
    return write_jsonl(path, (evaluation.to_dict() for evaluation in evaluations))


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    destination = Path(path)
    records: list[dict[str, Any]] = []
    with destination.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL on line {line_number}") from exc
            if not isinstance(record, dict):
                raise ValueError(f"JSONL line {line_number} is not an object")
            records.append(record)
    return records


def path_size(path: str | Path) -> int:
    return Path(path).stat().st_size


def directory_size(path: str | Path) -> int:
    root = Path(path)
    return sum(item.stat().st_size for item in root.iterdir() if item.is_file())
