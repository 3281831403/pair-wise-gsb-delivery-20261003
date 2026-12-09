#-------------------------------------------------------------------------------
# elftools: elf/symbol_audit.py
#
# Per-round audit of symbol table observations
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
"""Audit which symbol table observations were published in a processing round.

A *round* pairs one loaded image (a SymbolTableSection over its own stream)
with a set of *observations*: symbol indices of interest.  The audit keeps
two evidence sources apart:

* static information - the section headers of the loaded image, which only
  *claim* how many records the table holds (``num_symbols()``);
* runtime evidence - bounded samples of individual entries, read from the
  stream during this round's own run.

Each observation is classified independently per round:

* ``PUBLISHED`` - the entry was fully sampled from the stream in this run.
  Only these observations count as committed.
* ``STAGED`` - the image claims the slot and the stream reaches into the
  entry, but the entry was never fully published in this run.  Staged
  content is never reported as completed.
* ``REJECTED`` - the index is outside the table extent declared by the
  image; the run rejects it explicitly, before touching the stream.
* ``UNKNOWN`` - this run leaves no trace of the entry (the stream ends
  before the entry starts), so the round is missing its final confirmation
  for it.  The observation stays unknown; it is never filled in from a
  static count or from another round's results.

Rounds never share evidence: two rounds whose records carry identical
indices, slots and content still produce one report each, and an
incomplete round does not affect another round's conclusions.

The audit samples single entries straight from the stream and never loads
the section's cached table buffers, so sampling plus result storage stay
far below 1 MiB for a round of 80 observations, and a diagnostic run costs
a small fraction of a normal full-table iteration.
"""
from __future__ import annotations

import enum
import os
from typing import IO, TYPE_CHECKING

