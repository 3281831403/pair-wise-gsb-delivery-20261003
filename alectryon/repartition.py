# Copyright © 2026
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Re-partition an already-annotated Coq document into explanatory segments.

Alectryon normally annotates whole documents one *sentence* (a single Coq
command or tactic) at a time.  Literate documents, however, present code in
*segments* interspersed with prose, and a single sentence can be split across
two consecutive segments.  This module re-groups the annotated fragments into
arbitrary segment boundaries without ever talking to a prover again, while
keeping two invariants:

* **Provenance** — concatenating the raw text of every segment reproduces the
  original document byte for byte, including the text of any sentence that was
  torn apart.
* **Faithful proof state** — a sentence's goals and messages are shown only on
  the segment where that sentence actually finishes.  A segment that merely
  continues a sentence started earlier shows the state *before* the sentence,
  never its (not-yet-reached) conclusion.

The heavy lifting reuses :class:`~alectryon.core.TextDocument`, so the same
code works for any cut, including cuts that land in the middle of a sentence or
next to a newline comment.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, List, NamedTuple, Optional, Sequence, Tuple

from .core import Fragment, Sentence, Text, TextDocument


class LocalComment(NamedTuple):
    """A comment gathered for one sentence, with its span in the document."""
    contents: str
    beg: int
    end: int
    sentence_end_offset: int


def reexport_source(segments: Sequence[Segment]) -> str:
    """Concatenate segments back into the original, compilable source.

    Because every segment stores the verbatim text it covers (including the
    pieces of sentences that were torn apart), joining them reconstructs the
    exact document that was fed to the prover:

    >>> from .core import Sentence as S, Text as T
    >>> frags = [S("Check 1.", [], []), T("\\n"), S("Check 2.", [], [])]
    >>> segs = repartition(frags, [len("Check 1.\\n Che")])
    >>> reexport_source(segs) == "Check 1.\\nCheck 2."
    True
    """
    return "".join(seg.source for seg in segments)


# The list-append notation lives in the standard ``List`` library; when a
# document uses ``++`` without loading it, Coq rejects the file.  The library
# must be required before its notation module can be imported.
_LIST_REQUIRE = "Require Import List."
_LIST_NOTATIONS_IMPORT = "Import ListNotations."
_LIST_PREAMBLE = _LIST_REQUIRE + "\n" + _LIST_NOTATIONS_IMPORT


def ensure_list_notations(source: str) -> str:
    """Add the standard-library list preamble when ``++`` is used without it.

    This is the deliberately small fix that turns a re-exported exercise into a
    standalone, compilable source file.  Existing imports are left untouched,
    so the operation is idempotent:

    >>> ensure_list_notations("Lemma f : [] ++ [] = [].")
    'Require Import List.\\nImport ListNotations.\\nLemma f : [] ++ [] = [].'
    >>> s = "Require Import List.\\nImport ListNotations.\\nLemma f : [] ++ [] = []."
    >>> ensure_list_notations(s) == s
    True
    >>> ensure_list_notations("Check nat.")  # no notation needed
    'Check nat.'
    """
    uses_append = "++" in source
    already_loaded = any(
        line.strip() in (_LIST_REQUIRE, _LIST_NOTATIONS_IMPORT)
        for line in source.splitlines())
    if uses_append and not already_loaded:
        return _LIST_PREAMBLE + "\n" + source
    return source


def _coalesce_text(fragments: Iterable[Fragment]) -> List[Fragment]:
    """Merge consecutive :class:`Text` fragments (avoids a transforms import)."""
    out: List[Fragment] = []
    for fr in fragments:
        if out and isinstance(out[-1], Text) and isinstance(fr, Text):
            out[-1] = out[-1]._replace(contents=out[-1].contents + fr.contents)
        else:
            out.append(fr)
    return out


class SentenceState(NamedTuple):
    """The proof state recorded by the prover for one sentence."""
    end_offset: int
    """Offset just past the last character of the sentence in the full source."""
    sentence: Sentence
    """The fully-annotated sentence (messages and post-state goals)."""


