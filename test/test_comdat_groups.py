#-------------------------------------------------------------------------------
# Tests for COMDAT group aware section selection: duplicate section names,
# group signatures resolved via the linked symbol table, and invalid group
# declarations.
#
# This code is in the public domain
#-------------------------------------------------------------------------------
import io
import struct
import unittest

from elftools.common.exceptions import ELFGroupError
from elftools.elf.elffile import ELFFile, GroupMembership


# File layout of the synthetic object built by _build_elf(). Two sections
# named '.part' live at indices 2 and 6; two SHT_GROUP sections named
# '.group' live at indices 1 and 3, each pointing (via sh_link) at its own
# SHT_SYMTAB section (indices 7 and 9), both carrying a signature symbol
# named 'sig'. String tables are followed by 64 bytes of slack because
# parse_cstring_from_stream reads in 64-byte chunks.
GROUP_A_DATA = 0x40
PART_ONE_BODY = 0x48
GROUP_B_DATA = 0x50
TEXT_BODY = 0x58
DATA_BODY = 0x5c
PART_TWO_BODY = 0x60
SYMTAB_A = 0x68
STRTAB_A = 0x98
SYMTAB_B = 0xe0
STRTAB_B = 0x110
SHSTRTAB = 0x180
SHOFF = 0x200
NUM_SECTIONS = 12
FILE_SIZE = SHOFF + NUM_SECTIONS * 64

PART_BODIES = ((PART_ONE_BODY, PART_ONE_BODY + 8),
               (PART_TWO_BODY, PART_TWO_BODY + 8))


def _build_elf(group_b_members=(6,)):
    names = (b'\x00.group\x00.part\x00.text\x00.data\x00.symtab\x00.strtab\x00'
             b'.symtab.b\x00.strtab.b\x00.shstrtab\x00')
    name_offsets = {}
    cursor = 0
    for raw in names.split(b'\x00')[:-1]:
        name_offsets[raw.decode()] = cursor
        cursor += len(raw) + 1

    def sym(st_name, st_shndx):
        return struct.pack('<IBBHQQ', st_name, 0x10, 0, st_shndx, 0, 0)

    blob = bytearray(FILE_SIZE)
    blob[GROUP_A_DATA:GROUP_A_DATA + 8] = struct.pack('<II', 1, 2)
    blob[PART_ONE_BODY:PART_ONE_BODY + 8] = b'PARTONE!'
    blob[GROUP_B_DATA:GROUP_B_DATA + 8] = struct.pack('<II', 1, *group_b_members)
    blob[TEXT_BODY:TEXT_BODY + 4] = b'TEXT'
    blob[DATA_BODY:DATA_BODY + 4] = b'DATA'
    blob[PART_TWO_BODY:PART_TWO_BODY + 8] = b'PARTTWO!'
    blob[SYMTAB_A:SYMTAB_A + 48] = bytes(24) + sym(1, 1)
    blob[STRTAB_A:STRTAB_A + 5] = b'\x00sig\x00'
    blob[SYMTAB_B:SYMTAB_B + 48] = bytes(24) + sym(1, 3)
    blob[STRTAB_B:STRTAB_B + 5] = b'\x00sig\x00'
    blob[SHSTRTAB:SHSTRTAB + len(names)] = names

    # sh_name, sh_type, sh_flags, sh_offset, sh_size, sh_link, sh_info,
    # sh_addralign, sh_entsize
    sections = [
        (0, 0, 0, 0, 0, 0, 0, 0, 0),                                        # 0 NULL
        ('.group', 17, 0, GROUP_A_DATA, 8, 7, 1, 4, 0),                     # 1
        ('.part', 1, 0x202, PART_ONE_BODY, 8, 0, 0, 8, 0),                  # 2
        ('.group', 17, 0, GROUP_B_DATA, 8, 9, 1, 4, 0),                     # 3
        ('.text', 1, 0x6, TEXT_BODY, 4, 0, 0, 4, 0),                        # 4
        ('.data', 1, 0x3, DATA_BODY, 4, 0, 0, 4, 0),                        # 5
        ('.part', 1, 0x202, PART_TWO_BODY, 8, 0, 0, 8, 0),                  # 6
        ('.symtab', 2, 0, SYMTAB_A, 48, 8, 1, 8, 24),                       # 7
        ('.strtab', 3, 0, STRTAB_A, 5, 0, 0, 1, 0),                         # 8
        ('.symtab.b', 2, 0, SYMTAB_B, 48, 10, 1, 8, 24),                    # 9
        ('.strtab.b', 3, 0, STRTAB_B, 5, 0, 0, 1, 0),                       # 10
        ('.shstrtab', 3, 0, SHSTRTAB, len(names), 0, 0, 1, 0),              # 11
    ]
    for i, (name, shtype, flags, offset, size, link, info, align, entsize) in \
            enumerate(sections):
        sh_name = name_offsets[name] if name else 0
        blob[SHOFF + i * 64:SHOFF + (i + 1) * 64] = struct.pack(
            '<IIQQQQIIQQ', sh_name, shtype, flags, 0, offset, size,
            link, info, align, entsize)

    ident = b'\x7fELF\x02\x01\x01\x00' + bytes(8)
    blob[0:64] = struct.pack(
        '<16sHHIQQQIHHHHHH', ident, 1, 62, 1, 0, 0, SHOFF, 0, 64, 0, 0,
        64, NUM_SECTIONS, 11)
    return bytes(blob)


