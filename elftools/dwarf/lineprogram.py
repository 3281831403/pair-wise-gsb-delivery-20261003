#-------------------------------------------------------------------------------
# elftools: dwarf/lineprogram.py
#
# DWARF line number program
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import copy
import os
from collections.abc import Iterable, Iterator
from functools import cached_property
from typing import IO, TYPE_CHECKING, Any, NamedTuple

from ..common.exceptions import DWARFError
from ..common.utils import struct_parse
from .constants import DW_LNE, DW_LNS

if TYPE_CHECKING:
    from ..construct.lib.container import Container
    from .structs import DWARFStructs


# LineProgramEntry - an entry in the line program.
# A line program is a sequence of encoded entries. Some of these entries add a
# new LineState (mapping between line and address), and some don't.
#
# command:
#   The command/opcode - always numeric. For standard commands - it's the opcode
#   that can be matched with one of the DW_LNS constants. For extended commands
#   it's the extended opcode that can be matched with one of the DW_LNE
#   constants. For special commands, it's the opcode itself.
#
# args:
#   A list of decoded arguments of the command.
#
# is_extended:
#   Since extended commands are encoded by a zero followed by an extended
#   opcode, and these extended opcodes overlap with other opcodes, this
#   flag is needed to mark that the command has an extended opcode.
#
# state:
#   For commands that add a new state, it's the relevant LineState object.
#   For commands that don't add a new state, it's None.
#
class LineProgramEntry(NamedTuple):
    command: int
    is_extended: bool
    args: list[int]
    state: LineState | None


class LineState:
    """ Represents a line program state (or a "row" in the matrix
        describing debug location information for addresses).
        The instance variables of this class are the "state machine registers"
        described in section 6.2.2 of DWARFv3
    """
    def __init__(self, default_is_stmt: int) -> None:
        self.address = 0
        self.file = 1
        self.line = 1
        self.column = 0
        self.op_index = 0
        self.is_stmt = default_is_stmt
        self.basic_block = False
        self.end_sequence = False
        self.prologue_end = False
        self.epilogue_begin = False
        self.isa = 0
        self.discriminator = 0

    def __repr__(self) -> str:
        return '\n'.join((
            f'<LineState {id(self):x}:',
            f'  address = 0x{self.address:x}',
            *(
                f'  {attr} = {getattr(self, attr)}'
                for attr in ('file', 'line', 'column', 'is_stmt', 'basic_block',
                    'end_sequence', 'prologue_end', 'epilogue_begin', 'isa',
                    'discriminator')
            ),
            '>',
        ))


class LineAddressRange(tuple[int, int]):
    """ A half-open address range covered by one source position.

        start and end are target-machine addresses. The range includes
        start but excludes end, just like a line program sequence. The
        entry and sequence members point back at the decoded row and the
        sequence it belongs to, so callers can inspect the complete state
        (file index, line, column, ...) and use the line program's own file
        table to resolve the file.
    """
    entry: LineProgramEntry | None
    sequence: LineSequence | None

    def __new__(
        cls,
        start: int,
        end: int,
        entry: LineProgramEntry | None = None,
        sequence: LineSequence | None = None,
    ) -> LineAddressRange:
        result = super().__new__(cls, (start, end))
        # tuple subclasses without __slots__ carry their extra context in
        # the instance dictionary.
        result.entry = entry
        result.sequence = sequence
        return result

    @property
    def start(self) -> int:
        return self[0]

    @property
    def end(self) -> int:
        return self[1]

    @property
    def start_address(self) -> int:
        return self[0]

    @property
    def end_address(self) -> int:
        return self[1]

    @property
    def state(self) -> LineState | None:
        return self.entry.state if self.entry is not None else None

    @property
    def file(self) -> int | None:
        state = self.state
        return state.file if state is not None else None

    @property
    def line(self) -> int | None:
        state = self.state
        return state.line if state is not None else None

    @property
    def file_entry(self) -> Any:
        state = self.state
        if state is None or self.sequence is None:
            return None
        return self.sequence.line_program.get_file_entry(state.file)

    def __repr__(self) -> str:
        return (f'LineAddressRange(start={self.start}, end={self.end}, '
                f'entry={self.entry!r})')


