"""Proof-state snapshots before, during, and after selected sentences.

Alectryon's regular annotations attach the goals *after* each sentence to that
sentence.  Explaining a proof often requires more than that: for a tactic that
closes one goal and exposes the next one, the interesting information is the
pair ``(goals before, goals after)``.  Failed sentences are even more subtle,
because Coq stops at the failure and never produces an after-state.

This module provides a light, selection-aware view over those states:

* :class:`SentenceState` records the state before a sentence, the state after
  it (if it succeeded), the state observed at an error stop, and the error
  message itself.
* :class:`ProofTrace` keeps the usual ``Text``/``Sentence`` fragment structure
  (so comments stay at their original positions), but materializes full goal
  snapshots only for the sentences the caller asked for.

The important invariant is that a failed sentence never borrows the after-state
of the next sentence.  States are indexed by sentence identity, and ``after`` is
``None`` when execution failed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, \
    Pattern, Sequence, Tuple, Union

import inspect
import re

from .core import Fragment, Goal, Message, NT, Sentence, Text

SentenceSelector = Union[
    None,
    int,
    str,
    Pattern[str],
    Callable[[int, str], bool],
    Iterable[int],
]

@dataclass(frozen=True)
class SentenceState(NT):
    """The proof state around one sentence.

    ``before`` is the state Coq sees when entering the sentence.  ``after`` is
    the state after a successful execution, and is ``None`` when the sentence
    failed.  ``at_error`` is the state Coq reports when stopping at an error
    (it is normally the same as ``before``, since a failed command is rolled
    back).  ``error`` contains the diagnostic text, if any.
    """

    index: int
    contents: str
    before: List[Goal]
    after: Optional[List[Goal]] = None
    at_error: Optional[List[Goal]] = None
    error: Optional[str] = None
    messages: List[Message] = field(default_factory=list)

    @property
    def goals_before(self) -> List[Goal]:
        return self.before
    before_goals = goals_before

    @property
    def goals_after(self) -> Optional[List[Goal]]:
        return self.after
    after_goals = goals_after

    @property
    def goals_at_error(self) -> Optional[List[Goal]]:
        return self.at_error
    error_goals = goals_at_error

    @property
    def state_before(self) -> List[Goal]:
        return self.before

    @property
    def state_after(self) -> Optional[List[Goal]]:
        return self.after

    @property
    def state_at_error(self) -> Optional[List[Goal]]:
        return self.at_error

    @property
    def succeeded(self) -> bool:
        return self.error is None

    @property
    def failed(self) -> bool:
        return self.error is not None

    @property
    def unchanged(self) -> bool:
        """Whether the sentence left the proof state unchanged.

        This is true for successful diagnostic-only commands such as ``Show.``
        (as long as Coq reports the same goals before and after).
        """
        return self.after is not None and self.after == self.before

    def before_after(self) -> Tuple[List[Goal], Optional[List[Goal]]]:
        return self.before, self.after


SentenceSnapshot = SentenceState
ProofState = SentenceState
StateSnapshot = SentenceState

class SentenceSelection:
    """Select sentences by ordinal, contents, or predicate.

    ``select`` may be:

    * ``None`` (select every sentence),
    * an integer or an iterable of integers (zero-based sentence ordinals,
      counted across all chunks passed to the driver),
    * a string or compiled regular expression matched against sentence
      contents, or
    * a callable ``(index, contents) -> bool``.
    """

    def __init__(self, select: SentenceSelector=None):
        self.select = select
        self._explicit: Optional[set[int]] = None
        self._pattern: Optional[Pattern[str]] = None
        self._predicate: Optional[Callable[[int, str], bool]] = None
        self._predicate_one_arg = False
        self._seen: set[int] = set()
        if select is None:
            return
        if isinstance(select, bool):
            raise TypeError("select must not be a boolean")
        if isinstance(select, int):
            self._explicit = {select}
        elif isinstance(select, str):
            self._pattern = re.compile(select)
        elif isinstance(select, re.Pattern):
            self._pattern = select
        elif callable(select):
            self._predicate = select
            try:
                params = inspect.signature(select).parameters.values()
                self._predicate_one_arg = len([
                    p for p in params
                    if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                  inspect.Parameter.POSITIONAL_OR_KEYWORD)
                ]) == 1
            except (TypeError, ValueError):
                self._predicate_one_arg = False
        else:
            self._explicit = set(select)
        if self._explicit is not None and any(i < 0 for i in self._explicit):
            raise ValueError("Sentence indices must be non-negative")

    def __call__(self, index: int, contents: str) -> bool:
        self._seen.add(index)
        if self._pattern is not None:
            return bool(self._pattern.search(contents))
        if self._predicate is not None:
            return bool(self._predicate(index) if self._predicate_one_arg
                        else self._predicate(index, contents))
        if self._explicit is not None:
            return index in self._explicit
        return True

    def finish(self, total: int) -> None:
        """Validate explicit selections against the number of sentences seen."""
        if self._explicit is not None:
            missing = sorted(self._explicit - self._seen)
            if missing:
                raise IndexError(
                    "Sentence selection out of range: {} (document has {} sentences)"
                    .format(missing, total))

class ProofTrace:
    """Annotated fragments plus selected proof-state snapshots.

    ``fragments`` mirrors ``Driver.annotate``: one list of ``Text`` and
    ``Sentence`` objects per input chunk, with comments in their original
    positions.  ``states`` is a mapping from zero-based sentence ordinals to
    :class:`SentenceState`; only selected sentences are present, so asking for
    one sentence in a long document does not keep a before/after pair for every
    sentence.
    """

    def __init__(self, fragments: List[List[Fragment]],
                 states: Dict[int, SentenceState], total_sentences: int,
                 selection: Optional[SentenceSelection]=None):
        self.fragments = fragments
        self.states = dict(states)
        self.total_sentences = total_sentences
        self.selection = selection or SentenceSelection()
        self.selection.finish(total_sentences)

    @property
    def annotated(self) -> List[List[Fragment]]:
        return self.fragments

    @property
    def selected(self) -> Tuple[int, ...]:
        return tuple(sorted(self.states))

    def __len__(self) -> int:
        return self.total_sentences

    def __iter__(self) -> Iterator[SentenceState]:
        for index in sorted(self.states):
            yield self.states[index]

    def __getitem__(self, index: Union[int, slice]) -> Union[SentenceState, List[SentenceState]]:
        if isinstance(index, slice):
            return [self.states[i] for i in sorted(self.states)[index]]
        return self.state(index)

    def sentences(self) -> Iterator[Tuple[int, Sentence]]:
        """Iterate over ``(ordinal, Sentence)`` pairs in document order."""
        index = 0
        for fragments in self.fragments:
            for fragment in fragments:
                if isinstance(fragment, Sentence):
                    yield index, fragment
                    index += 1

    def sentence(self, index: int) -> Sentence:
        for i, sentence in self.sentences():
            if i == index:
                return sentence
        raise IndexError("No sentence at index {}".format(index))

    def comments(self) -> List[str]:
        """Return all comment/whitespace fragments, in document order."""
        return [fragment.contents for fragments in self.fragments
                for fragment in fragments if isinstance(fragment, Text)]

    def state(self, index: int) -> SentenceState:
        try:
            return self.states[index]
        except KeyError as exc:
            raise KeyError(
                "Sentence {} was not selected; selected sentences are {}"
                .format(index, list(self.selected))) from exc

    def before(self, index: int) -> List[Goal]:
        return self.state(index).before

    def after(self, index: int) -> Optional[List[Goal]]:
        return self.state(index).after

    def before_after(self, index: int) -> Tuple[List[Goal], Optional[List[Goal]]]:
        return self.state(index).before_after()

    def all_states(self) -> List[SentenceState]:
        return [self.states[i] for i in sorted(self.states)]

ProofStates = ProofTrace

def _state_from_sentence(index: int, sentence: Sentence,
                         before: List[Goal]) -> SentenceState:
    return SentenceState(index, sentence.contents, list(before), list(sentence.goals),
                         messages=list(sentence.messages))

def trace_from_annotated(annotated: List[List[Fragment]],
                         selection: Optional[SentenceSelection]=None,
                         select: SentenceSelector=None) -> ProofTrace:
    """Build a trace from regular annotations.

    This fallback supports drivers that do not expose failure information.
    It keeps the after-state reported by the driver as ``after`` and derives
    ``before`` from the previous sentence's after-state.  Use SerAPI or CoqLSP
    for exact start/error states and failure detection.
    """
    if selection is None:
        selection = SentenceSelection(select)
    elif not isinstance(selection, SentenceSelection):
        selection = SentenceSelection(selection)
    fragments: List[List[Fragment]] = []
    states: Dict[int, SentenceState] = {}
    index = 0
    previous: List[Goal] = []
    for chunk in annotated:
        new_chunk: List[Fragment] = []
        for fragment in chunk:
            if not isinstance(fragment, Sentence):
                new_chunk.append(fragment)
                continue
            selected = selection(index, fragment.contents)
            if selected:
                state = _state_from_sentence(index, fragment, previous)
                states[index] = state
                new_chunk.append(fragment)
            else:
                # Keep the lightweight input/messages, but do not retain goals
                # for sentences the caller did not ask about.
                new_chunk.append(fragment._replace(goals=[]))
            previous = list(fragment.goals)
            index += 1
        fragments.append(new_chunk)
    selection.finish(index)
    return ProofTrace(fragments, states, index, selection)


def annotate_with_states(chunks: List[str], *, driver: Optional[Any]=None,
                         select: SentenceSelector=None,
                         lang: str="coq", fpath: str="-",
                         driver_args: Sequence[str]=()) -> ProofTrace:
    """Annotate ``chunks`` and return selected sentence proof states.

    If ``driver`` is provided (a driver instance or a driver name such as
    ``"sertop"`` or ``"coqlsp"``), it is used directly.  Otherwise this
    selects the default driver for ``lang``.
    """
    from .core import DriverConfigs, resolve_driver
    if isinstance(driver, str):
        driver = resolve_driver(lang, driver)(driver_args, fpath=fpath)
    if driver is None:
        configs = DriverConfigs.default()
        driver = configs.init_driver(lang, fpath)
        if driver_args:
            driver.user_args = tuple(driver_args)
    # State requests deliberately bypass the annotation cache: a cache might
    # have been populated for a different chunk or selection, and sentence
    # positions must never be borrowed across documents.
    return driver.annotate_with_states(chunks, select=select)

annotate_states = annotate_with_states
states_of = annotate_with_states
