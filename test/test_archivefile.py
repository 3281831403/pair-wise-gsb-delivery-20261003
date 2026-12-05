#-------------------------------------------------------------------------------
# elftools tests
#
# Tests for the read-only ar(5) archive member directory (ArchiveFile).
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
import io
import os
import unittest

from elftools.ar import ARCHIVE_MAGIC, ArchiveFile
from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile


TEST_FILES = os.path.join('test', 'testfiles_for_unittests')
ELF32_PATH = os.path.join(TEST_FILES, 'tls_relocs_i386_gcc.o')
ELF64_PATH = os.path.join(TEST_FILES, 'tls_relocs_x64_gcc.o')

MEMBER_NAME = 'a/very/long/path/to/duplicate_name.o'


def _ar_header(name, size):
    """ Build one 60-byte GNU/SysV ar member header. """
    fields = [
        name.encode('latin-1').ljust(16, b' '),
        b'0'.ljust(12, b' '),   # mtime
        b'0'.ljust(6, b' '),    # uid
        b'0'.ljust(6, b' '),    # gid
        b'100644'.ljust(8, b' '),  # mode
        str(size).encode('ascii').ljust(10, b' '),
        b'`\n',
    ]
    header = b''.join(fields)
    assert len(header) == 60
    return header


def _gnu_symbol_table(entries):
    """ Build the GNU "/" symbol table for the given (offset, name) pairs. """
    body = len(entries).to_bytes(4, 'big')
    for offset, name in entries:
        body += offset.to_bytes(4, 'big')
    for _, name in entries:
        body += name.encode('latin-1') + b'\x00'
    return body


def build_archive(elf32, elf64, thin=False):
    """ Construct, in pure Python, a GNU archive whose two object members
        share one name stored in the GNU long-name table. The first member
        is a 32-bit ELF and the second a 64-bit ELF.
    """
    magic = b'!<thin>\n' if thin else ARCHIVE_MAGIC
    # A single long-name entry is referenced by both object members.
    long_name_table = (MEMBER_NAME + '/\n').encode('latin-1')

    parts = [magic]
    # GNU symbol table first, then the long-name table; both are metadata.
    symbol_body = _gnu_symbol_table([])
    parts.append(_ar_header('/', len(symbol_body)) + symbol_body)
    parts.append(_ar_header('//', len(long_name_table)) + long_name_table)

    # Both members reference the same long-name table entry at offset zero.

    parts.append(_ar_header('/0', len(elf32))
                 + (b'' if thin else elf32)
                 + (b'' if thin else (b'\n' if len(elf32) & 1 else b'')))
    parts.append(_ar_header('/0', len(elf64))
                 + (b'' if thin else elf64)
                 + (b'' if thin else (b'\n' if len(elf64) & 1 else b'')))

    return b''.join(parts)


class TestArchiveDirectory(unittest.TestCase):
    def setUp(self):
        with open(ELF32_PATH, 'rb') as f:
            self.elf32 = f.read()
        with open(ELF64_PATH, 'rb') as f:
            self.elf64 = f.read()
        self.archive_bytes = build_archive(self.elf32, self.elf64)

    def test_lists_two_real_members_with_shared_long_name(self):
        archive = ArchiveFile(io.BytesIO(self.archive_bytes))
        self.assertEqual(archive.num_members(), 2)
        self.assertEqual(len(archive), 2)
        self.assertFalse(archive.is_thin)

        members = list(archive.iter_members())
        self.assertEqual([m.name for m in members], [MEMBER_NAME, MEMBER_NAME])
        # The symbol table and long-name table are not exposed as members.
        self.assertNotIn('/', [m.name for m in members])
        self.assertNotIn('//', [m.name for m in members])

    def test_members_resolve_to_distinct_elf_classes(self):
        archive = ArchiveFile(io.BytesIO(self.archive_bytes))
        members = list(archive.iter_members())

        first = ELFFile(members[0].stream())
        second = ELFFile(members[1].stream())
        self.assertEqual(first.elfclass, 32)
        self.assertEqual(second.elfclass, 64)
        self.assertTrue(first.little_endian)
        self.assertTrue(second.little_endian)

    def test_stable_offsets_identify_same_member_on_reopen(self):
        members = list(ArchiveFile(
            io.BytesIO(self.archive_bytes)).iter_members())
        first_header = members[0].header_offset
        second_data = members[1].data_offset

        # Reopen the same byte image from a fresh stream and locate the
        # members purely by the positions recorded in a report.
        reopened = ArchiveFile(io.BytesIO(self.archive_bytes))
        first = reopened.get_member_by_offset(first_header)
        second = reopened.get_member_by_offset(second_data)
        self.assertEqual(first.header_offset, first_header)
        self.assertEqual(second.data_offset, second_data)
        self.assertEqual(ELFFile(first.stream()).elfclass, 32)
        self.assertEqual(ELFFile(second.stream()).elfclass, 64)

        with self.assertRaises(KeyError):
            reopened.get_member_by_offset(123456789)

    def test_member_streams_match_exact_byte_ranges(self):
        archive = ArchiveFile(io.BytesIO(self.archive_bytes))
        for member, expected in zip(
                archive.iter_members(), (self.elf32, self.elf64)):
            stream = member.stream()
            # Bounded view reports its own size, not the archive size.
            stream.seek(0, io.SEEK_END)
            self.assertEqual(stream.tell(), member.size)
            stream.seek(0)
            self.assertEqual(stream.read(), expected)
            # The bounded stream must not borrow bytes from the next member
            # or any ar padding byte.
            self.assertEqual(stream.read(16), b'')

            raw_range = self.archive_bytes[
                member.data_offset:member.data_offset + member.size]
            self.assertEqual(raw_range, expected)

    def test_reopen_twice_gives_identical_boundaries_and_bytes(self):
        snapshots = []
        for _ in range(2):
            archive = ArchiveFile(io.BytesIO(self.archive_bytes))
            snapshot = []
            for member in archive.iter_members():
                stream = member.stream()
                snapshot.append((
                    member.header_offset,
                    member.data_offset,
                    member.size,
                    stream.read(),
                ))
            snapshots.append(snapshot)
        self.assertEqual(snapshots[0], snapshots[1])


