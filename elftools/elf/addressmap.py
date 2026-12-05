#-------------------------------------------------------------------------------
# elftools: elf/addressmap.py
#
# Address-ordered views of PT_LOAD mappings.
#
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

FILE_KIND = 'file'
ZERO_KIND = 'zero'
UNMAPPED_KIND = 'unmapped'
TRUNCATED_KIND = 'truncated'
OVERLAP_KIND = 'overlap'


class AddressCandidate(NamedTuple):
    """One PT_LOAD source covering an atomic address interval."""

    segment_index: int
    start: int
    end: int
    kind: str
    file_offset: int | None
    declared_file_offset: int | None
    segment: Any
    source_file_length: int | None


class AddressInterval(NamedTuple):
    """An atomic half-open address cell in a queried range."""

    start: int
    end: int
    kind: str
    file_offset: int | None
    candidates: tuple[AddressCandidate, ...]

    @property
    def length(self) -> int:
        return self.end - self.start


class AddressIntervalView(list[AddressInterval]):
    """Address-sorted interval cells, plus all candidate occurrences."""

    candidates: tuple[AddressCandidate, ...]

    def __init__(
            self,
            intervals: Iterable[AddressInterval],
            candidates: Iterable[AddressCandidate]) -> None:
        super().__init__(intervals)
        self.candidates = tuple(candidates)


class _SourceSpan(NamedTuple):
    segment_index: int
    start: int
    end: int
    kind: str
    base_file_offset: int | None
    base_declared_file_offset: int | None
    segment: Any
    source_file_length: int | None


class _Occurrence(NamedTuple):
    segment_index: int
    start: int
    end: int
    kind: str
    file_offset_at_start: int | None
    declared_file_offset_at_start: int | None
    segment: Any
    source_file_length: int | None