class LineSequence:
    """ One independent sequence of decoded line program rows.

        A DWARF line program may contain several sequences, each terminated
        by DW_LNE.end_sequence. A sequence covers [start_address,
        end_address): the end_sequence address itself is not attributed to
        the last source row. This class is also a sequence over its rows, so
        callers that only need the entries can iterate it directly.

        Instances are produced lazily by LineProgram.get_entries_by_sequence()
        and are likewise available through get_sequences().
    """
    def __init__(
        self,
        line_program: LineProgram,
        index: int,
        entries: list[LineProgramEntry],
        end_entry: LineProgramEntry | None,
    ) -> None:
        self.line_program = line_program
        self.index = index
        self.entries = entries
        self.end_entry = end_entry

        self._maximum_operations_per_instruction = (
            line_program.header.get('maximum_operations_per_instruction') or 1)

        if entries:
            first_state = entries[0].state
            assert first_state is not None
            self.start_address = first_state.address
            self.start_op_index = first_state.op_index
        elif end_entry is not None and end_entry.state is not None:
            self.start_address = end_entry.state.address
            self.start_op_index = end_entry.state.op_index
        else:
            self.start_address = 0
            self.start_op_index = 0

        if end_entry is not None and end_entry.state is not None:
            self.end_address = end_entry.state.address
            self.end_op_index = end_entry.state.op_index
        elif entries and entries[-1].state is not None:
            self.end_address = entries[-1].state.address
            self.end_op_index = entries[-1].state.op_index
        else:
            self.end_address = self.start_address
            self.end_op_index = self.start_op_index

    @property
    def begin_address(self) -> int:
        return self.start_address

    @property
    def stop_address(self) -> int:
        return self.end_address

    @property
    def start(self) -> int:
        return self.start_address

    @property
    def end(self) -> int:
        return self.end_address

    @property
    def rows(self) -> list[LineProgramEntry]:
        return self.entries

    @property
    def all_entries(self) -> list[LineProgramEntry]:
        if self.end_entry is None:
            return list(self.entries)
        return [*self.entries, self.end_entry]

    @property
    def start_virtual_address(self) -> int:
        return self._virtual_position(self.start_address, self.start_op_index)

    @property
    def end_virtual_address(self) -> int:
        return self._virtual_position(self.end_address, self.end_op_index)

    def __iter__(self) -> Iterator[LineProgramEntry]:
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)

    def __getitem__(self, index: int) -> LineProgramEntry:
        return self.entries[index]

    def __repr__(self) -> str:
        return (f'<LineSequence {self.index}: '
                f'0x{self.start_address:x}..0x{self.end_address:x}, '
                f'{len(self.entries)} rows>')

    def covers(self, address: int, op_index: int | None = None) -> bool:
        """ Whether this sequence attributes the given address (or the
            given operation within it) to some source row.
        """
        if op_index is not None:
            position = self._virtual_position(address, op_index)
            return self.start_virtual_address <= position < self.end_virtual_address
        return self.start_address <= address < self.end_address

    def lookup_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineLookupResult:
        """ Return the candidate rows this sequence has for an address.

            With op_index omitted, every row that starts at the requested
            machine address is retained as a candidate. This is how a VLIW
            sequence exposes the several operation positions that share one
            address. The selected row is the last candidate in execution
            order. Supplying op_index narrows the answer to the operation
            at that position.
        """
        candidates: list[LineProgramEntry] = []
        for position, entry in enumerate(self.entries):
            state = entry.state
            assert state is not None
            start = self._entry_virtual_address(position)
            end = self._entry_end_virtual_address(position)
            if op_index is not None:
                query = self._virtual_position(address, op_index)
                if start <= query < end:
                    candidates.append(entry)
            else:
                # Rows starting at the same machine address are all real
                # candidates, even when they refer to different VLIW
                # operation positions. Rows covering a gap between two
                # addresses are candidates as well.
                if state.address == address and start < end:
                    candidates.append(entry)
                elif address != state.address and start <= self._virtual_position(
                        address, self._maximum_operations_per_instruction - 1) < end:
                    candidates.append(entry)

        selected = candidates[-1] if candidates else None
        if not candidates:
            reason = 'address is not covered by this sequence'
        elif len(candidates) == 1:
            reason = 'the only row covering the address'
        elif op_index is None:
            reason = ('several rows share this address (VLIW operation '
                      'positions); selected the last one')
        else:
            reason = 'the row covering the requested operation position'

        return LineLookupResult(
            candidates,
            address=address,
            op_index=op_index,
            sequences=[self] if candidates else [],
            selected=selected,
            reason=reason,
        )

    def lookup(self, address: int, op_index: int | None = None) -> LineLookupResult:
        """ Alias for lookup_address(). """
        return self.lookup_address(address, op_index)

    def iter_address_ranges(
        self,
        *,
        file: int | None = None,
        line: int | None = None,
        column: int | None = None,
        discriminator: int | None = None,
        start_address: int | None = None,
        end_address: int | None = None,
        merge: bool = True,
    ) -> Iterator[LineAddressRange]:
        """ Yield the address ranges of this sequence whose rows match the
            requested source position. The ranges never extend past the
            sequence's end address, so addresses in another sequence or in
            the gap after this one are not attributed to this source row.
        """
        previous: LineAddressRange | None = None
        previous_key: tuple[Any, ...] | None = None

        for position, entry in enumerate(self.entries):
            state = entry.state
            assert state is not None
            if not _state_matches_source(
                    state, file=file, line=line, column=column,
                    discriminator=discriminator):
                previous = None
                previous_key = None
                continue

            begin = state.address
            if position + 1 < len(self.entries):
                next_state = self.entries[position + 1].state
                assert next_state is not None
                finish = next_state.address
            else:
                finish = self.end_address
            if begin >= finish:
                previous = None
                previous_key = None
                continue

            if start_address is not None and finish <= start_address:
                previous = None
                previous_key = None
                continue
            if end_address is not None and begin >= end_address:
                previous = None
                previous_key = None
                continue
            if start_address is not None:
                begin = max(begin, start_address)
            if end_address is not None:
                finish = min(finish, end_address)
            if begin >= finish:
                previous = None
                previous_key = None
                continue

            key = (state.file, state.line, state.column,
                   state.is_stmt, state.discriminator)
            if (merge and previous is not None and previous.end == begin and
                    previous_key == key):
                previous = LineAddressRange(
                    start=previous.start,
                    end=finish,
                    entry=previous.entry,
                    sequence=self,
                )
                yield previous
            else:
                previous = LineAddressRange(
                    start=begin,
                    end=finish,
                    entry=entry,
                    sequence=self,
                )
                yield previous
            previous_key = key

    def get_address_ranges_for_source(
        self,
        file: int | None = None,
        line: int | None = None,
        column: int | None = None,
        discriminator: int | None = None,
        *,
        start_address: int | None = None,
        end_address: int | None = None,
        merge: bool = True,
    ) -> list[LineAddressRange]:
        """ Sequence-local version of LineProgram's source lookup. """
        return list(self.iter_address_ranges(
            file=file,
            line=line,
            column=column,
            discriminator=discriminator,
            start_address=start_address,
            end_address=end_address,
            merge=merge,
        ))

    def address_ranges_for_source(
        self,
        file: int | None = None,
        line: int | None = None,
        column: int | None = None,
        discriminator: int | None = None,
        *,
        start_address: int | None = None,
        end_address: int | None = None,
        merge: bool = True,
    ) -> list[LineAddressRange]:
        """ Alias for get_address_ranges_for_source(). """
        return self.get_address_ranges_for_source(
            file=file,
            line=line,
            column=column,
            discriminator=discriminator,
            start_address=start_address,
            end_address=end_address,
            merge=merge,
        )

    def _entry_virtual_address(self, position: int) -> int:
        state = self.entries[position].state
        assert state is not None
        return self._virtual_position(state.address, state.op_index)

    def _entry_end_virtual_address(self, position: int) -> int:
        if position + 1 < len(self.entries):
            return self._entry_virtual_address(position + 1)
        return self.end_virtual_address

    def _virtual_position(self, address: int, op_index: int) -> int:
        return (address * self._maximum_operations_per_instruction +
                op_index)


