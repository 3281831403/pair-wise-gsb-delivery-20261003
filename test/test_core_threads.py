import io
import struct
import unittest

from elftools.elf.elffile import ELFFile
from elftools.elf.segments import NoteSegment


_X86_64_GPR_NAMES = (
    'r15', 'r14', 'r13', 'r12', 'rbp', 'rbx', 'r11', 'r10', 'r9', 'r8',
    'rax', 'rcx', 'rdx', 'rsi', 'rdi', 'orig_rax', 'rip', 'cs', 'eflags',
    'rsp', 'ss', 'fs_base', 'gs_base', 'ds', 'es', 'fs', 'gs',
)


def _align(data: bytes) -> bytes:
    return data + b'\0' * ((4 - len(data) % 4) % 4)


def _note(name: str, note_type: int, desc: bytes) -> bytes:
    name_bytes = name.encode('ascii') + b'\0'
    return b''.join((
        struct.pack('<III', len(name_bytes), len(desc), note_type),
        _align(name_bytes),
        _align(desc),
    ))


def _core_file(notes: list[bytes]) -> bytes:
    note_data = b''.join(notes)
    ident = b'\x7fELF' + bytes((2, 1, 1, 0, 0)) + b'\0' * 7
    header = ident + struct.pack(
        '<HHIQQQIHHHHHH',
        4,       # ET_CORE
        0x3e,    # EM_X86_64
        1,
        0,
        64,      # e_phoff
        0,
        0,
        64,      # e_ehsize
        56,      # e_phentsize
        1,       # e_phnum
        64,
        0,
        0,
    )
    note_offset = 64 + 56
    phdr = struct.pack(
        '<IIQQQQQQ',
        4,       # PT_NOTE
        0,
        note_offset,
        0,
        0,
        len(note_data),
        len(note_data),
        4,
    )
    return header + phdr + note_data


def _prstatus(tid: int, rip: int, rsp: int, rax: int) -> bytes:
    desc = bytearray(336)
    struct.pack_into('<i', desc, 32, tid)
    values = {'rip': rip, 'rsp': rsp, 'rax': rax}
    for name, value in values.items():
        index = _X86_64_GPR_NAMES.index(name)
        struct.pack_into('<Q', desc, 112 + index * 8, value)
    struct.pack_into('<i', desc, 328, 1)
    return bytes(desc)


def _fpregset(xmm0: int, xmm1: int) -> bytes:
    desc = bytearray(512)
    desc[160:176] = xmm0.to_bytes(16, 'little')
    desc[176:192] = xmm1.to_bytes(16, 'little')
    return bytes(desc)


def _xstate(xmm0: int, ymm0_high: int) -> bytes:
    desc = bytearray(2696)
    desc[160:176] = xmm0.to_bytes(16, 'little')
    desc[576:592] = ymm0_high.to_bytes(16, 'little')
    struct.pack_into('<Q', desc, 512, 3)
    return bytes(desc)


