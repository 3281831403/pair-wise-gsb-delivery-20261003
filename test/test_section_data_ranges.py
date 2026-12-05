#-------------------------------------------------------------------------------
# Tests for logical range reads and independent SectionDataReader cursors.
#
# This code is in the public domain
#-------------------------------------------------------------------------------

from __future__ import annotations

import unittest
import zlib
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from elftools.common.exceptions import ELFCompressionError, ELFParseError
from elftools.construct import Container
from elftools.elf.constants import SH_FLAGS
from elftools.elf.elffile import ELFFile
from elftools.elf.sections import Section, SectionDataReader
from elftools.elf.structs import ELFStructs

FIXTURE_DIR = Path(__file__).resolve().parent / 'testfiles_for_unittests'
COMPRESSED_64 = FIXTURE_DIR / 'compressed_64.o'
COMPRESSED_BAD_SIZE = FIXTURE_DIR / 'compressed_bad_size.o'
COMPRESSED_UNKNOWN_TYPE = FIXTURE_DIR / 'compressed_unknown_type.o'
UNCOMPRESSED_TEXT = FIXTURE_DIR / 'arm_reloc_unrelocated.o'


class CountingStream(BytesIO):
    """BytesIO that records every read's absolute start and returned length."""

    def __init__(self, payload: bytes) -> None:
        super().__init__(payload)
        self.read_ranges: list[tuple[int, int]] = []

    def read(self, size: int = -1) -> bytes:  # type: ignore[override]
        begin = self.tell()
        data = super().read(size)
        self.read_ranges.append((begin, len(data)))
        return data


def make_synthetic_compressed_section(
    logical: bytes,
    *,
    declared_size: int | None = None,
    section_offset: int = 40,
) -> tuple[Section, CountingStream, bytes, int]:
    structs = ELFStructs(elfclass=64, little_endian=True)
    structs.create_basic_structs()
    structs.create_advanced_structs()

    chdr = structs.Elf_Chdr.build(Container(
        ch_type='ELFCOMPRESS_ZLIB',
        ch_reserved=0,
        ch_size=len(logical) if declared_size is None else declared_size,
        ch_addralign=1,
    ))
    stored = chdr + zlib.compress(logical)
    payload = b'G' * section_offset + stored
    stream = CountingStream(payload)
    elffile = SimpleNamespace(
        stream=stream,
        stream_len=len(payload),
        structs=structs,
    )
    header = Container(
        sh_type='SHT_PROGBITS',
        sh_offset=section_offset,
        sh_size=len(stored),
        sh_addralign=1,
        sh_flags=SH_FLAGS.SHF_COMPRESSED,
    )
    section = Section(header, '.debug_test', elffile)
    return section, stream, stored, structs.Elf_Chdr.sizeof()