class TestArchivePadding(unittest.TestCase):
    def test_odd_sized_members_keep_padding_out_of_stream(self):
        first_payload = b'odd-length-payload!'       # 19 bytes, odd
        second_payload = b'even-payload'             # 12 bytes, even
        padding = b'\n'

        buffer = bytearray(ARCHIVE_MAGIC)
        first_header_offset = len(buffer)
        buffer += _ar_header('first.o/', len(first_payload))
        first_data_offset = len(buffer)
        buffer += first_payload + padding
        # The single padding byte sits between payload and the next header.
        second_header_offset = len(buffer)
        buffer += _ar_header('second.o/', len(second_payload))
        second_data_offset = len(buffer)
        buffer += second_payload
        archive_bytes = bytes(buffer)

        archive = ArchiveFile(io.BytesIO(archive_bytes))
        members = list(archive.iter_members())
        self.assertEqual(len(members), 2)

        first, second = members
        self.assertEqual(first.header_offset, first_header_offset)
        self.assertEqual(first.data_offset, first_data_offset)
        self.assertEqual(first.size, len(first_payload))
        self.assertEqual(second.header_offset, second_header_offset)
        self.assertEqual(second.data_offset, second_data_offset)

        self.assertEqual(first.stream().read(), first_payload)
        self.assertEqual(second.stream().read(), second_payload)

        # The padding byte physically sits between the two members but is
        # unreachable through either bounded member stream.
        padding_offset = first_data_offset + len(first_payload)
        self.assertEqual(second_header_offset, padding_offset + 1)
        self.assertEqual(
            archive_bytes[padding_offset:padding_offset + 1],
            padding)
        first_stream = first.stream()
        first_stream.seek(len(first_payload) - 1)
        self.assertEqual(first_stream.read(2), first_payload[-1:])


class TestThinArchive(unittest.TestCase):
    def setUp(self):
        with open(ELF32_PATH, 'rb') as f:
            self.elf32 = f.read()
        with open(ELF64_PATH, 'rb') as f:
            self.elf64 = f.read()
        self.archive_bytes = build_archive(
            self.elf32, self.elf64, thin=True)

    def test_thin_members_are_listed_without_reading_externals(self):
        opened = []

        def loader(name):
            opened.append(name)
            if name == MEMBER_NAME:
                # Both members share the name; hand back 32-bit then 64-bit
                # in call order, mirroring two external object files.
                return io.BytesIO(
                    self.elf32 if len(opened) == 1 else self.elf64)
            raise FileNotFoundError(name)

        archive = ArchiveFile(io.BytesIO(self.archive_bytes), loader)
        self.assertTrue(archive.is_thin)
        members = list(archive.iter_members())
        self.assertEqual(len(members), 2)
        self.assertTrue(all(m.is_external for m in members))
        self.assertTrue(all(m.is_available() for m in members))
        # Directory construction must not touch the external object files.
        self.assertEqual(opened, [])

        self.assertEqual(ELFFile(members[0].stream()).elfclass, 32)
        self.assertEqual(ELFFile(members[1].stream()).elfclass, 64)
        self.assertEqual(len(opened), 2)

    def test_thin_member_without_loader_fails_lazily(self):
        archive = ArchiveFile(io.BytesIO(self.archive_bytes))
        members = list(archive.iter_members())
        self.assertTrue(all(not m.is_available() for m in members))
        with self.assertRaises(ELFError):
            members[0].stream()