@dataclass(frozen=True)
class Segment:
    """One explanatory segment of a re-partitioned document.

    Sentence fragments that do not finish in this segment carry empty
    ``messages``/``goals`` (see :meth:`TextDocument.split_fragment`), so no
    premature conclusion is ever displayed.
    """
    fragments: Tuple[Fragment, ...]
    completed: Tuple[Sentence, ...] = field(default=())
    """Sentences whose terminating ``.`` lies inside this segment."""
    open_continuation: bool = False
    """True when this segment ends in the middle of a sentence."""
    owner_end_offset: Optional[int] = None
    """For a continuation, the offset where the owning sentence finishes."""
    state: Optional[Sentence] = None
    """The last fully-finished sentence at the segment boundary, if any."""

    @property
    def source(self) -> str:
        """The verbatim source text covered by this segment."""
        return "".join(fr.contents for fr in self.fragments)

    @property
    def has_independent_sentence(self) -> bool:
        """Whether this segment contains at least one complete sentence."""
        return bool(self.completed)

    def label(self) -> str:
        """A short human-readable status, useful when rendering the exercise."""
        if self.completed:
            return f"{len(self.completed)} sentence(s) completed here"
        if self.open_continuation:
            return ("Continuation of the sentence that finishes at "
                    f"offset {self.owner_end_offset}: no standalone command")
        return "Prose / whitespace only: no executable sentence"


def _index_sentences(fragments: Sequence[Fragment]) -> List[SentenceState]:
    """Map each sentence to the absolute offset where it finishes."""
    states: List[SentenceState] = []
    offset = 0
    for fr in _coalesce_text(fragments):
        end = offset + len(fr.contents)
        if isinstance(fr, Sentence):
            states.append(SentenceState(end, fr))
        offset = end
    return states


def _state_before(offset: int, states: Sequence[SentenceState]) -> Optional[Sentence]:
    """Return the proof state visible just before ``offset``.

    A sentence counts as visible only once it has fully finished at or before
    ``offset``; a sentence that merely crosses ``offset`` is excluded, which is
    what prevents a continuation segment from leaking the conclusion reached at
    the end of the whole sentence.
    """
    current = None
    for st in states:
        if st.end_offset <= offset:
            current = st.sentence
        else:
            break
    return current


def _completed_in(beg: int, end: int,
                  states: Sequence[SentenceState]) -> Tuple[Sentence, ...]:
    """Sentences that finish strictly within the half-open range ``(beg, end]``."""
    return tuple(st.sentence for st in states if beg < st.end_offset <= end)


def _continuation_owner(end: int,
                        states: Sequence[SentenceState]) -> Optional[SentenceState]:
    """If the boundary ``end`` falls strictly inside a sentence, return it.

    A boundary that coincides with a sentence's end is *not* a continuation:
    the sentence finished exactly there.
    """
    running = 0
    for st in states:
        if running < end < st.end_offset:
            return st
        running = st.end_offset
    return None


