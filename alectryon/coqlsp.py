# Copyright © 2025 Mathis Bouverot, Clément Pit-Claudel
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

import dataclasses
import json

from .core import Document, Fragment, Goal, Hypothesis, Message, Position, Positioned, \
    Range, Sentence, Text, must
from .lsp import LSPDocument, LSPClient, LSPClientRequest, LSPDriver, LSPFile, \
    LSPServerException
from .transforms import coalesce_text
from .coq import CoqIdents
from .proofstate import ProofTrace, SentenceSelection, SentenceState

@dataclasses.dataclass
class CoqGetDocumentRequest(LSPClientRequest):
    METHOD = "coq/getDocument"
    uri: str

    @property
    def params(self):
        return { "textDocument": { "uri": self.uri, "version": 0 } }

@dataclasses.dataclass
class ProofGoalsRequest(LSPClientRequest):
    METHOD = "proof/goals"
    uri: str
    pos: Position
    mode: Optional[str] = None

    @property
    def params(self):
        params = { "textDocument": { "uri": self.uri, "version": 0 },
                   "position": self.pos.to_lsp() }
        if self.mode is not None:
            params["mode"] = self.mode
        return params

class CoqLSPOutput:
    @staticmethod
    def _decode_hyp(hyp):
        return Hypothesis(hyp["names"], hyp["def"], hyp["ty"])

    @staticmethod
    def _decode_hyps(hyps):
        return [CoqLSPOutput._decode_hyp(h) for h in hyps]

    @staticmethod
    def _decode_goal_name(name):
        if not name:
            return None
        if isinstance(name, list) and name[0] == "Id": # PPX encoding of Id.t
            return name[1]
        return str(name)

    @staticmethod
    def _decode_goal(goal):
        return Goal(CoqLSPOutput._decode_goal_name(goal["info"]["name"]), goal["ty"],
                    CoqLSPOutput._decode_hyps(goal["hyps"]))

    @staticmethod
    def decode_goals(goals):
        return [CoqLSPOutput._decode_goal(g) for g in goals]

    LEVEL_INFO = 4

    @staticmethod
    def _decode_message(msg) -> Message | None:
        # LATER: Attach level to message and filter later using a transform
        return Message(msg["text"]) if msg.get("level", 0) < CoqLSPOutput.LEVEL_INFO else None

    @staticmethod
    def decode_messages(msgs):
        return [dec for m in msgs if (dec := CoqLSPOutput._decode_message(m))]

    @staticmethod
    def decode_error(error) -> Optional[str]:
        if error is None:
            return None
        if isinstance(error, str):
            return error
        if isinstance(error, dict):
            for key in ("message", "text", "str"):
                if key in error:
                    value = error[key]
                    return value if isinstance(value, str) else json.dumps(value)
        return json.dumps(error, ensure_ascii=False)

    @staticmethod
    def decode_state(info):
        goals = CoqLSPOutput.decode_goals(info["goals"]) if info.get("goals") else []
        messages = CoqLSPOutput.decode_messages(info.get("messages") or [])
        error = CoqLSPOutput.decode_error(info.get("error"))
        return goals, messages, error

class CoqLSPClient(LSPClient):
    LANGUAGE_ID = "coq"