class TestNameResolution(unittest.TestCase):
    def test_short_names_without_long_name_table(self):
        first = b'abc'                       # odd, exercises padding
        second = b'defg'
        archive_bytes = (
            ARCHIVE_MAGIC
            + _ar_header('a.o/', len(first)) + first + b'\n'
            + _ar_header('b.o/', len(second)) + second)

        archive = ArchiveFile(io.BytesIO(archive_bytes))
        members = list(archive.iter_members())
        self.assertEqual([m.name for m in members], ['a.o', 'b.o'])
        self.assertEqual(members[0].stream().read(), first)
        self.assertEqual(members[1].stream().read(), second)

    def test_distinct_long_names_resolve_by_table_offset(self):
        table = b'first_long_name.o/\nsecond_long_name.o/\n'
        first = b'AAAA'
        second = b'BBBB'
        archive_bytes = bytearray(ARCHIVE_MAGIC)
        archive_bytes += _ar_header('//', len(table)) + table
        archive_bytes += b'\n'  # padding for the odd-sized name table
        archive_bytes += _ar_header('/0', len(first)) + first
        archive_bytes += _ar_header('/19', len(second)) + second

        archive = ArchiveFile(io.BytesIO(bytes(archive_bytes)))
        members = list(archive.iter_members())
        self.assertEqual(
            [m.name for m in members],
            ['first_long_name.o', 'second_long_name.o'])
        self.assertEqual(members[0].stream().read(), first)
        self.assertEqual(members[1].stream().read(), second)

    def test_long_name_reference_outside_table_rejected(self):
        table = b'single_name.o/\n'
        payload = b'AA'
        archive_bytes = (
            ARCHIVE_MAGIC
            + _ar_header('//', len(table)) + table
            + _ar_header('/99', len(payload)) + payload)
        with self.assertRaises(ELFError):
            ArchiveFile(io.BytesIO(archive_bytes))

    def test_zero_sized_member_does_not_stall_directory(self):
        payload = b'abc'
        archive_bytes = (
            ARCHIVE_MAGIC
            + _ar_header('empty.o/', 0)
            + _ar_header('full.o/', len(payload)) + payload)
        archive = ArchiveFile(io.BytesIO(archive_bytes))
        members = list(archive.iter_members())
        self.assertEqual([m.name for m in members], ['empty.o', 'full.o'])
        self.assertEqual(members[0].size, 0)
        self.assertEqual(members[0].stream().read(), b'')
        self.assertEqual(members[1].stream().read(), payload)


class TestArchiveErrors(unittest.TestCase):
    def test_bad_magic_rejected(self):
        with self.assertRaises(ELFError):
            ArchiveFile(io.BytesIO(b'not an archive at all'))

    def test_truncated_header_rejected(self):
        data = ARCHIVE_MAGIC + _ar_header('x.o/', 10)[:40]
        with self.assertRaises(ELFError):
            ArchiveFile(io.BytesIO(data))

    def test_payload_exceeding_archive_rejected(self):
        data = ARCHIVE_MAGIC + _ar_header('x.o/', 99) + b'short'
        with self.assertRaises(ELFError):
            ArchiveFile(io.BytesIO(data))

    def test_bsd_long_names_rejected(self):
        data = ARCHIVE_MAGIC + _ar_header('#1/20', 5) + b'x' * 5
        with self.assertRaises(ELFError):
            ArchiveFile(io.BytesIO(data))


class TestArchiveFromPath(unittest.TestCase):
    def test_load_from_path_roundtrip(self):
        with open(ELF32_PATH, 'rb') as f:
            elf32 = f.read()
        with open(ELF64_PATH, 'rb') as f:
            elf64 = f.read()
        archive_bytes = build_archive(elf32, elf64)

        directory = os.path.join(
            os.getcwd(), '_archivefile_test_tmp_%d' % os.getpid())
        os.mkdir(directory)
        try:
            archive_path = os.path.join(directory, 'libsample.a')
            with open(archive_path, 'wb') as f:
                f.write(archive_bytes)

            with ArchiveFile.load_from_path(archive_path) as archive:
                members = list(archive.iter_members())
                self.assertEqual(len(members), 2)
                self.assertEqual(
                    ELFFile(members[0].stream()).elfclass, 32)
                self.assertEqual(
                    ELFFile(members[1].stream()).elfclass, 64)
        finally:
            for entry in os.listdir(directory):
                os.remove(os.path.join(directory, entry))
            os.rmdir(directory)


if __name__ == '__main__':
    unittest.main()