class LineLookupResult(list):
    """ The rows that answer an address lookup.

        The object is a list of candidate LineProgramEntry rows, in line
        program execution order. selected is the row chosen as the answer
        (the last candidate), state is its LineState, file is the raw file
        index from that state, and file_entry resolves that index through
        this line program's own header. Resolving through the originating
        line program is important: file indices are local to a CU's line
        table and must not be cached across compile units.
    """
    def __init__(
        self,
        entries: Iterable[LineProgramEntry],
        *,
        address: int,
        op_index: int | None,
        sequences: list[LineSequence],
        selected: LineProgramEntry | None,
        reason: str,
    ) -> None:
        super().__init__(entries)
        self.address = address
        self.op_index = op_index
        self.sequences = sequences
        self.selected = selected
        self.reason = reason

    def __eq__(self, other: object) -> bool:
        if isinstance(other, LineProgramEntry):
            return self.selected == other
        if isinstance(other, LineState):
            return self.state == other
        if (isinstance(other, (list, tuple)) and all(
                isinstance(item, LineState) for item in other)):
            return self.states == list(other)
        return list.__eq__(self, other)

    __hash__ = None

    @property
    def candidates(self) -> list[LineProgramEntry]:
        return list(self)

    @property
    def states(self) -> list[LineState]:
        return [entry.state for entry in self if entry.state is not None]

    @property
    def state(self) -> LineState | None:
        return self.selected.state if self.selected is not None else None

    @property
    def entry(self) -> LineProgramEntry | None:
        return self.selected

    @property
    def selected_entry(self) -> LineProgramEntry | None:
        return self.selected

    @property
    def selected_state(self) -> LineState | None:
        return self.state

    @property
    def selected_op_index(self) -> int | None:
        state = self.state
        return state.op_index if state is not None else None

    @property
    def candidates_by_op_index(self) -> dict[int, LineProgramEntry]:
        return {
            entry.state.op_index: entry
            for entry in self
            if entry.state is not None
        }

    @property
    def file(self) -> int | None:
        state = self.state
        return state.file if state is not None else None

    @property
    def file_entry(self) -> Any:
        state = self.state
        if state is None:
            return None
        sequence = self.sequences[-1] if self.sequences else None
        if sequence is None:
            return None
        return sequence.line_program.get_file_entry(state.file)

    @property
    def sequence(self) -> LineSequence | None:
        return self.sequences[-1] if self.sequences else None

    def explain(self) -> str:
        if self.selected is None:
            return f'address 0x{self.address:x}: {self.reason}'
        state = self.selected.state
        assert state is not None
        return (f'address 0x{self.address:x}: selected file {state.file}, '
                f'line {state.line}, column {state.column} '
                f'(op_index {state.op_index}); {self.reason}')

    @property
    def explanation(self) -> str:
        return self.explain()


