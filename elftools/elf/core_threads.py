#-------------------------------------------------------------------------------
# elftools: elf/core_threads.py
#
# Thread-scoped register evidence from ELF core dump notes.
#
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from ..construct.lib.container import Container
    from .elffile import ELFFile


# Notes that describe the whole process rather than one thread.
_PROCESS_NOTE_TYPES = frozenset({
    'NT_PRPSINFO',
    'NT_TASKSTRUCT',
    'NT_AUXV',
    'NT_SIGINFO',
    'NT_FILE',
})
_PROCESS_NOTE_TYPE_NUMBERS = frozenset({
    3,          # NT_PRPSINFO
    4,          # NT_TASKSTRUCT
    6,          # NT_AUXV
    0x53494749, # NT_SIGINFO
    0x46494c45, # NT_FILE
})

# NT_X86_XSTATE is defined by the Linux owner, not by CORE. Keep its numeric
# form here so it remains visible as an unknown note to the low-level iterator.
_NT_X86_XSTATE = 0x202

_EXTENSION_KINDS = ('fpregset', 'xstate')
_EXTENSION_TYPE_LABELS = {
    'fpregset': 'NT_FPREGSET',
    'xstate': 'NT_X86_XSTATE',
}


_X86_64_GPR_NAMES = (
    'r15', 'r14', 'r13', 'r12', 'rbp', 'rbx', 'r11', 'r10', 'r9', 'r8',
    'rax', 'rcx', 'rdx', 'rsi', 'rdi', 'orig_rax', 'rip', 'cs', 'eflags',
    'rsp', 'ss', 'fs_base', 'gs_base', 'ds', 'es', 'fs', 'gs',
)

_I386_GPR_NAMES = (
    'ebx', 'ecx', 'edx', 'esi', 'edi', 'ebp', 'eax', 'ds', 'es', 'fs',
    'gs', 'orig_eax', 'eip', 'cs', 'eflags', 'esp', 'ss',
)

_X86_FP_NAMES = (
    'cwd', 'swd', 'ftw', 'fop', 'mxcsr', 'mxcr_mask',
    'st0', 'st1', 'st2', 'st3', 'st4', 'st5', 'st6', 'st7',
    'xmm0', 'xmm1', 'xmm2', 'xmm3', 'xmm4', 'xmm5', 'xmm6', 'xmm7',
    'xmm8', 'xmm9', 'xmm10', 'xmm11', 'xmm12', 'xmm13', 'xmm14', 'xmm15',
)

_X86_YMM_NAMES = tuple(f'ymm{i}' for i in range(16))


@dataclass(frozen=True, slots=True)
class CoreNoteIssue:
    """A note that could not be used as thread register evidence.

    ``note_type`` is kept in the same symbolic-or-numeric form as
    ``iter_notes()`` so callers can identify the exact kind of record that
    caused the attribution problem. ``thread_id`` is set when the issue is
    specific to one thread, such as a missing extension record.
    """

    note_type: str | int
    note_name: str | None
    note_offset: int | None
    reason: str
    thread_id: int | None = None
    detail: str = ''

    @property
    def n_type(self) -> str | int:
        return self.note_type

    @property
    def n_name(self) -> str | None:
        return self.note_name

    @property
    def n_offset(self) -> int | None:
        return self.note_offset