def repartition(fragments: Sequence[Fragment],
                cut_offsets: Iterable[int]) -> List[Segment]:
    """Split annotated ``fragments`` at absolute ``cut_offsets``.

    Each cut may fall anywhere, including inside a sentence or inside a
    comment.  Re-assembling every segment's ``source`` reproduces the original
    document, and a sentence's goals/messages stay attached to the single
    segment in which it finishes.

    >>> from .core import Goal, Sentence as S, Text as T
    >>> frags = [S("Lemma foo : True.", [], [Goal(None, "True", [])]),
    ...         T(" "), S("exact I.", [], []), T(" "), S("Qed.", [], [])]
    >>> cut = len("Lemma foo : True. exact")
    >>> segs = repartition(frags, [cut])
    >>> [s.source for s in segs]
    ['Lemma foo : True. exact', ' I. Qed.']
    >>> segs[0].open_continuation
    True
    >>> # The torn tactic piece carries no goals on the first segment.
    >>> [f.contents for f in segs[0].fragments if isinstance(f, S)
    ...  and not f.goals]
    ['exact']
    >>> "".join(s.source for s in segs) == "".join(f.contents for f in frags)
    True
    """
    fragments = _coalesce_text(fragments)
    states = _index_sentences(fragments)
    total = sum(len(fr.contents) for fr in fragments)

    cuts = sorted(c for c in {*cut_offsets, total} if 0 < c < total)
    # One global split: every piece still carries absolute meaning through the
    # sentence it came from, and split_fragment keeps goals/messages on the
    # *last* piece of each torn sentence.
    pieces = list(TextDocument.split_fragments(fragments, cuts))

    boundaries = [0, *cuts, total]
    segments: List[Segment] = []
    piece_iter = iter(pieces)
    cursor = 0
    for beg, end in zip(boundaries, boundaries[1:]):
        kept: List[Fragment] = []
        while cursor < end:
            piece = next(piece_iter)
            kept.append(piece)
            cursor += len(piece.contents)
        assert cursor == end, (cursor, end)

        completed = _completed_in(beg, end, states)
        owner = _continuation_owner(end, states)
        open_cont = owner is not None and owner.end_offset > end and \
            any(isinstance(fr, Sentence) for fr in kept)
        segments.append(Segment(
            fragments=tuple(kept),
            completed=completed,
            open_continuation=open_cont,
            owner_end_offset=owner.end_offset if open_cont else None,
            state=_state_before(beg, states),
        ))
    return segments


def proof_state_at(fragments: Sequence[Fragment], offset: int) -> Optional[Sentence]:
    """Proof state a reader sees when the cursor is at ``offset``.

    This is the single source of truth shared by every partitioning, so two
    different cuts that share a boundary select exactly the same state.
    """
    return _state_before(offset, _index_sentences(fragments))


def _fingerprint(sentence: Optional[Sentence]):
    """A comparable summary of a sentence's confirmed proof state."""
    if sentence is None:
        return None
    return (sentence.contents,
            tuple(m.contents for m in sentence.messages),
            tuple((g.name, g.conclusion,
                   tuple((tuple(h.names), h.body, h.type) for h in g.hypotheses))
                  for g in sentence.goals))


def states_match(segments_a: Sequence[Segment],
                 segments_b: Sequence[Segment],
                 reference: Optional[Sequence[Fragment]] = None) -> bool:
    """Check that two partitionings select identical states at shared offsets.

    The comparison is driven by the absolute *boundaries* of each segment
    rather than by the number of segments, which keeps it meaningful even when
    the two partitionings cut the document differently.  ``reference`` is the
    un-split annotated stream the segments were built from; when given, every
    boundary state is recomputed from it (the single source of truth), which
    avoids trusting offsets measured on torn sentence fragments.
    """
    ref_states = _index_sentences(reference) if reference is not None else None

    def boundary_states(segments):
        offset = 0
        out = {}
        for seg in segments:
            out[offset] = (_fingerprint(_state_before(offset, ref_states))
                           if ref_states is not None
                           else _fingerprint(seg.state))
            offset += len(seg.source)
        out[offset] = (_fingerprint(_state_before(offset, ref_states))
                       if ref_states is not None
                       else _fingerprint(seg.state))
        return out

    a, b = boundary_states(segments_a), boundary_states(segments_b)
    common = set(a) & set(b)
    return bool(common) and all(a[off] == b[off] for off in common)


@dataclass(frozen=True)
class UnfinishedProof:
    """Description of a proof whose terminator is missing at document end."""
    last_sentence: Sentence
    """The last command that was actually confirmed by the prover."""
    open_goals: Tuple[object, ...]
    """Goals still open after the last confirmed command."""
    missing_offset: int
    """Offset where the missing terminator (e.g. ``Qed.``) would be inserted."""

    def describe(self) -> str:
        names = ", ".join(str(g.conclusion) for g in self.open_goals) or "no goal shown"
        return (f"Proof unfinished after {self.last_sentence.contents!r}; "
                f"open goal(s): {names}; terminator expected at offset "
                f"{self.missing_offset}.")


_PROOF_TERMINATORS = ("Qed.", "Defined.", "Save.", "Admitted.", "Abort.")
_PROOF_START_KEYWORDS = ("Lemma ", "Theorem ", "Example ", "Fact ", "Remark ",
                         "Corollary ", "Proposition ")


