import os
import unittest
from io import BytesIO

from elftools.dwarf.aranges import ARanges
from elftools.dwarf.structs import DWARFStructs
from elftools.elf.elffile import ELFFile

address_a = 0x112f
address_b = 0x1154


class TestEmptyARanges(unittest.TestCase):
    def _null_only_section(self):
        # A valid .debug_aranges section whose only set contains nothing but
        # the terminating null entry: 12-byte header, padding to the 8-byte
        # tuple boundary, then the (0, 0) terminator.
        blob = (
            b'\x14\x00\x00\x00'      # unit_length = 20
            b'\x02\x00'              # version
            b'\x00\x00\x00\x00'      # debug_info_offset
            b'\x04'                  # address_size
            b'\x00'                  # segment_size
            + b'\x00' * 4            # padding to tuple boundary
            + b'\x00' * 8            # terminating null entry
        )
        structs = DWARFStructs(little_endian=True, dwarf_format=32,
                               address_size=4)
        return ARanges(BytesIO(blob), len(blob), structs)

    def test_null_only_section_has_no_entries(self):
        aranges = self._null_only_section()
        self.assertEqual(aranges.entries, [])
        # Any address lookup is an explicit "unknown", not a crash.
        self.assertIsNone(aranges.cu_offset_at_addr(0))
        self.assertIsNone(aranges.cu_offset_at_addr(address_a))
        self.assertIsNone(aranges.cu_offset_at_addr(0xffffffff))

    def test_addr_below_all_ranges(self):
        with open(os.path.join('test', 'testfiles_for_unittests', 'aranges_complete.so.elf'), 'rb') as f:
            elffile = ELFFile(f)
            aranges = elffile.get_dwarf_info().get_aranges()
            self.assertIsNotNone(aranges)
            first = min(entry.begin_addr for entry in aranges.entries)
            self.assertIsNone(aranges.cu_offset_at_addr(first - 1))


class TestRangeLists(unittest.TestCase):
    def test_arange_absent(self):
        with open(os.path.join('test', 'testfiles_for_unittests', 'aranges_absent.so.elf'), 'rb') as f:
            elffile = ELFFile(f)
            self.assertTrue(elffile.has_dwarf_info())
            aranges = elffile.get_dwarf_info().get_aranges()
            self.assertIsNone(aranges)

    def test_arange_partial(self):
        with open(os.path.join('test', 'testfiles_for_unittests', 'aranges_partial.so.elf'), 'rb') as f:
            elffile = ELFFile(f)
            self.assertTrue(elffile.has_dwarf_info())
            aranges = elffile.get_dwarf_info().get_aranges()
            self.assertIsNotNone(aranges)
            self.assertIsNone(aranges.cu_offset_at_addr(address_a))
            self.assertIsNotNone(aranges.cu_offset_at_addr(address_b))

    def test_arange_complete(self):
        with open(os.path.join('test', 'testfiles_for_unittests', 'aranges_complete.so.elf'), 'rb') as f:
            elffile = ELFFile(f)
            self.assertTrue(elffile.has_dwarf_info())
            aranges = elffile.get_dwarf_info().get_aranges()
            self.assertIsNotNone(aranges)
            self.assertIsNotNone(aranges.cu_offset_at_addr(address_a))
            self.assertIsNotNone(aranges.cu_offset_at_addr(address_b))

if __name__ == '__main__':
    unittest.main()