@dataclass
class CoreThread:
    """Register evidence for one thread in an ELF core file.

    The general-purpose registers come from the thread's ``NT_PRSTATUS``.
    ``FPREGSET`` and XSTATE records are paired with that same ``NT_PRSTATUS``
    even when process notes or unknown records occur between them. A register
    that was not present in the dump is represented by ``None``; a captured
    value of zero remains the integer ``0``.
    """

    thread_id: int | None
    prstatus: Container
    fpregset: Container | None
    xstate: Container | None
    notes: tuple[Container, ...]
    general_registers: dict[str, int | None]
    extended_registers: dict[str, int | None]
    raw_note_data: tuple[bytes, ...]
    issues: tuple[CoreNoteIssue, ...] = ()

    @property
    def pid(self) -> int | None:
        return self.thread_id

    @property
    def tid(self) -> int | None:
        return self.thread_id

    @property
    def prstatus_note(self) -> Container:
        return self.prstatus

    @property
    def fpregset_note(self) -> Container | None:
        return self.fpregset

    @property
    def xstate_note(self) -> Container | None:
        return self.xstate

    @property
    def gp_registers(self) -> dict[str, int | None]:
        return self.general_registers

    @property
    def pr_registers(self) -> dict[str, int | None]:
        return self.general_registers

    @property
    def regs(self) -> dict[str, int | None]:
        return self.general_registers

    @property
    def fp_registers(self) -> dict[str, int | None]:
        return self.extended_registers

    @property
    def registers(self) -> dict[str, int | None]:
        return {**self.general_registers, **self.extended_registers}

    @property
    def register_evidence(self) -> dict[str, int | None]:
        return self.registers

    @property
    def raw_bytes(self) -> bytes:
        return b''.join(self.raw_note_data)

    @property
    def raw(self) -> bytes:
        return self.raw_bytes

    @property
    def raw_size(self) -> int:
        return sum(len(data) for data in self.raw_note_data)

    @property
    def note_count(self) -> int:
        return len(self.notes)

    @property
    def complete(self) -> bool:
        return not self.issues

    def __getitem__(self, register_name: str) -> int | None:
        return self.registers[register_name]

    def __iter__(self) -> Iterator[str]:
        return iter(self.registers)

    def __len__(self) -> int:
        return len(self.registers)

    def get(self, register_name: str, default: int | None = None) -> int | None:
        return self.registers.get(register_name, default)

    def keys(self) -> Iterator[str]:
        return iter(self.registers)

    def items(self) -> Iterator[tuple[str, int | None]]:
        return iter(self.registers.items())

    def values(self) -> Iterator[int | None]:
        return iter(self.registers.values())


@dataclass(frozen=True)
class CoreThreadCollection:
    """All thread evidence in a core file, plus unattributed raw notes."""

    threads: tuple[CoreThread, ...]
    notes: tuple[Container, ...]
    process_notes: tuple[Container, ...]
    unassigned_notes: tuple[Container, ...]
    issues: tuple[CoreNoteIssue, ...] = ()

    def __iter__(self) -> Iterator[CoreThread]:
        return iter(self.threads)

    def __len__(self) -> int:
        return len(self.threads)

    def __getitem__(self, index: int) -> CoreThread:
        return self.threads[index]

    def get(self, thread_id: int, default: CoreThread | None = None) -> CoreThread | None:
        for thread in self.threads:
            if thread.thread_id == thread_id:
                return thread
        return default

    get_thread = get

    def iter_threads(self) -> Iterator[CoreThread]:
        return iter(self.threads)

    @property
    def raw_notes(self) -> tuple[Container, ...]:
        return self.notes

    @property
    def unknown_notes(self) -> tuple[Container, ...]:
        return tuple(
            note for note in self.notes
            if isinstance(note['n_type'], int)
        )

    @property
    def threads_by_id(self) -> dict[int, CoreThread]:
        return {
            thread.thread_id: thread
            for thread in self.threads
            if thread.thread_id is not None
        }

    @property
    def threads_by_tid(self) -> dict[int, CoreThread]:
        return self.threads_by_id


@dataclass(frozen=True)
class _RegisterLayout:
    pid_offset: int
    greg_offset: int | None
    greg_word_size: int
    gpr_names: tuple[str, ...]


def _layout_for(elffile: ELFFile) -> _RegisterLayout:
    machine = elffile['e_machine']
    if machine == 'EM_X86_64':
        return _RegisterLayout(32, 112, 8, _X86_64_GPR_NAMES)
    if machine == 'EM_386':
        return _RegisterLayout(24, 72, 4, _I386_GPR_NAMES)
    # These offsets are shared by the common 32-bit and 64-bit Linux core
    # layouts. Registers are left unnamed for architectures whose CORE
    # register ABI has not been mapped here.
    if elffile.elfclass == 64:
        return _RegisterLayout(32, None, 8, ())
    return _RegisterLayout(24, None, 4, ())


def _read_int(data: bytes, offset: int, size: int, little_endian: bool) -> int | None:
    if offset < 0 or offset + size > len(data):
        return None
    byte_order = 'little' if little_endian else 'big'
    value = int.from_bytes(data[offset:offset + size], byte_order, signed=False)
    # Linux PIDs are positive signed 32-bit values. Converting through the
    # signed form keeps consistency with readelf/GDB without mistaking pid 0.
    if size == 4 and value >= 0x80000000:
        value -= 0x100000000
    return value