class RecordingBytesIO(io.BytesIO):
    """ A file stand-in that records the (start, end) of every read.
    """
    def __init__(self, data):
        super().__init__(data)
        self.reads = []

    def read(self, size=-1):
        pos = self.tell()
        data = super().read(size)
        if data:
            self.reads.append((pos, pos + len(data)))
        return data


class TestComdatGroups(unittest.TestCase):
    def assert_no_reads_in(self, stream, ranges):
        for start, end in stream.reads:
            for rstart, rend in ranges:
                self.assertTrue(
                    end <= rstart or start >= rend,
                    f'read [{start:#x}, {end:#x}) overlaps '
                    f'[{rstart:#x}, {rend:#x})')

    def assert_reads_within(self, stream, ranges):
        for rstart, rend in ranges:
            self.assertTrue(
                any(start < rend and end > rstart
                    for start, end in stream.reads),
                f'no read touched [{rstart:#x}, {rend:#x})')

    def test_name_lookup_keeps_existing_behavior(self):
        elf = ELFFile(io.BytesIO(_build_elf()))
        # The legacy name map keeps the last same-named section.
        self.assertEqual(elf.get_section_index('.part'), 6)
        self.assertEqual(
            elf.get_section_by_name('.part')['sh_offset'], PART_TWO_BODY)

    def test_catalog_lists_all_candidates_by_real_index(self):
        elf = ELFFile(io.BytesIO(_build_elf()))
        entries = list(elf.iter_section_catalog('.part'))
        self.assertEqual([e.index for e in entries], [2, 6])
        self.assertEqual(
            [e.offset for e in entries], [PART_ONE_BODY, PART_TWO_BODY])
        self.assertTrue(all(e.type == 'SHT_PROGBITS' for e in entries))
        self.assertTrue(all(e.name == '.part' for e in entries))

    def test_candidates_report_group_sources(self):
        elf = ELFFile(io.BytesIO(_build_elf()))
        candidates = elf.get_section_candidates('.part')
        self.assertEqual([c.index for c in candidates], [2, 6])

        first, second = candidates
        self.assertEqual(
            [(c.group_index, c.symtab_index, c.signature, c.membership)
             for c in first.claims],
            [(1, 7, 'sig', GroupMembership.MEMBER),
             (3, 9, 'sig', GroupMembership.NOT_MEMBER)])
        self.assertEqual(
            [(c.group_index, c.symtab_index, c.signature, c.membership)
             for c in second.claims],
            [(1, 7, 'sig', GroupMembership.NOT_MEMBER),
             (3, 9, 'sig', GroupMembership.MEMBER)])

    def test_select_by_signature_and_symtab(self):
        elf = ELFFile(io.BytesIO(_build_elf()))
        # Without a symbol table, the first matching group wins.
        self.assertEqual(
            elf.get_section_in_group('.part', 'sig')['sh_offset'],
            PART_ONE_BODY)
        # The signature resolved from the first symbol table lands on
        # section #2, even though name lookup alone lands on section #6.
        self.assertEqual(
            elf.get_section_in_group('.part', 'sig', symtab_index=7)['sh_offset'],
            PART_ONE_BODY)
        self.assertEqual(
            elf.get_section_in_group('.part', 'sig', symtab_index=9)['sh_offset'],
            PART_TWO_BODY)
        self.assertEqual(
            elf.get_section_by_name('.part')['sh_offset'], PART_TWO_BODY)

    def test_invalid_group_declaration(self):
        # Group B's member record points at a section that doesn't exist.
        elf = ELFFile(io.BytesIO(_build_elf(group_b_members=(42,))))

        # The unaffected group and its candidate remain selectable.
        self.assertEqual(
            elf.get_section_in_group('.part', 'sig', symtab_index=7)['sh_offset'],
            PART_ONE_BODY)

        # The corrupt group is authoritative for its own symbol table: the
        # query must not defer to the other group's same-named signature.
        with self.assertRaises(ELFGroupError) as ctx:
            elf.get_section_in_group('.part', 'sig', symtab_index=9)
        self.assertEqual(ctx.exception.group_index, 3)
        self.assertEqual(ctx.exception.member_index, 42)

        # The catalog distinguishes definite non-membership from
        # membership that cannot be verified, and keeps the offending
        # record's section index for review.
        candidates = elf.get_section_candidates('.part')
        self.assertEqual([c.index for c in candidates], [2, 6])
        first, second = candidates
        self.assertEqual(first.claims[0].membership, GroupMembership.MEMBER)
        self.assertEqual(first.claims[1].membership, GroupMembership.UNVERIFIED)
        self.assertEqual(first.claims[1].member_index, 42)
        self.assertEqual(second.claims[0].membership, GroupMembership.NOT_MEMBER)
        self.assertEqual(second.claims[1].membership, GroupMembership.UNVERIFIED)
        self.assertEqual(second.claims[1].member_index, 42)

    def test_catalog_reads_only_metadata(self):
        stream = RecordingBytesIO(_build_elf())
        elf = ELFFile(stream)
        stream.reads.clear()

        entries = list(elf.iter_section_catalog('.part'))
        self.assertEqual([e.index for e in entries], [2, 6])
        self.assert_no_reads_in(stream, PART_BODIES)

    def test_single_group_query_reads_only_metadata(self):
        stream = RecordingBytesIO(_build_elf())
        elf = ELFFile(stream)
        stream.reads.clear()

        section = elf.get_section_in_group('.part', 'sig', symtab_index=7)
        self.assertEqual(section['sh_offset'], PART_ONE_BODY)
        # Candidate bodies are not read, and neither is the other group's
        # data or its symbol table.
        self.assert_no_reads_in(stream, PART_BODIES + (
            (GROUP_B_DATA, GROUP_B_DATA + 8),
            (SYMTAB_B, SYMTAB_B + 48)))
        # The needed metadata - the group's own records and its symbol
        # table - is what gets touched.
        self.assert_reads_within(stream, (
            (GROUP_A_DATA, GROUP_A_DATA + 8),
            (SYMTAB_A, SYMTAB_A + 48)))


if __name__ == '__main__':
    unittest.main()
