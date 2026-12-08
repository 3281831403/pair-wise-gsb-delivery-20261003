"""Split a Coq ``.v`` file into vernacular sentences with exact offsets.

A sentence ends at the first ``.`` that sits outside of strings, comments,
parentheses and ``{ }`` proof blocks.  The offsets follow the convention used
by ``coqc -time`` (byte/character offsets over the raw source).
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import StepKind


@dataclass(frozen=True)
class Sentence:
    text: str
    char_start: int
    char_end: int
    line: int
    kind: StepKind


_DEFINITION_HEADS = (
    "Definition",
    "Fixpoint",
    "CoFixpoint",
    "Inductive",
    "CoInductive",
    "Record",
    "Structure",
    "Variant",
    "Constant",
)
_LEMMA_HEADS = (
    "Lemma",
    "Theorem",
    "Fact",
    "Remark",
    "Corollary",
    "Proposition",
    "Example",
)


def classify(text: str) -> StepKind:
    stripped = _strip_leading_comments(text)
    head = stripped.split(None, 1)
    token = head[0].rstrip(".").rstrip(":") if head else ""
    if token in ("Require", "From", "Import", "Export"):
        return StepKind.REQUIRE
    if token in _DEFINITION_HEADS:
        return StepKind.DEFINITION
    if token in _LEMMA_HEADS:
        return StepKind.LEMMA
    if token == "Proof":
        return StepKind.PROOF
    if token in ("Qed", "Defined", "Save", "Admitted", "Admit"):
        return StepKind.QED
    stripped = stripped.strip()
    if stripped.endswith("."):
        stripped = stripped[:-1].strip()
    if stripped in ("-", "+", "*") or stripped.startswith(("{", "}")):
        return StepKind.TACTIC
    if stripped and stripped[0].islower():
        return StepKind.TACTIC
    return StepKind.OTHER


def _strip_leading_comments(text: str) -> str:
    result = text.lstrip()
    while result.startswith("(*"):
        depth = 0
        for idx in range(0, len(result) - 1):
            if result.startswith("(*", idx):
                depth += 1
            elif result.startswith("*)", idx):
                depth -= 1
                if depth == 0:
                    result = result[idx + 2 :].lstrip()
                    break
        else:
            return result
    return result


def split_sentences(source: str) -> list[Sentence]:
    """Return the vernacular sentences of ``source`` in source order."""

    sentences: list[Sentence] = []
    start = 0
    paren_depth = 0
    brace_depth = 0
    in_string = False
    comment_depth = 0
    line_starts = _line_starts(source)
    pending_skip = False

    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if comment_depth == 0 and not in_string and i == start:
            if (ch == "(" and nxt == "*") or ch.isspace():
                pending_skip = True
            else:
                pending_skip = False

        if ch == "(" and nxt == "*":
            comment_depth += 1
            i += 2
            continue
        if comment_depth > 0:
            if ch == "(" and nxt == "*":
                comment_depth += 1
                i += 2
                continue
            if ch == "*" and nxt == ")":
                comment_depth -= 1
                i += 2
                if comment_depth == 0 and pending_skip:
                    start = i
                continue
            i += 1
            continue

        if ch.isspace():
            i += 1
            if pending_skip:
                start = i
            continue

        if in_string:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue
        if ch == "{":
            brace_depth += 1
            i += 1
            continue
        if ch == "}":
            brace_depth = max(0, brace_depth - 1)
            i += 1
            continue
        if ch == "." and paren_depth == 0 and brace_depth == 0:
            end = i + 1
            text = source[start:end]
            if text.strip():
                sentences.append(
                    Sentence(
                        text=text,
                        char_start=start,
                        char_end=end,
                        line=_line_of(line_starts, start),
                        kind=classify(text),
                    )
                )
            start = end
            i = end
            continue
        i += 1

    tail = source[start:]
    if tail.strip():
        sentences.append(
            Sentence(
                text=tail,
                char_start=start,
                char_end=len(source),
                line=_line_of(line_starts, start),
                kind=classify(tail),
            )
        )
    return sentences


def _line_starts(source: str) -> list[int]:
    starts = [0]
    for idx, ch in enumerate(source):
        if ch == "\n":
            starts.append(idx + 1)
    return starts


def _line_of(line_starts: list[int], offset: int) -> int:
    import bisect

    return bisect.bisect_right(line_starts, offset)
