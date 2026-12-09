"""Batch checking of named Coq proof candidates.

This module drives a *set* of candidate proofs for the same exercise through
two independent mechanisms and records, for every candidate, a machine
readable verdict plus the actual messages that produced it:

* an Alectryon driver (SerAPI by default), which annotates the candidate
  sentence by sentence and attaches warnings and errors to the sentence that
  produced them; and
* an independent invocation of the standalone compiler (``coqc``).

Each candidate gets one of the verdicts of :class:`Verdict`:

* ``PASS``       -- the whole candidate was checked, with no message above
                    warning level;
* ``PASS_WITH_WARNINGS`` -- like ``PASS``, but at least one warning was
                    emitted (the candidate still type-checks);
* ``FAIL``       -- a sentence raised an error; the point of failure and the
                    error message are recorded, and later sentences are not
                    part of the checked region;
* ``PARTIAL``    -- the driver stopped in the middle (e.g. it crashed after
                    delivering only some responses): only the sentences that
                    were actually checked are claimed;
* ``UNCHECKED``  -- the candidate was never reached, typically because the
                    batch-wide time budget expired or the concurrency limit
                    kept it queued until shutdown.

Message bodies are deduplicated in the serialized output: identical text is
stored once and referenced by index, so a hundred candidates sharing the same
error only pay for one copy of the text.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, \
    Sequence

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from pathlib import Path
import enum
import json
import os
import subprocess
import threading
import time

from alectryon.core import Observer, Sentence


class Verdict(str, enum.Enum):
    """Outcome of checking one candidate."""
    PASS = "pass"
    PASS_WITH_WARNINGS = "pass_with_warnings"
    FAIL = "fail"
    PARTIAL = "partial"
    UNCHECKED = "unchecked"

    @property
    def usable_as_sample(self) -> bool:
        """Whether a candidate with this verdict can feed a sample set."""
        return self in (Verdict.PASS, Verdict.PASS_WITH_WARNINGS)


# SerAPI only keeps the pretty-printed message text (the feedback level is not
# stored on ``core.Message``), so message kinds are recognized from their text.
ERROR_MARKERS = ("Error:", "Tactic failure", "Unable to unify",
                 "The variable ", "Cannot find", "No such ")
WARNING_MARKERS = ("Warning:", "deprecated", "[deprecated")
# Informational chatter emitted while loading plugins, not a verdict signal.
INFO_MARKERS = ("[Loading ML file",)


def message_is_error(text: str) -> bool:
    return any(marker in text for marker in ERROR_MARKERS)


def message_is_warning(text: str) -> bool:
    if any(marker in text for marker in INFO_MARKERS):
        return False
    return any(marker in text for marker in WARNING_MARKERS)


def message_is_informational(text: str) -> bool:
    return (not message_is_error(text)
            and not message_is_warning(text)
            and any(marker in text for marker in INFO_MARKERS))


class CollectingObserver(Observer):
    """Capture observer notifications instead of writing them to stderr."""
    def __init__(self):
        super().__init__()
        self.records: List["ObserverRecord"] = []

    def _notify(self, notification):
        self.records.append(ObserverRecord(
            level=notification.level,
            message=notification.message,
            location=None if notification.location is None
            else str(notification.location.beg.fpath)))


class ObserverRecord(NamedTuple):
    level: int
    message: str
    location: Optional[str]


class DriverInterrupted(Exception):
    """Raised by a test double to simulate a driver dying mid-candidate."""

    def __init__(self, partial_fragments: Optional[Sequence[Any]] = None):
        super().__init__("driver interrupted")
        self.partial_fragments = partial_fragments or []


class Candidate(NamedTuple):
    """A named proof candidate for a given exercise."""
    name: str
    declaration: str
    source: str


class SentenceRecord(NamedTuple):
    """The checked part of a candidate, sentence by sentence."""
    contents: str
    message_refs: List[int]
    has_error: bool


class CompilerResult(NamedTuple):
    """Result of the independent ``coqc`` cross-check."""
    returncode: int
    message_refs: List[int]


@dataclass
class CandidateResult:
    """Full verdict for one candidate.

    ``messages`` holds indices into the batch-wide message table, so equal
    message text is never duplicated, even across different candidates.
    """
    name: str
    declaration: str
    verdict: Verdict
    messages: List[int] = field(default_factory=list)
    sentences: List[SentenceRecord] = field(default_factory=list)
    failure: Optional[dict] = None
    compiler: Optional[CompilerResult] = None
    detail: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "name": self.name,
            "declaration": self.declaration,
            "verdict": self.verdict.value,
            "usable_as_sample": self.verdict.usable_as_sample,
            "messages": self.messages,
            "sentences": [s._asdict() for s in self.sentences],
        }
        if self.failure is not None:
            out["failure"] = self.failure
        if self.compiler is not None:
            out["compiler"] = self.compiler._asdict()
        if self.detail is not None:
            out["detail"] = self.detail
        return out


class MessageTable:
    """Intern message strings, mapping each distinct text to a stable index.

    >>> table = MessageTable()
    >>> table.intern("boom")
    0
    >>> table.intern("boom")
    0
    >>> table.intern("warn")
    1
    >>> table.messages
    ['boom', 'warn']
    """

    def __init__(self):
        self.messages: List[str] = []
        self._index: Dict[str, int] = {}
        self._lock = threading.Lock()

    def intern(self, message: str) -> int:
        message = message.rstrip()
        with self._lock:
            if message not in self._index:
                self._index[message] = len(self.messages)
                self.messages.append(message)
            return self._index[message]

    def intern_all(self, messages: Iterable[str]) -> List[int]:
        return [self.intern(m) for m in messages]


def evaluate_fragments(fragments: Sequence[Any], table: MessageTable,
                       ) -> Tuple[Verdict, List[SentenceRecord], List[int],
                                  Optional[dict]]:
    """Turn driver fragments into a verdict and per-sentence records.

    Text fragments (whitespace, comments) are skipped.  The first sentence
    carrying an error ends the *checked* region: subsequent sentences are
    dropped, mirroring the fact that Coq cannot continue past a hard error.
    """
    sentence_records: List[SentenceRecord] = []
    all_refs: List[int] = []
    warning_seen = False
    failure: Optional[dict] = None

    for fragment in fragments:
        if not isinstance(fragment, Sentence):
            continue
        diagnostic = [m.contents for m in fragment.messages
                      if not message_is_informational(m.contents)]
        refs = table.intern_all(diagnostic)
        has_error = any(message_is_error(m.contents)
                        for m in fragment.messages)
        if not has_error:
            warning_seen = warning_seen or any(
                message_is_warning(m.contents) for m in fragment.messages)
        sentence_records.append(SentenceRecord(
            contents=fragment.contents, message_refs=refs, has_error=has_error))
        all_refs.extend(refs)
        if has_error:
            failure = {
                "sentence": fragment.contents,
                "message_refs": refs,
            }
            break

    if failure is not None:
        verdict = Verdict.FAIL
    elif warning_seen:
        verdict = Verdict.PASS_WITH_WARNINGS
    else:
        verdict = Verdict.PASS
    return verdict, sentence_records, all_refs, failure


def run_driver(driver_factory: Callable[[], Any], candidate: Candidate,
               table: MessageTable) -> CandidateResult:
    """Check one candidate through an Alectryon driver.

    A driver that raises after returning fragments for some sentences yields a
    ``PARTIAL`` result covering only the sentences already checked; a driver
    that raises before producing anything leaves the candidate ``UNCHECKED``.
    """
    observer = CollectingObserver()
    driver = driver_factory()
    driver.observer = observer
    try:
        annotated = driver.annotate([candidate.source])
        fragments = annotated[0]
    except DriverInterrupted as exc:
        fragments = getattr(exc, "partial_fragments", [])
        if not fragments:
            return CandidateResult(candidate.name, candidate.declaration,
                                   Verdict.UNCHECKED, detail="driver interrupted")
        verdict, records, refs, _failure = evaluate_fragments(fragments, table)
        checked = [s for s in records if not s.has_error]
        return CandidateResult(
            candidate.name, candidate.declaration, Verdict.PARTIAL,
            messages=refs, sentences=checked,
            detail="driver interrupted after {} sentence(s)".format(len(checked)))
    except Exception as exc:  # a real driver crash: nothing was verified
        return CandidateResult(
            candidate.name, candidate.declaration, Verdict.UNCHECKED,
            detail="driver error: {}".format(type(exc).__name__))

    verdict, records, refs, failure = evaluate_fragments(fragments, table)
    # Errors surfaced through the observer (e.g. driver-level exceptions) are
    # recorded as well, but they do not change a verdict already derived from
    # the sentence-level messages.
    for record in observer.records:
        if message_is_informational(record.message):
            continue
        refs.append(table.intern(record.message))
    return CandidateResult(candidate.name, candidate.declaration, verdict,
                           messages=refs, sentences=records, failure=failure)


def run_compiler(coqc: str, source: str, workdir: Path, timeout: float,
                 table: MessageTable, extra_args: Sequence[str] = ()
                 ) -> CompilerResult:
    """Independently compile one candidate with the standalone ``coqc``."""
    source_path = workdir / "candidate.v"
    source_path.write_text(source, encoding="utf-8")
    try:
        proc = subprocess.run(
            [coqc, "-q", *extra_args, str(source_path)],
            cwd=workdir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, check=False, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return CompilerResult(-1, table.intern_all(
            ["coqc timed out after {:.0f}s".format(timeout)]))
    raw = (proc.stderr or "") + (proc.stdout or "")
    lines = [line for line in raw.splitlines() if line.strip()]
    return CompilerResult(proc.returncode, table.intern_all(lines))


def _canonicalize_messages(table: MessageTable,
                           results: Sequence[CandidateResult]) -> None:
    """Sort the shared message table and rewrite every stored index.

    Without this, the table order depends on the interleaving of concurrent
    workers; canonicalizing makes two reports over the same candidates compare
    equal (same indices and same order) regardless of ``jobs``.
    """
    ordered = sorted(set(table.messages))
    remap = [ordered.index(text) for text in table.messages]
    table.messages = ordered
    table._index = {text: i for i, text in enumerate(ordered)}

    def rel(refs: List[int]) -> List[int]:
        return [remap[i] for i in refs]

    for result in results:
        result.messages = rel(result.messages)
        result.sentences = [
            sentence._replace(message_refs=rel(sentence.message_refs))
            for sentence in result.sentences]
        if result.failure is not None:
            result.failure["message_refs"] = rel(result.failure["message_refs"])
        if result.compiler is not None:
            result.compiler = result.compiler._replace(
                message_refs=rel(result.compiler.message_refs))


def check_candidates(candidates: Sequence[Candidate],
                     driver_factory: Callable[[], Any],
                     *,
                     coqc: Optional[str] = None,
                     jobs: int = 1,
                     deadline: Optional[float] = None,
                     per_candidate_timeout: float = 120.0,
                     quiet: bool = False,
                     table: Optional[MessageTable] = None
                     ) -> Dict[str, Any]:
    """Check a batch of candidates and return a Python-consumable report.

    ``jobs`` controls how many candidates are checked concurrently and
    ``deadline`` is a total wall-clock budget in seconds.  Candidates still
    queued or running when the budget expires are reported ``UNCHECKED`` rather
    than guessed at.  ``quiet`` only suppresses informational logging; the
    recorded verdicts and messages are identical.
    """
    table = table or MessageTable()
    started_at = time.monotonic()
    workdir = Path(os.environ.get("ALECTRYON_CANDIDATE_TMP",
                                  str(Path.cwd() / ".candidates-work")))
    workdir.mkdir(parents=True, exist_ok=True)

    def budget_left() -> float:
        if deadline is None:
            return per_candidate_timeout
        return max(0.0, deadline - (time.monotonic() - started_at))

    def check_one(candidate: Candidate) -> CandidateResult:
        result = run_driver(driver_factory, candidate, table)
        if coqc is not None:
            candidate_wd = workdir / candidate.name
            candidate_wd.mkdir(parents=True, exist_ok=True)
            result.compiler = run_compiler(
                coqc, candidate.source, candidate_wd,
                min(per_candidate_timeout, budget_left()), table)
        return result

    results: List[CandidateResult] = []
    pending = list(candidates)
    if jobs <= 1:
        for candidate in pending:
            if deadline is not None and budget_left() <= 0:
                results.append(CandidateResult(
                    candidate.name, candidate.declaration, Verdict.UNCHECKED,
                    detail="batch deadline reached before checking"))
                continue
            results.append(check_one(candidate))
    else:
        indexed: List[Optional[CandidateResult]] = [None] * len(pending)

        def unchecked(candidate: Candidate, detail: str) -> CandidateResult:
            return CandidateResult(candidate.name, candidate.declaration,
                                   Verdict.UNCHECKED, detail=detail)

        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = {
                pool.submit(check_one, candidate): (position, candidate)
                for position, candidate in enumerate(pending)}
            for future, (position, candidate) in futures.items():
                remaining = budget_left()
                try:
                    indexed[position] = future.result(
                        timeout=remaining if deadline is not None else None)
                except (FuturesTimeout, subprocess.TimeoutExpired):
                    future.cancel()
                    indexed[position] = unchecked(
                        candidate, "batch deadline reached while checking")
        results = [r for r in indexed if r is not None]

    _canonicalize_messages(table, results)

    summary = {verdict.value: 0 for verdict in Verdict}
    for result in results:
        summary[result.verdict.value] += 1

    if not quiet:
        for result in results:
            print("{}: {}".format(result.name, result.verdict.value))

    return {
        "summary": summary,
        "messages": table.messages,
        "candidates": [r.to_json() for r in results],
    }


def write_report(report: Dict[str, Any], path: os.PathLike) -> None:
    """Write ``report`` as UTF-8 JSON consumable directly from Python."""
    Path(path).write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def read_report(path: os.PathLike) -> Dict[str, Any]:
    """Load a report and resolve message references to their full text."""
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    messages = report["messages"]
    for candidate in report["candidates"]:
        candidate["message_texts"] = [messages[i] for i in candidate["messages"]]
    return report