def build_address_intervals(
        segments: Iterable[Any],
        start: int,
        end: int,
        *,
        source_file_length: int | None = None) -> AddressIntervalView:
    """Split ``[start, end)`` at PT_LOAD file, zero, truncation and gap edges.

    The returned list contains one cell for every boundary in the selected
    range. A cell with one source uses that source's kind and file offset;
    cells covered by multiple PT_LOAD candidates use ``overlap`` and retain
    every candidate. Work is proportional to the number of segment boundary
    events, not to the number of address bytes in the request. No zero-filled
    buffer is allocated by this query.
    """
    if start < 0:
        raise ValueError('start must be non-negative')
    if end < start:
        raise ValueError('end must be greater than or equal to start')
    if end == start:
        return AddressIntervalView((), ())

    spans: list[_SourceSpan] = []
    for segment_index, segment in enumerate(segments):
        vaddr = int(segment['p_vaddr'])
        file_offset = int(segment['p_offset'])
        filesz = int(segment['p_filesz'])
        try:
            memsz = int(segment['p_memsz'])
        except KeyError:
            memsz = filesz

        file_end = vaddr + filesz
        memory_end = vaddr + memsz

        if source_file_length is None:
            available_filesz = filesz
        else:
            available_filesz = max(
                0, min(filesz, source_file_length - file_offset))

        available_file_end = vaddr + available_filesz
        spans.append(_SourceSpan(
            segment_index=segment_index,
            start=vaddr,
            end=available_file_end,
            kind=FILE_KIND,
            base_file_offset=file_offset,
            base_declared_file_offset=file_offset,
            segment=segment,
            source_file_length=source_file_length,
        ))

        if available_filesz < filesz:
            spans.append(_SourceSpan(
                segment_index=segment_index,
                start=available_file_end,
                end=file_end,
                kind=TRUNCATED_KIND,
                base_file_offset=None,
                base_declared_file_offset=file_offset + available_filesz,
                segment=segment,
                source_file_length=source_file_length,
            ))

        if memsz > filesz:
            spans.append(_SourceSpan(
                segment_index=segment_index,
                start=file_end,
                end=memory_end,
                kind=ZERO_KIND,
                base_file_offset=None,
                base_declared_file_offset=None,
                segment=segment,
                source_file_length=source_file_length,
            ))

    occurrences: list[_Occurrence] = []
    boundaries = {start, end}
    for span in spans:
        occurrence_start = max(start, span.start)
        occurrence_end = min(end, span.end)
        if occurrence_start >= occurrence_end:
            continue

        if span.kind == FILE_KIND and span.base_file_offset is not None:
            file_offset = span.base_file_offset + (
                occurrence_start - span.start)
            declared_file_offset: int | None = file_offset
        elif (span.kind == TRUNCATED_KIND and
                span.base_declared_file_offset is not None):
            file_offset = None
            declared_file_offset = (
                span.base_declared_file_offset +
                (occurrence_start - span.start))
        else:
            file_offset = None
            declared_file_offset = None

        occurrences.append(_Occurrence(
            segment_index=span.segment_index,
            start=occurrence_start,
            end=occurrence_end,
            kind=span.kind,
            file_offset_at_start=file_offset,
            declared_file_offset_at_start=declared_file_offset,
            segment=span.segment,
            source_file_length=span.source_file_length,
        ))
        boundaries.add(occurrence_start)
        boundaries.add(occurrence_end)

    ordered_boundaries = sorted(boundaries)
    start_events: dict[int, list[_Occurrence]] = {}
    for occurrence in occurrences:
        start_events.setdefault(occurrence.start, []).append(occurrence)

    intervals: list[AddressInterval] = []
    candidates: list[AddressCandidate] = []
    active: list[_Occurrence] = []

    for cell_start, cell_end in zip(
            ordered_boundaries, ordered_boundaries[1:]):
        active.extend(start_events.get(cell_start, ()))
        active = [
            occurrence for occurrence in active
            if occurrence.end > cell_start
        ]

        cell_candidates: list[AddressCandidate] = []
        for occurrence in sorted(active, key=lambda item: item.segment_index):
            offset_in_occurrence = cell_start - occurrence.start
            candidate_file_offset: int | None = None
            candidate_declared_offset: int | None = None
            if (occurrence.kind == FILE_KIND and
                    occurrence.file_offset_at_start is not None):
                candidate_file_offset = (
                    occurrence.file_offset_at_start + offset_in_occurrence)
                candidate_declared_offset = candidate_file_offset
            elif occurrence.kind == TRUNCATED_KIND:
                if occurrence.declared_file_offset_at_start is None:
                    candidate_declared_offset = None
                else:
                    candidate_declared_offset = (
                        occurrence.declared_file_offset_at_start +
                        offset_in_occurrence)

            candidate = AddressCandidate(
                segment_index=occurrence.segment_index,
                start=cell_start,
                end=cell_end,
                kind=occurrence.kind,
                file_offset=candidate_file_offset,
                declared_file_offset=candidate_declared_offset,
                segment=occurrence.segment,
                source_file_length=occurrence.source_file_length,
            )
            cell_candidates.append(candidate)
            candidates.append(candidate)

        if not cell_candidates:
            interval = AddressInterval(
                start=cell_start,
                end=cell_end,
                kind=UNMAPPED_KIND,
                file_offset=None,
                candidates=(),
            )
        elif len(cell_candidates) == 1:
            only_candidate = cell_candidates[0]
            interval = AddressInterval(
                start=cell_start,
                end=cell_end,
                kind=only_candidate.kind,
                file_offset=only_candidate.file_offset,
                candidates=tuple(cell_candidates),
            )
        else:
            interval = AddressInterval(
                start=cell_start,
                end=cell_end,
                kind=OVERLAP_KIND,
                file_offset=None,
                candidates=tuple(cell_candidates),
            )
        intervals.append(interval)

    return AddressIntervalView(intervals, candidates)
