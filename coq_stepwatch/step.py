"""Incremental, prefix-based stepping using real ``coqc`` compiles.

The interactive REPL block-buffers on some hosts, which makes prompt-based
drivers unreliable.  This module instead writes the cumulative prefix of the
file up to each sentence and compiles that snapshot.  Every measurement is
therefore a genuine Coq execution; sentences not included in a snapshot are
reported as ``WAITING`` and, after a failure, as ``MISSING``.
"""

from __future__ import annotations

import os
import uuid

from .coqc_backend import _writable_temp_root, measure_file
from .model import RunResult, StepRecord, StepStatus
from .splitter import split_sentences


def step_file(
    path: str,
    *,
    up_to: int | None = None,
    coqc: str = "coqc",
    extra_args: tuple[str, ...] = (),
) -> RunResult:
    """Compile the prefix ending at sentence ``up_to`` (default: all).

    The returned :class:`RunResult` contains every sentence of the source:
    sentences inside the compiled prefix keep their real measurements while
    later ones remain ``WAITING``.
    """

    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    sentences = split_sentences(source)
    boundary = len(sentences) if up_to is None else min(up_to + 1, len(sentences))

    records: list[StepRecord] = [
        StepRecord(
            index=index,
            text=sentence.text,
            kind=sentence.kind,
            line=sentence.line,
            char_start=sentence.char_start,
            char_end=sentence.char_end,
        )
        for index, sentence in enumerate(sentences)
    ]

    prefix_source = source[: sentences[boundary - 1].char_end] if boundary else ""
    snapshot_path = _write_snapshot(path, prefix_source)
    try:
        prefix_result = measure_file(
            snapshot_path, coqc=coqc, extra_args=extra_args
        )
    finally:
        try:
            os.remove(snapshot_path)
        except OSError:
            pass

    measured_by_offset = {
        (step.char_start, step.char_end): step for step in prefix_result.steps
    }
    for index, record in enumerate(records):
        if index >= boundary:
            record.status = StepStatus.WAITING
            record.message = "not sent to Coq yet"
            continue
        observed = measured_by_offset.get((record.char_start, record.char_end))
        if observed is None:
            record.status = StepStatus.MISSING
            record.message = "not reached in the prefix compile"
            continue
        record.status = observed.status
        record.wall_s = observed.wall_s
        record.user_s = observed.user_s
        record.system_s = observed.system_s
        record.peak_ws_mb = observed.peak_ws_mb
        record.goal_snippet = observed.goal_snippet
        record.message = observed.message

    closed = prefix_result.closed and boundary == len(sentences)
    return RunResult(
        source=source,
        returncode=prefix_result.returncode,
        closed=closed,
        steps=records,
        stderr_tail=prefix_result.stderr_tail,
    )


def _write_snapshot(original_path: str, prefix_source: str) -> str:
    root = _writable_temp_root()
    base = os.path.splitext(os.path.basename(original_path))[0]
    snapshot = os.path.join(root, f"{base}_step_{uuid.uuid4().hex}.v")
    with open(snapshot, "w", encoding="utf-8") as handle:
        handle.write(prefix_source)
    return snapshot