def opens_proof(contents: str) -> bool:
    """Whether ``contents`` opens an interactive proof block."""
    head = contents.lstrip()
    return any(head.startswith(kw) for kw in _PROOF_START_KEYWORDS)


def detect_unfinished_proof(fragments: Sequence[Fragment],
                            total_length: Optional[int] = None
                            ) -> Optional[UnfinishedProof]:
    """Detect an open proof at the end of the document.

    A proof is open when an interactive goal (``Lemma``/``Theorem``/…) or a
    ``Proof.`` command was seen and no terminator (``Qed.``/``Defined.``/…)
    follows.  The open goals come straight from the last confirmed sentence, so
    no final conclusion is ever invented.
    """
    flat = _coalesce_text(fragments)
    sentences = [fr for fr in flat if isinstance(fr, Sentence)]
    if not sentences:
        return None

    saw_start = any(opens_proof(s.contents) or s.contents.strip() == "Proof."
                    for s in sentences)
    terminated = any(s.contents.strip() in _PROOF_TERMINATORS for s in sentences)
    if not (saw_start and not terminated):
        return None

    last = sentences[-1]
    # The last sentence may be a goal-less command such as ``Proof.``; surface
    # the most recent sentence that still reports the goals the reader has to
    # solve, rather than pretending the proof is finished.
    last_with_goals = next((s for s in reversed(sentences) if s.goals), last)
    length = total_length if total_length is not None else \
        sum(len(fr.contents) for fr in flat)
    return UnfinishedProof(last, tuple(last_with_goals.goals), length)


class LocalCommentWorkspace:
    """Gather the comments relevant to the current sentence, nothing more.

    When batch-processing many consecutive exercises it is tempting to hoard
    every comment seen so far.  That mixes unrelated exercises together.  This
    collector instead keeps a *bounded* window tied to the sentence at hand:

    * the window starts at the end of the previous finished sentence, and
    * it extends ``lookahead`` characters past the current sentence (so a
      trailing or newline comment attached to the tactic is still captured);

    and it is reset for every new exercise/chunk.
    """

    def __init__(self, lang: str = "coq", lookahead: int = 80):
        from .literate import get_language
        self.lang_def = get_language(lang)
        self.lookahead = lookahead
        self._reset_window(0)

    def _reset_window(self, start_offset: int) -> None:
        self.window_start = start_offset
        self.comments: List[LocalComment] = []

    def reset_exercise(self) -> None:
        """Forget all collected comments before a new exercise begins."""
        self._reset_window(0)

    def _find_comments(self, text: str, base: int) -> List[LocalComment]:
        from .literate import Comment, partition
        found: List[LocalComment] = []
        for part in partition(self.lang_def, text):
            if isinstance(part, Comment):
                beg = base + part.v.beg
                end = base + part.v.end
                found.append(LocalComment(str(part.v), beg, end, -1))
        return found

    def collect_for(self, fragments: Sequence[Fragment],
                    sentence: Sentence) -> List[LocalComment]:
        """Return the comments inside the window of ``sentence``.

        The window covers the source from the previous sentence up to
        ``lookahead`` characters after ``sentence``; comments from later
        sentences (i.e. other exercises) are deliberately excluded.
        """
        flat = _coalesce_text(fragments)
        states = _index_sentences(flat)
        target = next((st for st in states if st.sentence is sentence), None)
        if target is None:
            return []

        prior_ends = [st.end_offset for st in states
                      if st.end_offset <= target.end_offset]
        window_start = prior_ends[-2] if len(prior_ends) >= 2 else 0
        window_end = min(target.end_offset + self.lookahead,
                         sum(len(fr.contents) for fr in flat))

        source = "".join(fr.contents for fr in flat)
        window_text = source[window_start:window_end]
        comments = [c._replace(sentence_end_offset=target.end_offset)
                    for c in self._find_comments(window_text, window_start)]
        self._reset_window(window_start)
        self.comments = comments
        return comments