class TestSectionDataRanges(unittest.TestCase):
    def test_real_compressed_narrative_independent_readers_and_lifetime(self):
        stream = CountingStream(COMPRESSED_64.read_bytes())
        elf = ELFFile(stream)
        section = next(
            section for section in elf.iter_sections() if section.compressed)
        full = section.data()

        header_size = section.structs.Elf_Chdr.sizeof()
        payload_start = section['sh_offset'] + header_size
        payload_end = section['sh_offset'] + section['sh_size']
        payload_size = payload_end - payload_start
        stream.read_ranges.clear()

        first_reader = section.data_reader(decode_chunk_size=16)
        self.assertIsInstance(first_reader, SectionDataReader)
        first_bytes = first_reader.read(4)

        self.assertEqual(first_bytes, full[:4])
        self.assertEqual(first_reader.tell(), 4)
        self.assertFalse(first_reader.complete)
        self.assertIsNone(first_reader.length_matches)

        first_source_bytes = sum(length for _, length in stream.read_ranges)
        self.assertGreater(len(stream.read_ranges), 1)
        self.assertLess(first_source_bytes, payload_size)
        for begin, length in stream.read_ranges:
            self.assertGreaterEqual(begin, payload_start)
            self.assertLessEqual(begin + length, payload_end)

        middle = len(full) // 2
        second_reader = section.data_reader(middle, decode_chunk_size=16)
        middle_bytes = second_reader.read(32)

        self.assertEqual(middle_bytes, full[middle:middle + 32])
        self.assertEqual(second_reader.tell(), middle + 32)
        self.assertEqual(first_reader.tell(), 4)
        self.assertNotEqual(first_reader.tell(), second_reader.tell())
        self.assertFalse(second_reader.complete)

        self.assertEqual(first_reader.seek(0), 0)
        self.assertEqual(first_reader.read(4), full[:4])
        self.assertEqual(first_reader.tell(), 4)

        first_reader.close()
        second_reader.close()
        self.assertTrue(first_reader.closed)
        self.assertTrue(second_reader.closed)
        self.assertFalse(stream.closed)
        self.assertFalse(elf.stream.closed)

        # Closing a borrowed reader must not invalidate the caller's ELF.
        self.assertEqual(section.data_range(12, 8), full[12:20])
        elf.close()
        self.assertTrue(stream.closed)

    def test_continuous_walk_to_real_end_is_observable(self):
        stream = CountingStream(COMPRESSED_64.read_bytes())
        elf = ELFFile(stream)
        section = next(
            section for section in elf.iter_sections() if section.compressed)
        full = section.data()

        reader = section.data_reader(decode_chunk_size=16)
        pieces: list[bytes] = []
        states: list[tuple[int, int, bool, bool | None]] = []

        while True:
            chunk = reader.read(37)
            if not chunk:
                break
            pieces.append(chunk)
            states.append((
                len(chunk),
                reader.tell(),
                reader.complete,
                reader.length_matches,
            ))

        self.assertEqual(b''.join(pieces), full)
        self.assertEqual(reader.tell(), len(full))
        self.assertTrue(reader.complete)
        self.assertTrue(reader.verify_completion())
        self.assertIs(reader.length_matches, True)
        self.assertEqual(states[-1][0], len(full) % 37)
        self.assertTrue(states[-1][2])
        self.assertFalse(any(state[2] for state in states[:-1]))

        report = reader.completion_report()
        self.assertEqual(report['expected_size'], len(full))
        self.assertEqual(report['produced_size'], len(full))
        self.assertTrue(report['endpoint_confirmed'])
        self.assertTrue(report['length_matches'])

        reader.close()
        self.assertFalse(stream.closed)
        elf.close()

    def test_range_aliases_iteration_and_bounds(self):
        stream = CountingStream(COMPRESSED_64.read_bytes())
        elf = ELFFile(stream)
        section = next(
            section for section in elf.iter_sections() if section.compressed)
        full = section.data()

        self.assertEqual(section.data_range(10, 8), full[10:18])
        self.assertEqual(section.read_data(10, 8), full[10:18])
        self.assertEqual(section.read_range(10, 8), full[10:18])
        self.assertEqual(section.data_slice(10, 18), full[10:18])
        self.assertEqual(section.data_range(0), full)
        self.assertEqual(
            b''.join(section.iter_data(0, 64, decode_chunk_size=16)),
            full,
        )

        with section.data_reader(8) as reader:
            self.assertEqual(reader.read(4), full[8:12])
            self.assertEqual(reader.tell(), 12)
        self.assertFalse(stream.closed)

        invalid_ranges = (
            (-1, 4),
            (len(full) + 1, 1),
            (len(full) - 10, 11),
            (0, -1),
        )
        for offset, size in invalid_ranges:
            with self.subTest(offset=offset, size=size):
                with self.assertRaises(ELFParseError):
                    section.data_range(offset, size)

        with self.assertRaises(ELFParseError):
            section.data_slice(-1, 4)
        with self.assertRaises(ELFParseError):
            section.data_slice(10, len(full) + 1)

        elf.close()
        self.assertTrue(stream.closed)

    def test_uncompressed_section_uses_logical_direct_ranges(self):
        stream = CountingStream(UNCOMPRESSED_TEXT.read_bytes())
        elf = ELFFile(stream)
        section = elf.get_section_by_name('.text')
        full = section.data()
        self.assertEqual(len(full), 416)

        stream.read_ranges.clear()
        first_reader = section.data_reader()
        self.assertEqual(first_reader.read(8), full[:8])
        self.assertEqual(first_reader.tell(), 8)
        self.assertFalse(first_reader.complete)
        self.assertEqual(stream.read_ranges, [(section['sh_offset'], 8)])

        second_reader = section.data_reader(100)
        self.assertEqual(second_reader.read(16), full[100:116])
        self.assertEqual(second_reader.tell(), 116)
        self.assertEqual(first_reader.tell(), 8)

        first_reader.close()
        second_reader.close()
        self.assertFalse(stream.closed)
        self.assertEqual(section.data_range(20, 4), full[20:24])

        walk = b''.join(section.iter_data(chunk_size=64))
        self.assertEqual(walk, full)
        elf.close()
        self.assertTrue(stream.closed)

    def test_synthetic_small_fixture_records_bounded_read_ranges(self):
        logical = bytes((index * 13 + 7) & 0xFF for index in range(256))
        section, stream, stored, header_size = make_synthetic_compressed_section(
            logical)
        stream.read_ranges.clear()

        reader = section.data_reader(decode_chunk_size=4)
        self.assertEqual(reader.read(4), logical[:4])
        self.assertEqual(reader.tell(), 4)
        self.assertFalse(reader.complete)

        payload_size = len(stored) - header_size
        recorded_bytes = sum(length for _, length in stream.read_ranges)
        self.assertGreater(len(stream.read_ranges), 1)
        self.assertLess(recorded_bytes, payload_size)
        for begin, length in stream.read_ranges:
            self.assertGreaterEqual(begin, section['sh_offset'] + header_size)
            self.assertLessEqual(
                begin + length, section['sh_offset'] + section['sh_size'])

        middle = 128
        middle_reader = section.data_reader(middle, decode_chunk_size=4)
        self.assertEqual(middle_reader.read(16), logical[middle:middle + 16])
        self.assertEqual(middle_reader.tell(), middle + 16)
        self.assertEqual(reader.tell(), 4)

        reader.seek(0)
        self.assertEqual(reader.read(4), logical[:4])
        reader.close()
        middle_reader.close()
        self.assertFalse(stream.closed)

        walker = section.data_reader(decode_chunk_size=8)
        result = bytearray()
        while True:
            chunk = walker.read(37)
            if not chunk:
                break
            result.extend(chunk)
        self.assertEqual(bytes(result), logical)
        self.assertTrue(walker.complete)
        walker.close()

        self.assertEqual(section.data(), logical)

    def test_declared_size_mismatch_is_not_reported_complete(self):
        logical = b'corrupt-size-fixture' * 20
        section, stream, _, _ = make_synthetic_compressed_section(
            logical, declared_size=len(logical) + 1)

        with self.assertRaisesRegex(
                ELFCompressionError,
                r'Decompressed data is \d+ bytes long, should be \d+ bytes long'):
            section.data()

        reader = section.data_reader(decode_chunk_size=8)
        with self.assertRaises(ELFCompressionError):
            reader.read()
        self.assertFalse(reader.complete)
        self.assertIs(reader.length_matches, False)
        with self.assertRaises(ELFCompressionError):
            reader.verify_completion()
        reader.close()
        self.assertFalse(stream.closed)

    def test_real_bad_size_fixture_and_unknown_compression(self):
        bad_stream = CountingStream(COMPRESSED_BAD_SIZE.read_bytes())
        with ELFFile(bad_stream) as elf:
            section = next(
                section for section in elf.iter_sections() if section.compressed)
            with self.assertRaisesRegex(
                    ELFCompressionError,
                    r'Decompressed data is 807 bytes long, should be 808 bytes long'):
                section.data()
            reader = section.data_reader(decode_chunk_size=16)
            with self.assertRaises(ELFCompressionError):
                reader.read()
            self.assertFalse(reader.complete)
            reader.close()
        self.assertTrue(bad_stream.closed)

        unknown_stream = CountingStream(COMPRESSED_UNKNOWN_TYPE.read_bytes())
        with ELFFile(unknown_stream) as elf:
            section = next(
                section for section in elf.iter_sections() if section.compressed)
            with self.assertRaisesRegex(ELFCompressionError, 'Unknown compression type'):
                section.data_range(0, 4)
            with section.data_reader() as reader:
                with self.assertRaisesRegex(
                        ELFCompressionError, 'Unknown compression type'):
                    reader.read(4)

    def test_reader_construction_validates_arguments(self):
        logical = b'abcdefgh'
        section, _, _, _ = make_synthetic_compressed_section(logical)
        with self.assertRaises(ELFParseError):
            SectionDataReader(section, -1)
        with self.assertRaises(ELFParseError):
            SectionDataReader(section, len(logical) + 1)
        with self.assertRaises(ValueError):
            SectionDataReader(section, decode_chunk_size=0)


if __name__ == '__main__':
    unittest.main()
