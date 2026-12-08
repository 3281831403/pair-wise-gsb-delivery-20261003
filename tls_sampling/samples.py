"""
Streaming reader for controlled sample logs (JSON Lines).

A sample log is a sequence of JSON objects, one per line.  Records are written
by an external collector (see ``tls_sampling/gdb_collector.py``) and describe
one debugging session / "run":

* ``run``            - session envelope (run id, architecture, endianness)
* ``image``          - a loaded module carrying a PT_TLS segment
* ``stop``           - a checkpoint at which the process was halted
* ``thread``         - a thread known to exist at a stop (register snapshot)
* ``tls_observation``- presence/absence of a thread's TLS block for a module
* ``tls_memory``     - raw bytes of a variable inside an existing TLS block

The reader is deliberately streaming: logs may be large, and a default query
only needs a handful of records.  Nothing here reads more than one line at a
time or holds the whole file in working memory.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Iterator, Optional, Sequence, Union


PathLike = Union[str, os.PathLike]


@dataclass(frozen=True)
class SampleRecord:
    """A single validated JSONL line.

    The original mapping is kept as :attr:`data` so record formats can evolve
    without changing the reader; typed helpers cover the fields the toolkit
    relies on.
    """

    type: str
    data: dict
    line_no: int
    source: str

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    @property
    def record_id(self) -> Optional[str]:
        return self.data.get('id')


class SampleLogError(Exception):
    """Raised when a sample log cannot be parsed."""


class SampleLog:
    """Lazy, line-by-line view over one or more JSONL sample files."""

    def __init__(self, paths: Union[PathLike, Sequence[PathLike]]):
        if isinstance(paths, (str, os.PathLike)):
            self._paths = [os.fspath(paths)]
        else:
            self._paths = [os.fspath(path) for path in paths]
        for path in self._paths:
            if not os.path.isfile(path):
                raise FileNotFoundError(path)

    @property
    def paths(self) -> list[str]:
        return list(self._paths)

    def iter_records(
        self,
        types: Optional[Sequence[str]] = None,
        run_id: Optional[str] = None,
    ) -> Iterator[SampleRecord]:
        """Yield records lazily, optionally filtered by type and/or run id.

        Filtering happens while streaming so callers never pay for records
        they do not request.
        """
        wanted = set(types) if types is not None else None
        for path in self._paths:
            with open(path, 'r', encoding='utf-8') as stream:
                for line_no, line in enumerate(stream, start=1):
                    if not line.strip():
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise SampleLogError(
                            f'{path}:{line_no}: invalid JSON: {exc}'
                        ) from exc
                    if not isinstance(payload, dict) or 'type' not in payload:
                        raise SampleLogError(
                            f'{path}:{line_no}: record missing "type" field'
                        )
                    if wanted is not None and payload['type'] not in wanted:
                        continue
                    if run_id is not None and payload.get('run_id') != run_id:
                        continue
                    yield SampleRecord(
                        type=payload['type'],
                        data=payload,
                        line_no=line_no,
                        source=path,
                    )

    def run_ids(self) -> list[str]:
        """All distinct run ids, in first-seen order (streamed)."""
        seen: dict[str, None] = {}
        for record in self.iter_records(types=('run',)):
            run_id = record.get('run_id')
            if run_id is not None:
                seen.setdefault(run_id, None)
        return list(seen)

    def latest_stop_id(self, run_id: Optional[str] = None) -> Optional[str]:
        """Return the last stop point recorded for a run, if any."""
        latest: Optional[str] = None
        for record in self.iter_records(types=('stop',), run_id=run_id):
            latest = record.get('stop_id')
        return latest