class CoqLSPFile(LSPFile[CoqLSPClient]):
    def _get_ranges(self) -> Iterable[Range]:
        """Segment the document into sentence ranges."""
        json = must(CoqGetDocumentRequest(self.client, self.uri).send().result)
        for span in json["spans"]:
            # According to Emilio we shouldn't trust the "offset" field of positions
            # returned by coq-lsp.
            r = Range.of_lsp(self.fpath, span["range"])
            if r.beg != r.end: # Coq-lsp adds an empty sentence at the end.
                yield r

    def _get_sentence(self, rng: Range) -> Positioned[Sentence]:
        info = must(ProofGoalsRequest(self.client, self.uri, rng.beg).send().result)
        messages = CoqLSPOutput.decode_messages(info["messages"])
        goals = CoqLSPOutput.decode_goals(g["goals"]) if (g := info.get("goals")) else []
        beg, end = self.doc.range2offsets(rng)
        return Positioned(beg, end, Sentence(self.doc[beg:end], messages, goals))

    def goals_at(self, pos: Position, mode: Optional[str] = None):
        """Return ``(goals, messages, error)`` at `pos`.

        The coq-lsp ``mode`` argument controls which node is selected: ``Prev``
        returns the state before the sentence containing `pos`, while ``After``
        (equivalent to coq-lsp's default ``PrevIfEmpty``) returns the state
        after it.  No mode leaves the server default in effect.
        """
        info = must(ProofGoalsRequest(self.client, self.uri, pos, mode).send().result)
        return CoqLSPOutput.decode_state(info)

    def sentence_state(self, index: int, rng: Range) -> SentenceState:
        """Query exact states at the start, end, and error point of a sentence."""
        beg, end = self.doc.range2offsets(rng)
        contents = self.doc[beg:end]

        # At the sentence start, ``Prev`` gives the state before executing it.
        before, _, _ = self.goals_at(rng.beg, "Prev")
        # ``After`` (PrevIfEmpty) gives the node for this sentence itself, and
        # its answer carries both the after-state and any top-level error.
        after_goals, messages, error = self.goals_at(rng.beg, "After")
        if error is None:
            after = after_goals
            at_error = None
        else:
            # Never treat the next sentence's state as this sentence's result.
            after = None
            at_error = after_goals or before
        return SentenceState(index, contents, list(before), after,
                             at_error, error, list(messages))

    def process_states(self, selection: SentenceSelection, states: dict[int, SentenceState]) -> \
            Iterable[Positioned[Fragment]]:
        """Yield fragments while materializing states only for selected sentences."""
        index = 0
        for rng in self._get_ranges():
            beg, end = self.doc.range2offsets(rng)
            contents = self.doc[beg:end]
            if selection(index, contents):
                state = self.sentence_state(index, rng)
                states[index] = state
                sentence = Sentence(contents, list(state.messages),
                                    list(state.after or []))
            else:
                # Keep the lightweight sentence entry (comments use Text and
                # stay at their original positions), but do not retain goals.
                sentence = Sentence(contents, [], [])
            yield Positioned(beg, end, sentence)
            index += 1
        selection.finish(index)

    def process(self) -> Iterable[Positioned[Fragment]]:
        return [self._get_sentence(r) for r in self._get_ranges()]

class CoqLSP(LSPDriver[CoqLSPClient]):
    BIN = "coq-lsp"
    NAME = "Coq LSP"
    VERSION_ARGS = ("--version",)

    ID = "coqlsp"
    LANGUAGE = "coq"
    AUTOSELECT = True

    CLIENT = CoqLSPClient

    @staticmethod
    def _normalize_fpath(p: Path) -> Path:
        return CoqIdents.toppath_of_fpath(p)

    def _encode(self, chunks: Iterable[str]) -> Document:
        return LSPDocument(chunks, "\n")

    def _find_sentences(self, document: Document) -> Iterable[Positioned[Fragment]]:
        return CoqLSPFile(self, document).process()

    def annotate_with_states(self, chunks: list[str], select=None) -> ProofTrace:
        selection = SentenceSelection(select)
        document = self._encode(chunks)
        states: dict[int, SentenceState] = {}
        with self as api:
            try:
                fragments = list(document.intersperse_text_fragments(
                    CoqLSPFile(self, document).process_states(selection, states)))
                grouped = list(document.recover_chunks(coalesce_text(fragments)))
            except LSPServerException as e:
                msg = f"LSP Server exception: {e}"
                api.observer.notify(None, msg, Range.default(api.fpath), level=3)
                grouped = [[Text(c)] for c in chunks]
        total = sum(1 for chunk in grouped for fr in chunk
                    if isinstance(fr, Sentence))
        return ProofTrace(grouped, states, total, selection)

def annotate(chunks: list[str], coqlsp_args=(), fpath="-", binpath=None) \
        -> list[list[Fragment]]:
    r"""Annotate multiple `chunks` of Coq code with Coq LSP."""
    return CoqLSP(args=coqlsp_args, fpath=fpath, binpath=binpath).annotate(chunks)

def annotate_with_states(chunks: list[str], coqlsp_args=(), fpath="-", binpath=None,
                         select=None) -> ProofTrace:
    """Annotate `chunks` and retain exact proof states for selected sentences."""
    return CoqLSP(args=coqlsp_args, fpath=fpath, binpath=binpath) \
        .annotate_with_states(chunks, select=select)
