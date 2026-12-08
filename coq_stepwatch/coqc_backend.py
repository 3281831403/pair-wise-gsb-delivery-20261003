"""``coqc -time`` backend: real compile-phase timings per vernacular sentence.

Each invocation compiles one ``.v`` file exactly as the build would.  The
``-time-file`` log is produced even when compilation fails, so partially run
files keep the timings of every sentence that actually executed while later
sentences become ``MISSING`` instead of being silently dropped.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid

from .memory import PeakMemorySampler
from .model import RunResult, StepKind, StepRecord, StepStatus
from .splitter import split_sentences


_TIME_LINE = re.compile(
    r"^Chars\s+(?P<start>\d+)\s+-\s+(?P<end>\d+)\s+"
    r"\[(?P<text>.*?)\]\s+"
    r"(?P<wall>[\d.]+)\s+secs\s+"
    r"\((?P<user>[\d.]+)u,(?P<system>[\d.]+)s\)\s*$"
)
_PENDING_PROOF = re.compile(r"There are pending proofs")


def measure_file(
    path: str,
    *,
    coqc: str = "coqc",
    extra_args: tuple[str, ...] = (),
    goal_limit: int = 160,
    workdir: str | None = None,
) -> RunResult:
    """Compile ``path`` once and attach per-sentence measurements."""

    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    sentences = split_sentences(source)

    tmp_root = _writable_temp_root()
    time_log = os.path.join(tmp_root, f"stepwatch_{uuid.uuid4().hex}.timing")
    try:
        command = [
            coqc,
            "-time-file",
            time_log,
            *extra_args,
            os.path.abspath(path),
        ]
        process = subprocess.Popen(
            command,
            cwd=workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        sampler = PeakMemorySampler(process.pid)
        with sampler:
            _stdout, stderr = process.communicate()
        peak_mb = sampler.peak_mb
        log_text = _read_text(time_log)
    finally:
        try:
            os.remove(time_log)
        except OSError:
            pass

    return _assemble(
        source=source,
        sentences=sentences,
        time_log=log_text,
        stderr=stderr,
        returncode=process.returncode,
        peak_mb=peak_mb,
        goal_limit=goal_limit,
    )


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def _writable_temp_root() -> str:
    candidates = [
        os.environ.get("STEPWATCH_TMP"),
        os.path.join(os.path.expanduser("~"), "AppData", "Local", "Temp"),
        os.environ.get("TMP"),
        os.environ.get("TEMP"),
        os.getcwd(),
    ]
    probe_name = f"stepwatch_probe_{uuid.uuid4().hex}.tmp"
    for candidate in candidates:
        if not candidate:
            continue
        probe = os.path.join(candidate, probe_name)
        try:
            with open(probe, "w", encoding="utf-8") as handle:
                handle.write("ok")
            os.remove(probe)
            return candidate
        except OSError:
            continue
    raise RuntimeError("no writable directory available for the coqc time log")


def parse_time_log(log_text: str) -> dict[tuple[int, int], dict[str, float]]:
    """Parse a ``-time-file`` log keyed by ``(char_start, char_end)``."""

    timings: dict[tuple[int, int], dict[str, float]] = {}
    for line in log_text.splitlines():
        match = _TIME_LINE.match(line.strip())
        if not match:
            continue
        key = (int(match.group("start")), int(match.group("end")))
        timings[key] = {
            "wall_s": float(match.group("wall")),
            "user_s": float(match.group("user")),
            "system_s": float(match.group("system")),
        }
    return timings


def _assemble(
    *,
    source: str,
    sentences,
    time_log: str,
    stderr: str,
    returncode: int,
    peak_mb: float | None,
    goal_limit: int,
) -> RunResult:
    timings = parse_time_log(time_log)
    unclosed = bool(_PENDING_PROOF.search(stderr))
    error_offset = _first_error_offset(stderr)
    last_measured_index = max(
        (
            index
            for index, sentence in enumerate(sentences)
            if (sentence.char_start, sentence.char_end) in timings
        ),
        default=-1,
    )

    records: list[StepRecord] = []
    for index, sentence in enumerate(sentences):
        record = StepRecord(
            index=index,
            text=sentence.text,
            kind=sentence.kind,
            line=sentence.line,
            char_start=sentence.char_start,
            char_end=sentence.char_end,
        )
        timing = timings.get((sentence.char_start, sentence.char_end))
        if timing is not None:
            record.status = StepStatus.MEASURED
            record.wall_s = timing["wall_s"]
            record.user_s = timing["user_s"]
            record.system_s = timing["system_s"]
            record.peak_ws_mb = peak_mb
            record.goal_snippet = _snippet(sentence.text, goal_limit)
            if unclosed and index == last_measured_index:
                record.status = StepStatus.FAILED
                record.message = "proof opened but never closed (no Qed/Defined)"
        elif error_offset is not None and sentence.char_start <= error_offset < sentence.char_end:
            record.status = StepStatus.FAILED
            record.message = _snippet(stderr, goal_limit)
        else:
            record.status = StepStatus.MISSING
            record.message = (
                "unclosed proof; never reached" if unclosed else "not reached in this run"
            )
        records.append(record)

    closed = returncode == 0 and not unclosed
    return RunResult(
        source=source,
        returncode=returncode,
        closed=closed,
        steps=records,
        stderr_tail=stderr.strip().splitlines()[-1] if stderr.strip() else "",
    )


def _first_error_offset(stderr: str) -> int | None:
    match = re.search(r"characters\s+(\d+)-(\d+)", stderr)
    if not match:
        return None
    return int(match.group(1))


def _snippet(text: str, limit: int) -> str:
    from .memory import truncate_text

    compact = " ".join(text.split())
    return truncate_text(compact, limit)


def dominant_step(result: RunResult) -> StepRecord | None:
    """Return the measured step taking the largest wall time, if any."""

    measured = [
        step
        for step in result.steps
        if step.status is StepStatus.MEASURED and step.wall_s is not None
    ]
    if not measured:
        return None
    return max(measured, key=lambda step: step.wall_s)


def total_measured_wall(result: RunResult) -> float:
    return sum(step.wall_s or 0.0 for step in result.measured_steps())


def steps_of_interest(result: RunResult, kinds: tuple[StepKind, ...]) -> list[StepRecord]:
    return [step for step in result.steps if step.kind in kinds]