def _decode_prstatus(
    note: Container,
    elffile: ELFFile,
) -> tuple[int | None, dict[str, int | None], bool]:
    data = note['n_descdata']
    layout = _layout_for(elffile)
    pid = _read_int(data, layout.pid_offset, 4, elffile.little_endian)
    registers: dict[str, int | None] = {
        name: None for name in layout.gpr_names
    }
    malformed = pid is None

    if layout.greg_offset is None or not layout.gpr_names:
        return pid, registers, malformed

    word_size = layout.greg_word_size
    for index, name in enumerate(layout.gpr_names):
        offset = layout.greg_offset + index * word_size
        if offset + word_size > len(data):
            malformed = True
            break
        registers[name] = _read_int(data, offset, word_size, elffile.little_endian)
    return pid, registers, malformed


def _decode_fpregset(
    note: Container,
    elffile: ELFFile,
) -> tuple[dict[str, int | None], bool]:
    data = note['n_descdata']
    registers: dict[str, int | None] = {name: None for name in _X86_FP_NAMES}

    if elffile['e_machine'] != 'EM_X86_64':
        return registers, False
    if len(data) < 512:
        return registers, True

    # x86_64 user_fpregs_struct: the first 32 bytes hold the x87 control
    # words and MXCSR, followed by 128 bytes of x87 register space and 256
    # bytes of XMM space.
    byte_order = 'little' if elffile.little_endian else 'big'
    registers['cwd'] = int.from_bytes(data[0:2], byte_order)
    registers['swd'] = int.from_bytes(data[2:4], byte_order)
    registers['ftw'] = int.from_bytes(data[4:6], byte_order)
    registers['fop'] = int.from_bytes(data[6:8], byte_order)
    registers['mxcsr'] = int.from_bytes(data[24:28], byte_order)
    registers['mxcr_mask'] = int.from_bytes(data[28:32], byte_order)
    for index in range(8):
        start = 32 + index * 16
        registers[f'st{index}'] = int.from_bytes(
            data[start:start + 16], byte_order)
    for index in range(16):
        start = 160 + index * 16
        registers[f'xmm{index}'] = int.from_bytes(
            data[start:start + 16], byte_order)
    return registers, False


def _decode_xstate(
    note: Container,
    elffile: ELFFile,
) -> tuple[dict[str, int | None], bool]:
    data = note['n_descdata']
    registers: dict[str, int | None] = {
        name: None for name in _X86_FP_NAMES + _X86_YMM_NAMES
    }

    if elffile['e_machine'] != 'EM_X86_64':
        return registers, False
    if len(data) < 576:
        return registers, True

    byte_order = 'little' if elffile.little_endian else 'big'
    for index in range(16):
        start = 160 + index * 16
        registers[f'xmm{index}'] = int.from_bytes(
            data[start:start + 16], byte_order)

    # The compacted XSAVE layout used by Linux places the upper 128 bits of
    # each YMM register immediately after the 64-byte XSAVE header.
    if len(data) >= 576 + 16 * 16:
        for index in range(16):
            high_start = 576 + index * 16
            low = data[160 + index * 16:176 + index * 16]
            high = data[high_start:high_start + 16]
            registers[f'ymm{index}'] = int.from_bytes(low + high, byte_order)
    return registers, False


def _note_type_label(note: Container) -> str | int:
    return note['n_type']


def _is_prstatus(note: Container) -> bool:
    return (
        note['n_name'] == 'CORE' and
        note['n_type'] in ('NT_PRSTATUS', 1)
    )


def _extension_kind(note: Container) -> str | None:
    if note['n_name'] == 'CORE' and note['n_type'] in ('NT_FPREGSET', 2):
        return 'fpregset'
    if (note['n_name'] in ('LINUX', 'CORE') and
            note['n_type'] == _NT_X86_XSTATE):
        return 'xstate'
    return None


def _is_process_note(note: Container) -> bool:
    return (
        note['n_name'] == 'CORE' and
        (note['n_type'] in _PROCESS_NOTE_TYPES or
         note['n_type'] in _PROCESS_NOTE_TYPE_NUMBERS)
    )


def _associate_extensions(
    primary_positions: tuple[int, ...],
    extension_positions: tuple[int, ...],
) -> dict[int, int]:
    """Map extension-note positions to indices in ``primary_positions``.

    Linux normally emits one register-extension note per thread in the same
    order as the PRSTATUS notes. Pairing by ordinal therefore survives
    process-level records or unknown notes being interleaved anywhere in the
    stream. When a record is missing or duplicated, adjacency is used to
    identify owners; anything that still cannot be established is left out
    rather than being attached to a possibly wrong thread.
    """
    count_primary = len(primary_positions)
    count_extension = len(extension_positions)
    if count_primary == 0 or count_extension == 0:
        return {}
    if count_extension == count_primary:
        return {
            position: owner for owner, position in enumerate(extension_positions)
        }

    owners: dict[int, int] = {}
    used_owners: set[int] = set()
    for position in extension_positions:
        owner = bisect_right(primary_positions, position) - 1
        if owner < 0 or owner in used_owners:
            continue
        owners[position] = owner
        used_owners.add(owner)
    return owners