# A descriptive alias for callers that prefer the fully qualified name.
LineProgramSequence = LineSequence
LineProgramAddressRange = LineAddressRange
LineAddressLookup = LineLookupResult


def _state_matches_source(
    state: LineState,
    *,
    file: int | None,
    line: int | None,
    column: int | None,
    discriminator: int | None,
) -> bool:
    if file is not None and state.file != file:
        return False
    if line is not None and state.line != line:
        return False
    if column is not None and state.column != column:
        return False
    if discriminator is not None and state.discriminator != discriminator:
        return False
    return True


class LineProgram:
    """ Builds a "line table", which is essentially the matrix described
        in section 6.2 of DWARFv3. It's a list of LineState objects,
        sorted by increasing address, so it can be used to obtain the
        state information for each address.
    """
    def __init__(
        self,
        header: Container,
        stream: IO[bytes],
        structs: DWARFStructs,
        program_start_offset: int,
        program_end_offset: int,
    ) -> None:
        """
            header:
                The header of this line program. Note: LineProgram may modify
                its header by appending file entries if DW_LNE.define_file
                instructions are encountered.

            stream:
                The stream this program can be read from.

            structs:
                A DWARFStructs instance suitable for this line program

            program_{start|end}_offset:
                Offset in the debug_line section stream where this program
                starts (the actual program, after the header), and where it
                ends.
                The actual range includes start but not end: [start, end - 1]
        """
        self.stream = stream
        self.header = header
        self.structs = structs
        self.program_start_offset = program_start_offset
        self.program_end_offset = program_end_offset

    def get_entries(self) -> list[LineProgramEntry]:
        """ Get the decoded entries for this line program. Return a list of
            LineProgramEntry objects.
            Note that this contains more information than absolutely required
            for the line table. The line table can be easily extracted from
            the list of entries by looking only at entries with non-None
            state. The extra information is mainly for the purposes of display
            with readelf and debugging.
        """
        return self._decode_line_program

    def get_entries_by_sequence(self) -> list[LineSequence]:
        """ Get the decoded entries grouped by independent line sequences.

            Unlike get_entries(), which preserves the complete execution
            trace including every non-state command, this view splits the
            rows at DW_LNE.end_sequence. Each returned LineSequence is
            itself iterable over its rows and exposes start_address and
            end_address. The index is built lazily, per line program; it
            does not force the caller to walk every CU in the file.
        """
        return list(self._sequences)

    @property
    def sequences(self) -> list[LineSequence]:
        """ The lazily built sequence index. """
        return self.get_entries_by_sequence()

    @property
    def sequence_index(self) -> LineProgram:
        """ A lightweight per-line-program address index handle. """
        return self

    def get_address_index(self) -> LineProgram:
        """ Alias for sequence_index. """
        return self

    def get_sequence(self, index: int) -> LineSequence:
        """ Get one LineSequence by its position. """
        return self._sequences[index]

    def get_sequences(self) -> list[LineSequence]:
        """ Alias for get_entries_by_sequence(). """
        return self.get_entries_by_sequence()

    def get_line_sequences(self) -> list[LineSequence]:
        """ Alias for get_entries_by_sequence(). """
        return self.get_entries_by_sequence()

    def get_entries_in_sequence(self, index: int) -> list[LineProgramEntry]:
        """ Get the decoded rows of one sequence by its position. """
        return list(self._sequences[index].entries)

    def get_sequence_entries(self) -> list[LineSequence]:
        """ Alias for get_entries_by_sequence(). """
        return self.get_entries_by_sequence()

    def lookup_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineLookupResult:
        """ Look up source rows for an address in this line program.

            The lookup respects sequence boundaries: an address between two
            sequences, at an end_sequence address, before the first row, or
            after the last row has no attributed source position. When
            several rows share the same address (VLIW operation positions),
            all of them are returned as candidates and the last one is
            selected. Pass op_index to ask for one operation position.
        """
        candidates: list[LineProgramEntry] = []
        covering_sequences: list[LineSequence] = []
        for sequence in self._sequences:
            result = sequence.lookup_address(address, op_index)
            if result:
                candidates.extend(result)
                covering_sequences.append(sequence)

        if not candidates:
            return LineLookupResult(
                [], address=address, op_index=op_index, sequences=[],
                selected=None,
                reason='address is not covered by any sequence')

        if len(covering_sequences) > 1:
            reason = ('several sequences cover this address; '
                      'selected the last candidate')
        elif len(candidates) > 1 and op_index is None:
            reason = ('several rows share this address (VLIW operation '
                      'positions); selected the last one')
        else:
            reason = 'the row covering the requested address'
        return LineLookupResult(
            candidates,
            address=address,
            op_index=op_index,
            sequences=covering_sequences,
            selected=candidates[-1],
            reason=reason,
        )

    def __call__(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineLookupResult:
        """ Make a LineProgram usable directly as an address index. """
        return self.lookup_address(address, op_index)

    def get_entries_for_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineLookupResult:
        """ Alias for lookup_address(); the result is list-like. """
        return self.lookup_address(address, op_index)

    def find_entries_by_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineLookupResult:
        """ Alias for lookup_address(). """
        return self.lookup_address(address, op_index)

    def get_source_for_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineState | None:
        """ The selected LineState for an address, or None. """
        return self.lookup_address(address, op_index).state

    def get_states_for_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> list[LineState]:
        """ All candidate LineStates for an address. """
        return self.lookup_address(address, op_index).states

    def get_location_for_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineState | None:
        """ Alias for get_source_for_address(). """
        return self.get_source_for_address(address, op_index)

    def get_entry_for_address(
        self,
        address: int,
        op_index: int | None = None,
    ) -> LineProgramEntry | None:
        """ The selected row for an address, or None when it has no owner. """
        return self.lookup_address(address, op_index).selected

    def get_address_ranges_for_source(
        self,
        file: int | LineState | LineProgramEntry | None = None,
        line: int | None = None,
        column: int | None = None,
        discriminator: int | None = None,
        *,
        start_address: int | None = None,
        end_address: int | None = None,
        merge: bool = True,
    ) -> list[LineAddressRange]:
        """ Find the address ranges actually covered by a source position.

            file is the raw, line-table-local file index (as in
            LineState.file), not a filename. The first argument may also be
            a LineState or LineProgramEntry, in which case its file, line
            and column are used. Only rows belonging to this line program's
            sequences are considered; the returned ranges are clipped to
            the sequence end and optionally to the start_address/end_address
            query window.
        """
        if isinstance(file, LineProgramEntry):
            source = file.state
            if source is None:
                return []
            file = source.file
            if line is None:
                line = source.line
            if column is None:
                column = source.column
            if discriminator is None:
                discriminator = source.discriminator
        elif isinstance(file, LineState):
            source = file
            file = source.file
            if line is None:
                line = source.line
            if column is None:
                column = source.column
            if discriminator is None:
                discriminator = source.discriminator

        ranges: list[LineAddressRange] = []
        for sequence in self._sequences:
            ranges.extend(sequence.iter_address_ranges(
                file=file,
                line=line,
                column=column,
                discriminator=discriminator,
                start_address=start_address,
                end_address=end_address,
                merge=merge,
            ))
        return ranges

    def get_address_ranges_for_line(
        self,
        line: int,
        file: int | None = None,
        *,
        column: int | None = None,
        discriminator: int | None = None,
        start_address: int | None = None,
        end_address: int | None = None,
        merge: bool = True,
    ) -> list[LineAddressRange]:
        """ Convenience wrapper for source lookups that know the line. """
        return self.get_address_ranges_for_source(
            file=file,
            line=line,
            column=column,
            discriminator=discriminator,
            start_address=start_address,
            end_address=end_address,
            merge=merge,
        )

    def get_entries_for_source(
        self,
        file: int | LineState | LineProgramEntry | None = None,
        line: int | None = None,
        column: int | None = None,
        discriminator: int | None = None,
    ) -> list[LineProgramEntry]:
        """ Get the decoded rows matching a source position, in line
            program execution order.
        """
        if isinstance(file, LineProgramEntry):
            state = file.state
            if state is None:
                return []
            file = state.file
            if line is None:
                line = state.line
            if column is None:
                column = state.column
            if discriminator is None:
                discriminator = state.discriminator
        elif isinstance(file, LineState):
            state = file
            file = state.file
            if line is None:
                line = state.line
            if column is None:
                column = state.column
            if discriminator is None:
                discriminator = state.discriminator

        return [
            entry
            for sequence in self._sequences
            for entry in sequence.entries
            if entry.state is not None and _state_matches_source(
                entry.state, file=file, line=line, column=column,
                discriminator=discriminator)
        ]

    def get_addresses_for_source(
        self,
        file: int | LineState | LineProgramEntry | None = None,
        line: int | None = None,
        column: int | None = None,
        discriminator: int | None = None,
        *,
        start_address: int | None = None,
        end_address: int | None = None,
        merge: bool = True,
    ) -> list[LineAddressRange]:
        """ Alias for get_address_ranges_for_source(). """
        return self.get_address_ranges_for_source(
            file=file,
            line=line,
            column=column,
            discriminator=discriminator,
            start_address=start_address,
            end_address=end_address,
            merge=merge,
        )

    def get_ranges_for_source(
        self,
        file: int | LineState | LineProgramEntry | None = None,
        line: int | None = None,
        column: int | None = None,
        discriminator: int | None = None,
        *,
        start_address: int | None = None,
        end_address: int | None = None,
        merge: bool = True,
    ) -> list[LineAddressRange]:
        """ Alias for get_address_ranges_for_source(). """
        return self.get_address_ranges_for_source(
            file=file,
            line=line,
            column=column,
            discriminator=discriminator,
            start_address=start_address,
            end_address=end_address,
            merge=merge,
        )

    def get_file_entry(self, file_index: int) -> Any:
        """ Resolve a raw LineState.file index through this line program's
            own file table. DWARF versions before 5 number file entries
            from 1, while DWARF 5 numbers them from 0.
        """
        file_entries = self.header['file_entry']
        index = file_index
        if self.header['version'] < 5:
            index -= 1
        if 0 <= index < len(file_entries):
            return file_entries[index]
        return None

    def get_file_entry_for(self, file_index: int) -> Any:
        """ Alias for get_file_entry(). """
        return self.get_file_entry(file_index)

    #------ PRIVATE ------#

    def __getitem__(self, name: str) -> Any:
        """ Implement dict-like access to header entries
        """
        return self.header[name]

    @cached_property
    def _sequences(self) -> list[LineSequence]:
        """ Build a local, lazy sequence index from the decoded line
            program. get_entries() itself is left untouched.
        """
        sequences: list[LineSequence] = []
        rows: list[LineProgramEntry] = []
        for entry in self._decode_line_program:
            if entry.state is None:
                continue
            if entry.state.end_sequence:
                sequences.append(LineSequence(
                    self, len(sequences), rows, entry))
                rows = []
            else:
                rows.append(entry)
        if rows:
            # A malformed program without a terminating end_sequence still
            # gets a bounded view: the last row owns no address beyond
            # itself, and no following rows are invented.
            sequences.append(LineSequence(self, len(sequences), rows, None))
        return sequences

    @cached_property
    def _decode_line_program(self) -> list[LineProgramEntry]:
        entries = []
        state = LineState(self.header['default_is_stmt'])

        def add_entry_new_state(cmd: int, args: list[int], is_extended: bool = False) -> None:
            # Add an entry that sets a new state.
            # After adding, clear some state registers.
            entries.append(LineProgramEntry(
                cmd, is_extended, args, copy.copy(state)))
            state.discriminator = 0
            state.basic_block = False
            state.prologue_end = False
            state.epilogue_begin = False

        def add_entry_old_state(cmd: int, args: list[int], is_extended: bool = False) -> None:
            # Add an entry that doesn't visibly set a new state
            entries.append(LineProgramEntry(cmd, is_extended, args, None))

        offset = self.program_start_offset
        while offset < self.program_end_offset:
            opcode: int = struct_parse(
                self.structs.the_Dwarf_uint8,
                self.stream,
                offset)

            # As an exercise in avoiding premature optimization, if...elif
            # chains are used here for standard and extended opcodes instead
            # of dispatch tables. This keeps the code much cleaner. Besides,
            # the majority of instructions in a typical program are special
            # opcodes anyway.
            if opcode >= self.header['opcode_base']:
                # Special opcode (follow the recipe in 6.2.5.1)
                maximum_operations_per_instruction: int = self['maximum_operations_per_instruction']
                adjusted_opcode: int = opcode - self['opcode_base']
                operation_advance: int = adjusted_opcode // self['line_range']
                address_addend: int = (
                    self['minimum_instruction_length'] *
                        ((state.op_index + operation_advance) //
                          maximum_operations_per_instruction))
                state.address += address_addend
                state.op_index = (state.op_index + operation_advance) % maximum_operations_per_instruction
                line_addend: int = self['line_base'] + (adjusted_opcode % self['line_range'])
                state.line += line_addend
                add_entry_new_state(
                    opcode, [line_addend, address_addend, state.op_index])
            elif opcode == 0:
                # Extended opcode: start with a zero byte, followed by
                # instruction size and the instruction itself.
                inst_len: int = struct_parse(self.structs.the_Dwarf_uleb128,
                                        self.stream)
                ex_opcode: int = struct_parse(self.structs.the_Dwarf_uint8,
                                         self.stream)

                if ex_opcode == DW_LNE.end_sequence:
                    state.end_sequence = True
                    state.is_stmt = 0
                    add_entry_new_state(ex_opcode, [], is_extended=True)
                    # reset state
                    state = LineState(self.header['default_is_stmt'])
                elif ex_opcode == DW_LNE.set_address:
                    operand: int = struct_parse(self.structs.the_Dwarf_target_addr,
                                           self.stream)
                    state.address = operand
                    add_entry_old_state(ex_opcode, [operand], is_extended=True)
                elif ex_opcode == DW_LNE.define_file:
                    operand = struct_parse(
                        self.structs.Dwarf_lineprog_file_entry, self.stream)
                    self['file_entry'].append(operand)
                    add_entry_old_state(ex_opcode, [operand], is_extended=True)
                elif ex_opcode == DW_LNE.set_discriminator:
                    operand = struct_parse(self.structs.the_Dwarf_uleb128,
                                           self.stream)
                    state.discriminator = operand
                else:
                    # Unknown, but need to roll forward the stream because the
                    # length is specified. Seek forward inst_len - 1 because
                    # we've already read the extended opcode, which takes part
                    # in the length.
                    self.stream.seek(inst_len - 1, os.SEEK_CUR)
            else: # 0 < opcode < opcode_base
                # Standard opcode
                if opcode == DW_LNS.copy:
                    add_entry_new_state(opcode, [])
                elif opcode == DW_LNS.advance_pc:
                    operand = struct_parse(self.structs.the_Dwarf_uleb128,
                                           self.stream)
                    address_addend = (
                        operand * self.header['minimum_instruction_length'])
                    state.address += address_addend
                    add_entry_old_state(opcode, [address_addend])
                elif opcode == DW_LNS.advance_line:
                    operand = struct_parse(self.structs.the_Dwarf_sleb128,
                                           self.stream)
                    state.line += operand
                elif opcode == DW_LNS.set_file:
                    operand = struct_parse(self.structs.the_Dwarf_uleb128,
                                           self.stream)
                    state.file = operand
                    add_entry_old_state(opcode, [operand])
                elif opcode == DW_LNS.set_column:
                    operand = struct_parse(self.structs.the_Dwarf_uleb128,
                                           self.stream)
                    state.column = operand
                    add_entry_old_state(opcode, [operand])
                elif opcode == DW_LNS.negate_stmt:
                    state.is_stmt = not state.is_stmt
                    add_entry_old_state(opcode, [])
                elif opcode == DW_LNS.set_basic_block:
                    state.basic_block = True
                    add_entry_old_state(opcode, [])
                elif opcode == DW_LNS.const_add_pc:
                    adjusted_opcode = 255 - self['opcode_base']
                    address_addend = ((adjusted_opcode // self['line_range']) *
                                      self['minimum_instruction_length'])
                    state.address += address_addend
                    add_entry_old_state(opcode, [address_addend])
                elif opcode == DW_LNS.fixed_advance_pc:
                    operand = struct_parse(self.structs.the_Dwarf_uint16,
                                           self.stream)
                    state.address += operand
                    add_entry_old_state(opcode, [operand])
                elif opcode == DW_LNS.set_prologue_end:
                    state.prologue_end = True
                    add_entry_old_state(opcode, [])
                elif opcode == DW_LNS.set_epilogue_begin:
                    state.epilogue_begin = True
                    add_entry_old_state(opcode, [])
                elif opcode == DW_LNS.set_isa:
                    operand = struct_parse(self.structs.the_Dwarf_uleb128,
                                           self.stream)
                    state.isa = operand
                    add_entry_old_state(opcode, [operand])
                else:
                    raise DWARFError(f"Invalid standard line program opcode: {opcode}")
            offset = self.stream.tell()
        return entries