from ..common.exceptions import ELFParseError
from ..common.utils import stream_read
from ..construct import Container
from .enums import ST_SHNDX_raw2name
from .sections import (
    _ELF_SYM_STRUCT,
    _ST_INFO_NAMES,
    _ST_OTHER_NAMES,
    StringTableSection,
    SymbolTableSection,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

#: Upper bound on the bytes sampled for a single symbol name.  Keeps the
#: per-round sampling footprint bounded regardless of string table size.
NAME_SAMPLE_LIMIT = 1024


class ObservationState(enum.Enum):
    """ Outcome of one observation within one round.
    """
    PUBLISHED = 'published'
    STAGED = 'staged'
    REJECTED = 'rejected'
    UNKNOWN = 'unknown'


class ObservationRecord:
    """ Compact outcome record for one observation in one round.

        ``entry`` and ``name`` hold the sampled record content for
        PUBLISHED observations (same layout as Symbol.entry) and are None
        otherwise.  ``detail`` carries the runtime reason for non-published
        states.
    """
    __slots__ = ('index', 'state', 'entry', 'name', 'detail')

    def __init__(
        self,
        index: int,
        state: ObservationState,
        entry: Container | None = None,
        name: str | None = None,
        detail: str | None = None,
    ) -> None:
        self.index = index
        self.state = state
        self.entry = entry
        self.name = name
        self.detail = detail

    def __repr__(self) -> str:
        return (f'<{type(self).__name__} #{self.index} {self.state.value}'
                f' name={self.name!r}>')


class RoundReport:
    """ Independent result of auditing one round.

        ``static_count`` is the record count claimed by the loaded image's
        section header.  It is not evidence of completion: ``committed``
        and ``rejected`` are counted independently from this round's own
        run, and staged or unknown observations are never folded into
        ``committed``.  ``final_confirmation`` tells whether the run could
        confirm the image's last declared entry.
    """
    __slots__ = ('round_id', 'section_name', 'static_count',
                 'final_confirmation', 'records',
                 'committed', 'rejected', 'staged', 'unknown')

    def __init__(
        self,
        round_id: object,
        section_name: str,
        static_count: int,
        final_confirmation: bool,
        records: list[ObservationRecord],
    ) -> None:
        self.round_id = round_id
        self.section_name = section_name
        self.static_count = static_count
        self.final_confirmation = final_confirmation
        self.records = records
        counts = {state: 0 for state in ObservationState}
        for record in records:
            counts[record.state] += 1
        self.committed = counts[ObservationState.PUBLISHED]
        self.rejected = counts[ObservationState.REJECTED]
        self.staged = counts[ObservationState.STAGED]
        self.unknown = counts[ObservationState.UNKNOWN]

    def by_state(self, state: ObservationState) -> list[ObservationRecord]:
        """ Records of this round that ended in the given state.
        """
        return [record for record in self.records if record.state is state]

    def __repr__(self) -> str:
        return (f'<{type(self).__name__} round={self.round_id!r} '
                f'committed={self.committed} staged={self.staged} '
                f'rejected={self.rejected} unknown={self.unknown} '
                f'static_count={self.static_count}>')


def _stream_length(stream: IO[bytes]) -> int:
    stream.seek(0, os.SEEK_END)
    return stream.tell()


def _decode_entry(section: SymbolTableSection, fields: tuple[int, ...]) -> Container:
    """ Decode an unpacked Elf_Sym tuple like SymbolTableSection._make_symbol,
        but without touching the section's cached table buffers.
    """
    if section.structs.elfclass == 32:
        st_name, st_value, st_size, st_info, st_other, st_shndx = fields
    else:
        st_name, st_info, st_other, st_shndx, st_value, st_size = fields
    bind, type_ = _ST_INFO_NAMES[st_info]
    local, visibility = _ST_OTHER_NAMES[st_other]
    return Container(
        st_name=st_name,
        st_value=st_value,
        st_size=st_size,
        st_info=Container(bind=bind, type=type_),
        st_other=Container(local=local, visibility=visibility),
        st_shndx=ST_SHNDX_raw2name.get(st_shndx, st_shndx),
    )


def _sample_name(
    section: SymbolTableSection,
    st_name: int,
    limit: int,
) -> str | None:
    """ Bounded sample of a symbol name from the associated string table.
        Returns None when the name cannot be confirmed within this run
        (no regular string table, or the name region is not backed by the
        stream, or no terminator shows up within the sample window).
    """
    strtab = section.stringtable
    if not isinstance(strtab, StringTableSection) or strtab.compressed:
        return None
    if st_name == 0:
        return ''
    offset = strtab['sh_offset'] + st_name
    length = _stream_length(strtab.stream)
    if offset < 0 or offset >= length:
        return None
    data = stream_read(strtab.stream, offset, min(limit, length - offset))
    name, sep, _tail = data.partition(b'\x00')
    if not sep:
        return None
    return name.decode('utf-8', errors='replace')


def audit_round(
    section: SymbolTableSection,
    observations: Iterable[int],
    round_id: object = None,
    name_sample_limit: int = NAME_SAMPLE_LIMIT,
) -> RoundReport:
    """ Audit one processing round of a symbol table.

        ``observations`` are the symbol indices to confirm (duplicates are
        confirmed once, order is preserved).  Every observation is
        classified from this round's own static headers and runtime
        samples; nothing is carried over from other rounds.
    """
    sfmt = _ELF_SYM_STRUCT[(section.structs.elfclass,
                            section.structs.little_endian)]
    stream = section.stream
    static_count = section.num_symbols()
    sh_offset = section['sh_offset']
    sh_entsize = section['sh_entsize']

    # The run's final confirmation: the image's last declared entry is
    # fully backed by the stream in this run.
    if static_count > 0:
        last_offset = sh_offset + (static_count - 1) * sh_entsize
        try:
            stream_read(stream, last_offset, sfmt.size)
            final_confirmation = True
        except ELFParseError:
            final_confirmation = False
    else:
        final_confirmation = True

    stream_len = None  # Only measured when a sample comes up short.
    records = []
    for index in dict.fromkeys(observations):
        if index < 0 or index >= static_count:
            # Explicitly rejected: the image declares no such slot, so the
            # run rejects the observation without touching the stream.
            records.append(ObservationRecord(
                index, ObservationState.REJECTED,
                detail=f'index outside declared table extent 0..{static_count}'))
            continue
        offset = sh_offset + index * sh_entsize
        try:
            data = stream_read(stream, offset, sfmt.size)
        except ELFParseError as e:
            if stream_len is None:
                stream_len = _stream_length(stream)
            if offset < stream_len:
                # The stream reaches into the entry but the entry was
                # never fully published in this run: staged only.
                state = ObservationState.STAGED
            else:
                # No trace of the entry in this run; the round is missing
                # its final confirmation for it, so it stays unknown.
                state = ObservationState.UNKNOWN
            records.append(ObservationRecord(index, state, detail=str(e)))
            continue
        entry = _decode_entry(section, sfmt.unpack(data))
        name = _sample_name(section, entry['st_name'], name_sample_limit)
        records.append(ObservationRecord(
            index, ObservationState.PUBLISHED, entry=entry, name=name))

    return RoundReport(round_id, section.name, static_count,
                       final_confirmation, records)


def audit_rounds(
    rounds: Iterable[tuple[SymbolTableSection, Iterable[int]]],
) -> Iterator[RoundReport]:
    """ Audit several rounds, yielding one independent report per round.

        Each item is a ``(section, observations)`` pair.  Reports are
        numbered by position and never merged, even when rounds share
        record content; an incomplete round does not change another
        round's conclusions.
    """
    for round_number, (section, observations) in enumerate(rounds):
        yield audit_round(section, observations, round_id=round_number)