class TestCoreThreads(unittest.TestCase):
    def _elf(self, notes: list[bytes]) -> ELFFile:
        return ELFFile(io.BytesIO(_core_file(notes)))

    def test_pair_registers_across_process_and_unknown_notes(self):
        auxv = _note('CORE', 6, b'\x01\x02\x03\x04')
        unknown = _note('LINUX', 0x12345678, b'raw-unknown')
        elf = self._elf([
            _note('CORE', 1, _prstatus(101, 0x1100, 0x1200, 0x11)),
            auxv,
            _note('CORE', 1, _prstatus(202, 0x2100, 0x2200, 0x22)),
            _note('CORE', 2, _fpregset(0, 0x1111)),
            unknown,
            _note('CORE', 2, _fpregset(0, 0x2222)),
            _note('LINUX', 0x202, _xstate(0, 0x2222)),
        ])
        collection = elf.get_core_threads()
        self.assertEqual([thread.pid for thread in collection], [101, 202])

        first = collection.get_thread(101)
        second = collection.get_thread(202)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        assert first is not None and second is not None

        self.assertEqual(first.general_registers['rip'], 0x1100)
        self.assertEqual(second.general_registers['rip'], 0x2100)
        self.assertEqual(first.extended_registers['xmm0'], 0)
        self.assertEqual(second.extended_registers['xmm0'], 0)
        self.assertEqual(first.extended_registers['xmm1'], 0x1111)
        self.assertEqual(second.extended_registers['xmm1'], 0x2222)

        self.assertIsNone(first.xstate)
        self.assertIsNotNone(second.xstate)
        self.assertEqual(
            [issue.reason for issue in first.issues],
            ['missing_extension_record'])
        self.assertEqual(
            [issue.thread_id for issue in first.issues], [101])
        self.assertEqual(second.issues, ())

        self.assertEqual(first.raw_size, 336 + 512)
        self.assertEqual(second.raw_size, 336 + 512 + 2696)
        self.assertGreater(first.raw_size, 0)

        self.assertIn(
            0x12345678,
            [note['n_type'] for note in collection.unassigned_notes])
        unknown_issue = next(
            issue for issue in collection.issues
            if issue.note_type == 0x12345678)
        self.assertEqual(unknown_issue.reason, 'unknown_type')

        # The raw low-level note stream is unchanged and still exposes the
        # unknown record verbatim.
        raw_notes = [
            note for segment in elf.iter_segments(type='PT_NOTE')
            if isinstance(segment, NoteSegment)
            for note in segment.iter_notes()
        ]
        raw_unknown = next(
            note for note in raw_notes if note['n_type'] == 0x12345678)
        self.assertEqual(raw_unknown['n_descdata'], b'raw-unknown')

        # Re-reading the same dump must not change pairing or values.
        again = self._elf([
            _note('CORE', 1, _prstatus(101, 0x1100, 0x1200, 0x11)),
            auxv,
            _note('CORE', 1, _prstatus(202, 0x2100, 0x2200, 0x22)),
            _note('CORE', 2, _fpregset(0, 0x1111)),
            unknown,
            _note('CORE', 2, _fpregset(0, 0x2222)),
            _note('LINUX', 0x202, _xstate(0, 0x2222)),
        ]).get_core_threads()
        self.assertEqual(
            [(thread.pid, thread.registers, thread.raw_size)
             for thread in collection],
            [(thread.pid, thread.registers, thread.raw_size)
             for thread in again])

    def test_extension_after_all_primaries_keeps_creation_order(self):
        elf = self._elf([
            _note('CORE', 1, _prstatus(11, 0x1100, 0x1200, 0x11)),
            _note('CORE', 1, _prstatus(22, 0x2100, 0x2200, 0x22)),
            _note('CORE', 6, b'process-note'),
            _note('CORE', 2, _fpregset(0, 0x1111)),
            _note('LINUX', 0x9999, b'unknown'),
            _note('CORE', 2, _fpregset(0, 0x2222)),
        ])
        collection = elf.get_core_threads()
        self.assertEqual(
            [thread.extended_registers['xmm1'] for thread in collection],
            [0x1111, 0x2222])
        self.assertEqual(
            [thread.extended_registers['xmm0'] for thread in collection],
            [0, 0])

    def test_missing_extension_keeps_other_threads_usable(self):
        elf = self._elf([
            _note('CORE', 1, _prstatus(11, 0x1100, 0x1200, 0x11)),
            _note('CORE', 2, _fpregset(0, 0x1111)),
            _note('CORE', 6, b'process-note'),
            _note('CORE', 1, _prstatus(22, 0x2100, 0x2200, 0x22)),
        ])
        collection = elf.get_core_threads()
        first, second = collection.threads
        self.assertEqual(first.extended_registers['xmm1'], 0x1111)
        self.assertEqual(second.general_registers['rip'], 0x2100)
        self.assertIsNone(second.extended_registers['xmm0'])
        self.assertEqual(
            [(issue.note_type, issue.reason, issue.thread_id)
             for issue in second.issues],
            [('NT_FPREGSET', 'missing_extension_record', 22)])

    def test_same_zero_register_is_kept_for_both_threads(self):
        elf = self._elf([
            _note('CORE', 1, _prstatus(11, 0x1100, 0x1200, 0)),
            _note('CORE', 1, _prstatus(22, 0x2100, 0x2200, 0)),
            _note('CORE', 2, _fpregset(0, 0x1111)),
            _note('CORE', 2, _fpregset(0, 0x2222)),
        ])
        collection = elf.get_core_threads()
        self.assertEqual(
            [thread.general_registers['rax'] for thread in collection],
            [0, 0])
        self.assertEqual(
            [thread.extended_registers['xmm0'] for thread in collection],
            [0, 0])
        self.assertEqual(
            [thread.extended_registers['xmm1'] for thread in collection],
            [0x1111, 0x2222])

    def test_real_core_file_exposes_thread_registers(self):
        with ELFFile.load_from_path('test/testfiles_for_unittests/core_linux64.elf') as elf:
            thread = elf.get_core_thread(23395)
            self.assertIsNotNone(thread)
            assert thread is not None
            self.assertIsNotNone(thread.general_registers['rip'])
            self.assertEqual(thread.raw_size, 336 + 512 + 832)
            self.assertIn('xmm0', thread.extended_registers)
            segment = next(elf.iter_segments(type='PT_NOTE'))
            self.assertIsInstance(segment, NoteSegment)
            segment_threads = list(segment.iter_core_threads())
            self.assertEqual([item.pid for item in segment_threads], [23395])


if __name__ == '__main__':
    unittest.main()