def _load_core_notes(elffile: ELFFile) -> tuple[Container, ...]:
    notes: list[Container] = []
    for segment in elffile.iter_segments(type='PT_NOTE'):
        notes.extend(segment.iter_notes())
    if notes:
        return tuple(notes)

    # Some core files retain section headers but have no PT_NOTE mapping.
    for section in elffile.iter_sections(type='SHT_NOTE'):
        notes.extend(section.iter_notes())
    return tuple(notes)


def core_threads_from_notes(
    elffile: ELFFile,
    notes: Iterable[Container],
) -> CoreThreadCollection:
    """Group an already-read note stream into thread-scoped evidence."""
    note_list = tuple(notes)
    issue_list: list[CoreNoteIssue] = []
    process_notes: list[Container] = []
    unassigned_notes: list[Container] = []

    primary_positions: list[int] = []
    extension_positions: dict[str, list[int]] = {
        kind: [] for kind in _EXTENSION_KINDS
    }
    extension_kind_by_position: dict[int, str] = {}
    for position, note in enumerate(note_list):
        if _is_prstatus(note):
            primary_positions.append(position)
        else:
            kind = _extension_kind(note)
            if kind is not None:
                extension_positions[kind].append(position)
                extension_kind_by_position[position] = kind
            elif _is_process_note(note):
                process_notes.append(note)
            else:
                unassigned_notes.append(note)
                issue_list.append(CoreNoteIssue(
                    note_type=_note_type_label(note),
                    note_name=note['n_name'],
                    note_offset=note['n_offset'],
                    reason='unknown_type',
                ))

    primary_t = tuple(primary_positions)
    extension_owners: dict[int, int] = {}
    for kind in _EXTENSION_KINDS:
        positions = tuple(extension_positions[kind])
        for position, owner in _associate_extensions(
                primary_t, positions).items():
            extension_owners[position] = owner

    # Any extension that could not be paired is still exposed as raw data.
    for kind in _EXTENSION_KINDS:
        for position in extension_positions[kind]:
            if position in extension_owners:
                continue
            note = note_list[position]
            if note not in unassigned_notes:
                unassigned_notes.append(note)
            issue_list.append(CoreNoteIssue(
                note_type=_note_type_label(note),
                note_name=note['n_name'],
                note_offset=note['n_offset'],
                reason='ambiguous_thread_note',
                detail=f'{_EXTENSION_TYPE_LABELS[kind]} has no confirmed owner',
            ))

    assigned_primary: dict[int, Container] = {
        position: note for position, note in enumerate(note_list)
        if _is_prstatus(note)
    }
    assigned_extensions: dict[int, dict[str, list[int]]] = {
        owner: {kind: [] for kind in _EXTENSION_KINDS}
        for owner in range(len(primary_t))
    }
    for position, owner in extension_owners.items():
        kind = extension_kind_by_position[position]
        assigned_extensions[owner][kind].append(position)

    threads: list[CoreThread] = []
    present_extension_kinds = {
        kind for kind, positions in extension_positions.items() if positions
    }

    for owner, position in enumerate(primary_t):
        prstatus = assigned_primary[position]
        thread_id, general_registers, malformed = _decode_prstatus(
            prstatus, elffile)
        thread_issues: list[CoreNoteIssue] = []

        if thread_id is None:
            thread_issues.append(CoreNoteIssue(
                note_type=_note_type_label(prstatus),
                note_name=prstatus['n_name'],
                note_offset=prstatus['n_offset'],
                reason='malformed_thread_record',
                detail='cannot read pr_pid',
            ))
        if malformed and thread_id is not None:
            thread_issues.append(CoreNoteIssue(
                note_type=_note_type_label(prstatus),
                note_name=prstatus['n_name'],
                note_offset=prstatus['n_offset'],
                reason='malformed_thread_record',
                thread_id=thread_id,
                detail='truncated general-purpose register set',
            ))

        assigned_note_positions = [position]
        fpregset: Container | None = None
        xstate: Container | None = None
        fp_registers: dict[str, int | None] = {
            name: None for name in _X86_FP_NAMES
        }
        xstate_registers: dict[str, int | None] = {
            name: None for name in _X86_FP_NAMES + _X86_YMM_NAMES
        }

        fp_positions = assigned_extensions[owner]['fpregset']
        if fp_positions:
            fp_position = fp_positions[0]
            fpregset = note_list[fp_position]
            fp_registers, fp_malformed = _decode_fpregset(fpregset, elffile)
            assigned_note_positions.append(fp_position)
            if fp_malformed:
                thread_issues.append(CoreNoteIssue(
                    note_type=_note_type_label(fpregset),
                    note_name=fpregset['n_name'],
                    note_offset=fpregset['n_offset'],
                    reason='malformed_register_record',
                    thread_id=thread_id,
                    detail='truncated floating-point register set',
                ))
        elif 'fpregset' in present_extension_kinds:
            thread_issues.append(CoreNoteIssue(
                note_type=_EXTENSION_TYPE_LABELS['fpregset'],
                note_name='CORE',
                note_offset=None,
                reason='missing_extension_record',
                thread_id=thread_id,
            ))

        xstate_positions = assigned_extensions[owner]['xstate']
        if xstate_positions:
            xstate_position = xstate_positions[0]
            xstate = note_list[xstate_position]
            xstate_registers, xstate_malformed = _decode_xstate(xstate, elffile)
            assigned_note_positions.append(xstate_position)
            if xstate_malformed:
                thread_issues.append(CoreNoteIssue(
                    note_type=_note_type_label(xstate),
                    note_name=xstate['n_name'],
                    note_offset=xstate['n_offset'],
                    reason='malformed_register_record',
                    thread_id=thread_id,
                    detail='truncated extended register state',
                ))
        elif 'xstate' in present_extension_kinds:
            thread_issues.append(CoreNoteIssue(
                note_type=_EXTENSION_TYPE_LABELS['xstate'],
                note_name='LINUX',
                note_offset=None,
                reason='missing_extension_record',
                thread_id=thread_id,
            ))

        # Preserve every captured value. Zero is a valid sample and must not
        # be represented as missing.
        extended_registers = dict(fp_registers)
        if xstate is not None:
            for name, value in xstate_registers.items():
                if name.startswith('ymm') or extended_registers.get(name) is None:
                    extended_registers[name] = value
        elif xstate is None:
            for name in _X86_YMM_NAMES:
                extended_registers.setdefault(name, None)

        assigned_note_positions.sort()
        thread_notes = tuple(note_list[p] for p in assigned_note_positions)
        raw_note_data = tuple(
            bytes(note['n_descdata']) for note in thread_notes)

        threads.append(CoreThread(
            thread_id=thread_id,
            prstatus=prstatus,
            fpregset=fpregset,
            xstate=xstate,
            notes=thread_notes,
            general_registers=general_registers,
            extended_registers=extended_registers,
            raw_note_data=raw_note_data,
            issues=tuple(thread_issues),
        ))
        issue_list.extend(thread_issues)

    return CoreThreadCollection(
        threads=tuple(threads),
        notes=note_list,
        process_notes=tuple(process_notes),
        unassigned_notes=tuple(unassigned_notes),
        issues=tuple(issue_list),
    )


def collect_core_threads(
    elffile: ELFFile,
    offset: int | None = None,
    size: int | None = None,
) -> CoreThreadCollection:
    """Read thread-scoped register evidence from an ELF core file.

    When ``offset`` and ``size`` are supplied, only notes in that section or
    segment range are considered. Otherwise every ``PT_NOTE`` record in the
    file is read.
    """
    if offset is not None and size is not None:
        from .notes import iter_notes

        return core_threads_from_notes(
            elffile, iter_notes(elffile, offset, size))
    return core_threads_from_notes(elffile, _load_core_notes(elffile))


def iter_core_threads(
    elffile: ELFFile,
    offset: int | None = None,
    size: int | None = None,
) -> Iterator[CoreThread]:
    """Yield one :class:`CoreThread` per ``NT_PRSTATUS`` note."""
    return iter(collect_core_threads(elffile, offset, size).threads)


def get_core_thread(
    elffile: ELFFile,
    thread_id: int,
) -> CoreThread | None:
    """Return the thread with ``thread_id`` or ``None`` if it is absent."""
    return collect_core_threads(elffile).get(thread_id)


iter_thread_registers = iter_core_threads
get_thread_registers = get_core_thread
