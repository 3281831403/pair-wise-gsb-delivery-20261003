"""Lightweight Coq source lexer / sentence splitter.

The exercise tool must distinguish commands that are *executed* from command
text that merely appears inside ``(* ... *)`` comments or ``"..."`` string
literals (for example the deliberately shown wrong inference in a teaching
file).  This module is intentionally small and dependency-free: it understands
Coq's nested block comments and string literals, masks them while splitting
vernac sentences, and reports provenance spans.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Span:
    kind: str  # "code" | "comment" | "string"
    start: int
    end: int
    line: int
    text: str


@dataclass(frozen=True)
class Sentence:
    """A real, executable Coq sentence (terminated by a top-level ``.``)."""

    text: str
    start: int
    end: int
    line: int


@dataclass(frozen=True)
class Mention:
    """Command-like text found inside a comment or a string."""

    text: str
    kind: str  # "comment" | "string"
    line: int
    span_start: int


@dataclass
class CoqSource:
    text: str
    masked: str
    spans: list[Span]
    sentences: list[Sentence]
    mentions: list[Mention]

    def spans_at(self, index: int) -> list[Span]:
        return [span for span in self.spans if span.start <= index < span.end]

    def occurrence_kinds(self, needle: str) -> list[tuple[int, str, int]]:
        """Return ``(line, span_kind, offset)`` for every occurrence of needle."""
        result: list[tuple[int, str, int]] = []
        start = 0
        while True:
            pos = self.text.find(needle, start)
            if pos < 0:
                break
            line = self.text.count("\n", 0, pos) + 1
            kinds = [span.kind for span in self.spans if span.start <= pos < span.end]
            kind = kinds[0] if kinds else "code"
            result.append((line, kind, pos))
            start = pos + len(needle)
        return result

    def has_executable_command(self, needle: str) -> bool:
        return any(kind == "code" for _, kind, _ in self.occurrence_kinds(needle))


_COMMAND_KEYWORDS = re.compile(
    r"\b(?:Check|Show|Search|Locate|Print|About|Inspect|Eval|Reset|Undo|"
    r"Require|Import|Export|Definition|Lemma|Theorem|Example|Remark|Fact|"
    r"Proof|Qed|Defined|Admitted|Opaque|Transparent|Notation|Fixpoint|"
    r"intros|intro|destruct|induction|case|apply|eapply|rewrite|reflexivity|"
    r"simpl|cbn|lazy|auto|eauto|lia|nia|omega|contradiction|exact|exists|"
    r"assert|Assert|have|Have|enough|Enough|pose|set|remember|rename|clear|"
    r"split|left|right|constructor|econstructor|fconstructor|subst|injection|"
    r"discriminate|congruence|assumption|tauto|intuition|firstorder|field|"
    r"ring|combinator|idtac|fail|Fail)\b"
)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def tokenize(text: str) -> tuple[str, list[Span]]:
    """Mask comments/strings (length-preserving) and return provenance spans."""
    chars = list(text)
    spans: list[Span] = []
    n = len(text)
    i = 0
    while i < n:
        two = text[i : i + 2]
        if two == "(*":
            start = i
            depth = 0
            j = i
            while j < n:
                if text[j : j + 2] == "(*":
                    depth += 1
                    j += 2
                elif text[j : j + 2] == "*)":
                    depth -= 1
                    j += 2
                    if depth == 0:
                        break
                else:
                    j += 1
            end = min(j, n)
            spans.append(Span("comment", start, end, _line_of(text, start), text[start:end]))
            for k in range(start, end):
                if chars[k] != "\n":
                    chars[k] = " "
            i = end
            continue
        if text[i] == '"':
            start = i
            j = i + 1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == '"':
                    j += 1
                    break
                j += 1
            end = min(j, n)
            spans.append(Span("string", start, end, _line_of(text, start), text[start:end]))
            for k in range(start, end):
                if chars[k] != "\n":
                    chars[k] = " "
            i = end
            continue
        i += 1
    return "".join(chars), spans


def split_sentences(text: str) -> list[Sentence]:
    """Split *text* into executable Coq sentences.

    Terminator dots are ``.`` followed by whitespace or end-of-input.  Dots
    inside comments/strings are masked away first; qualified names such as
    ``List.length`` are not split because the dot is followed by an identifier.
    """
    masked, spans = tokenize(text)
    sentences: list[Sentence] = []
    for match in re.finditer(r"\.(?=\s|$)", masked, flags=re.MULTILINE):
        end = match.end()
        start = sentences[-1].end if sentences else 0
        chunk = text[start:end]
        if chunk.strip():
            sentences.append(
                Sentence(
                    text=chunk.strip(),
                    start=start,
                    end=end,
                    line=_line_of(text, start),
                )
            )
    return sentences


def extract_mentions(text: str, spans: Optional[list[Span]] = None) -> list[Mention]:
    """Find command-like fragments buried in comment/string spans.

    Comment delimiters (``(*`` / ``*)``) and doc-comment leading stars are
    stripped, and string mentions are returned without their surrounding
    quotes, so consumers can compare the mentioned command text directly with
    the commands that are actually executed.
    """
    if spans is None:
        _, spans = tokenize(text)
    mentions: list[Mention] = []
    for span in spans:
        if span.kind not in ("comment", "string"):
            continue
        if span.kind == "string":
            candidate = span.text[1:-1] if len(span.text) >= 2 and span.text.startswith('"') else span.text
            candidate = candidate.strip()
            if candidate and (
                _COMMAND_KEYWORDS.search(candidate) or candidate.endswith(".")
            ) and len(candidate) <= 200:
                mentions.append(Mention(
                    text=candidate, kind="string",
                    line=_line_of(text, span.start), span_start=span.start,
                ))
            continue

        for line_index, raw_line in enumerate(span.text.splitlines()):
            candidate = raw_line.strip()
            if candidate.startswith("(*"):
                candidate = candidate[2:]
            if candidate.endswith("*)"):
                candidate = candidate[:-2]
            candidate = candidate.strip()
            while candidate.startswith("*"):
                candidate = candidate[1:].strip()
            if not candidate:
                continue
            looks_like_command = bool(_COMMAND_KEYWORDS.search(candidate)) or candidate.endswith(".")
            if looks_like_command and len(candidate) <= 200:
                mentions.append(Mention(
                    text=candidate,
                    kind="comment",
                    line=_line_of(text, span.start) + line_index,
                    span_start=span.start,
                ))
    return mentions


def scan_source(text: str) -> CoqSource:
    masked, spans = tokenize(text)
    sentences = split_sentences(text)
    mentions = extract_mentions(text, spans)
    return CoqSource(
        text=text,
        masked=masked,
        spans=spans,
        sentences=sentences,
        mentions=mentions,
    )


def scan_file(path: str | "object") -> CoqSource:
    from pathlib import Path

    return scan_source(Path(path).read_text(encoding="utf-8"))
