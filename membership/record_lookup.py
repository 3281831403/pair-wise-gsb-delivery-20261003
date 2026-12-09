r"""Tri-state lookup over records of identifiers.

The boolean button of the Coq exercise only has two readings, but a lookup
pipeline must distinguish three situations:

* :data:`Verdict.HIT` -- this round's record positively contains the number,
  so a real piece of evidence is available;
* :data:`Verdict.MISS` -- the whole record was inspected and the number is
  genuinely absent from it;
* :data:`Verdict.UNKNOWN` -- the record is incomplete, so neither claim is
  supported yet.

A miss is always scoped to the record that produced it: combining several
records never lets a negative answer erase a positive match found elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, List, Sequence, Tuple


class Verdict(Enum):
    """Outcome of looking one number up in one record."""

    HIT = "hit"
    MISS = "miss"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Record:
    """One round of observations.

    ``entries`` are the numbers that have arrived; duplicates (such as two
    zeros) are kept because records preserve their original order.  When
    ``complete`` is false the record is still open: absent numbers might
    arrive later, so the only honest answer for them is
    :data:`Verdict.UNKNOWN`.
    """

    entries: Tuple[int, ...]
    complete: bool = True

    @classmethod
    def of(cls, entries: Iterable[int], complete: bool = True) -> "Record":
        return Record(tuple(entries), complete)


def lookup(number: int, record: Record) -> Verdict:
    """Return the verdict for ``number`` within ``record``.

    The scan is linear and short-circuits on the first positive match, so a
    repeated zero still lights the button exactly once.
    """
    for entry in record.entries:
        if entry == number:
            return Verdict.HIT
    if record.complete:
        return Verdict.MISS
    return Verdict.UNKNOWN


def combine(left: Verdict, right: Verdict) -> Verdict:
    """Merge verdicts obtained from two different records.

    A hit from either record wins, because real positive evidence cannot be
    overridden by a miss scoped to the other record.  A miss only survives
    when both records fully support absence; any lingering unknown keeps the
    combined question undecided.
    """
    if left is Verdict.HIT or right is Verdict.HIT:
        return Verdict.HIT
    if left is Verdict.UNKNOWN or right is Verdict.UNKNOWN:
        return Verdict.UNKNOWN
    return Verdict.MISS


def lookup_across(number: int, records: Sequence[Record]) -> Verdict:
    """Look ``number`` up in every record, folding with :func:`combine`.

    With no records at all there is no evidence in either direction, which is
    reported as :data:`Verdict.UNKNOWN` rather than a fabricated miss.
    """
    if not records:
        return Verdict.UNKNOWN
    verdict = lookup(number, records[0])
    for record in records[1:]:
        verdict = combine(verdict, lookup(number, record))
    return verdict


def lookup_many(numbers: Iterable[int], records: Sequence[Record],
                ) -> List[Tuple[int, Verdict]]:
    """Answer every query while keeping the original query order.

    Each input number appears once in the output, paired with the combined
    verdict supported by this round's records.  Undecidable queries are
    :data:`Verdict.UNKNOWN`, never mislabelled as misses.
    """
    return [(number, lookup_across(number, records)) for number in numbers]


def supported_premises(numbers: Iterable[int],
                       records: Sequence[Record]) -> List[Tuple[int, Verdict]]:
    """Keep only the conclusions that the records actually settle.

    Order is preserved; :data:`Verdict.UNKNOWN` entries are dropped so
    downstream consumers receive premises backed by concrete evidence, either
    positive or negative.
    """
    return [(number, verdict)
            for number, verdict in lookup_many(numbers, records)
            if verdict is not Verdict.UNKNOWN]


def _demo() -> None:
    """Exercise every verdict, including repeated zeros and open records."""
    complete = Record.of([0, 0, 1])
    open_record = Record.of([2], complete=False)
    empty = Record.of([])
    records = (complete, open_record, empty)
    queries = (0, 7, 2, 3, 0)
    for number, verdict in lookup_many(queries, records):
        print(f"{number}: {verdict.value}")
    print("supported:",
          [(n, v.value) for n, v in supported_premises(queries, records)])


if __name__ == "__main__":
    _demo()
