#------------------------------------------------------------------------------
# elftools tests
#
# Yann Rouillard (yann@pleiades.fr.eu.org)
# This code is in the public domain
#------------------------------------------------------------------------------
import os
import struct
import unittest
from io import BytesIO
from typing import ClassVar

from elftools.elf.constants import VER_FLAGS
from elftools.elf.elffile import ELFFile
from elftools.elf.gnuversions import (
    GNUVerDefSection,
    GNUVerNeedSection,
    GNUVerSymSection,
)
from elftools.elf.versiondiff import compare_versions


class TestSymbolVersioning(unittest.TestCase):

    versym_reference_data: ClassVar = [
        {'name': '', 'ndx': 'VER_NDX_LOCAL'},
        {'name': '', 'ndx': 'VER_NDX_LOCAL'},
        {'name': '_ITM_deregisterTMCloneTable', 'ndx': 'VER_NDX_LOCAL'},
        {'name': 'puts', 'ndx': 5},
        {'name': 'strlcat', 'ndx': 'VER_NDX_LOCAL'},
        {'name': '__stack_chk_fail', 'ndx': 6},
        {'name': '__gmon_start__', 'ndx': 'VER_NDX_LOCAL'},
        {'name': 'gzoffset', 'ndx': 7},
        {'name': '_Jv_RegisterClasses', 'ndx': 'VER_NDX_LOCAL'},
        {'name': '_ITM_registerTMCloneTable', 'ndx': 'VER_NDX_LOCAL'},
        {'name': '__cxa_finalize', 'ndx': 5},
        {'name': '_edata', 'ndx': 'VER_NDX_GLOBAL'},
        {'name': 'VER_1.0', 'ndx': 2},
        {'name': 'function1_ver1_1', 'ndx': 'VER_NDX_GLOBAL'},
        {'name': '_end', 'ndx': 'VER_NDX_GLOBAL'},
        {'name': 'function1', 'ndx': 4 | 0x8000},
        {'name': '__bss_start', 'ndx': 'VER_NDX_GLOBAL'},
        {'name': 'function1', 'ndx': 2},
        {'name': 'VER_1.1', 'ndx': 3},
        {'name': '_init', 'ndx': 'VER_NDX_GLOBAL'},
        {'name': 'function1_ver1_0', 'ndx': 'VER_NDX_GLOBAL'},
        {'name': '_fini', 'ndx': 'VER_NDX_GLOBAL'},
        {'name': 'VER_1.2', 'ndx': 4},
        {'name': 'function2', 'ndx': 3},
    ]

    def test_versym_section(self):

        reference_data = TestSymbolVersioning.versym_reference_data

        with open(os.path.join('test', 'testfiles_for_unittests',
                               'lib_versioned64.so.elf'), 'rb') as f:
            elf = ELFFile(f)
            versym_section = None
            for section in elf.iter_sections():
                if isinstance(section, GNUVerSymSection):
                    versym_section = section
                    break

            self.assertIsNotNone(versym_section)

            for versym, ref_versym in zip(section.iter_symbols(),
                                                   reference_data):
                self.assertEqual(versym.name, ref_versym['name'])
                self.assertEqual(versym['ndx'], ref_versym['ndx'])

    def test_symbol_versions(self):
        with open(os.path.join('test', 'testfiles_for_unittests',
                               'lib_versioned64.so.elf'), 'rb') as f:
            elf = ELFFile(f)
            versym = elf.get_section_by_name('.gnu.version')
            self.assertTrue(versym.is_gnu)
            for n, index, name, filename, hidden in (
                    (0, 'VER_NDX_LOCAL', None, None, False),
                    (11, 'VER_NDX_GLOBAL', None, None, False),
                    (3, 5, 'GLIBC_2.2.5', 'libc.so.6', False),
                    (5, 6, 'GLIBC_2.4', 'libc.so.6', False),
                    (7, 7, 'ZLIB_1.2.3.5', 'libz.so.1', False),
                    (15, 4, 'VER_1.2', None, True),
                    (17, 2, 'VER_1.0', None, False),
                    (23, 3, 'VER_1.1', None, False)):
                with self.subTest(symbol=n):
                    self.assertEqual(versym.get_symbol_version(n), {
                        'index': index, 'name': name,
                        'filename': filename, 'hidden': hidden})
            self.assertIsNone(versym.get_symbol_version(-1))
            self.assertIsNone(versym.get_symbol_version(versym.num_symbols()))

    def test_sparse_version_indices(self):
        with open(os.path.join('test', 'testfiles_for_unittests',
                               'lib_versioned64.so.elf'), 'rb') as f:
            stream = BytesIO(f.read())
        elf = ELFFile(stream)
        verdef = elf.get_section_by_name('.gnu.version_d')
        versym = elf.get_section_by_name('.gnu.version')

        # Move definition 4 to index 42 without increasing the definition count.
        offset = verdef['sh_offset']
        for version, _ in verdef.iter_versions():
            if version['vd_ndx'] == 4:
                stream.seek(offset + 4)  # Elf_Verdef.vd_ndx
                stream.write(struct.pack('<H', 42))
                break
            offset += version['vd_next']
        stream.seek(versym['sh_offset'] + 15 * versym['sh_entsize'])
        stream.write(struct.pack('<H', 42 | 0x8000))

        self.assertEqual(versym.get_symbol_version(15), {
            'index': 42, 'name': 'VER_1.2', 'filename': None, 'hidden': True})

    def test_solaris_symbol_versions(self):
        with open(os.path.join('test', 'testfiles_for_unittests',
                               'exe_solaris32_cc.elf'), 'rb') as f:
            elf = ELFFile(f)
            versym = elf.get_section_by_name('.SUNW_versym')
            self.assertFalse(versym.is_gnu)
            self.assertEqual(versym.get_symbol_version(1), {
                'index': 'VER_NDX_GLOBAL', 'name': None,
                'filename': None, 'hidden': False})
            self.assertEqual(versym.get_symbol_version(15), {
                'index': 2, 'name': 'SYSVABI_1.3',
                'filename': 'libc.so.1', 'hidden': False})

    verneed_reference_data: ClassVar = [
        {'name': 'libz.so.1', 'vn_version': 1, 'vn_cnt': 1,
         'vernaux': [
            {'name': 'ZLIB_1.2.3.5', 'vna_flags': 0, 'vna_other': 7}]},
        {'name': 'libc.so.6', 'vn_version': 1, 'vn_cnt': 2,
         'vernaux': [
            {'name': 'GLIBC_2.4', 'vna_flags': 0, 'vna_other': 6},
            {'name': 'GLIBC_2.2.5', 'vna_flags': 0, 'vna_other': 5}]},
        ]

    def test_verneed_section(self):

        reference_data = TestSymbolVersioning.verneed_reference_data

        with open(os.path.join('test', 'testfiles_for_unittests',
                               'lib_versioned64.so.elf'), 'rb') as f:
            elf = ELFFile(f)
            verneed_section = None
            for section in elf.iter_sections():
                if isinstance(section, GNUVerNeedSection):
                    verneed_section = section
                    break

            self.assertIsNotNone(verneed_section)

            for (verneed, vernaux_iter), ref_verneed in zip(
                    section.iter_versions(), reference_data):

                self.assertEqual(verneed.name, ref_verneed['name'])
                self.assertEqual(verneed['vn_cnt'], ref_verneed['vn_cnt'])
                self.assertEqual(verneed['vn_version'],
                                 ref_verneed['vn_version'])

                for vernaux, ref_vernaux in zip(
                        vernaux_iter, ref_verneed['vernaux']):

                    self.assertEqual(vernaux.name, ref_vernaux['name'])
                    self.assertEqual(vernaux['vna_flags'],
                                     ref_vernaux['vna_flags'])
                    self.assertEqual(vernaux['vna_other'],
                                     ref_vernaux['vna_other'])

    verdef_reference_data: ClassVar = [
        {'vd_ndx': 1, 'vd_version': 1, 'vd_flags': VER_FLAGS.VER_FLG_BASE,
         'vd_cnt': 1,
         'verdaux': [
            {'name': 'lib_versioned.so.1'}]},
        {'vd_ndx': 2, 'vd_version': 1, 'vd_flags': 0, 'vd_cnt': 1,
         'verdaux': [
            {'name': 'VER_1.0'}]},
        {'vd_ndx': 3, 'vd_version': 1, 'vd_flags': 0, 'vd_cnt': 2,
         'verdaux': [
            {'name': 'VER_1.1'},
            {'name': 'VER_1.0'}]},
        {'vd_ndx': 4, 'vd_version': 1, 'vd_flags': 0, 'vd_cnt': 2,
         'verdaux': [
            {'name': 'VER_1.2'},
            {'name': 'VER_1.1'}]},
        ]

    def test_verdef_section(self):

        reference_data = TestSymbolVersioning.verdef_reference_data

        with open(os.path.join('test', 'testfiles_for_unittests',
                               'lib_versioned64.so.elf'), 'rb') as f:
            elf = ELFFile(f)
            for section in elf.iter_sections():
                if isinstance(section, GNUVerDefSection):
                    verdef_section = section
                    break

            self.assertIsNotNone(verdef_section)

            for (verdef, verdaux_iter), ref_verdef in zip(
                    section.iter_versions(), reference_data):

                self.assertEqual(verdef['vd_ndx'], ref_verdef['vd_ndx'])
                self.assertEqual(verdef['vd_version'],
                                 ref_verdef['vd_version'])
                self.assertEqual(verdef['vd_flags'], ref_verdef['vd_flags'])
                self.assertEqual(verdef['vd_cnt'], ref_verdef['vd_cnt'])

                for verdaux, ref_verdaux in zip(
                        verdaux_iter, ref_verdef['verdaux']):
                    self.assertEqual(verdaux.name, ref_verdaux['name'])


class TestVersionDiff(unittest.TestCase):

    @staticmethod
    def _versioned_stream():
        """ An in-memory, writable copy of the versioned test library;
            it is only parsed, never loaded or executed. """
        with open(os.path.join('test', 'testfiles_for_unittests',
                               'lib_versioned64.so.elf'), 'rb') as f:
            return BytesIO(f.read())

    @staticmethod
    def _renumber_version(stream, old_index, new_index):
        """ Move a version definition to a new local index, keeping the
            hidden bit of every versym entry that references it. """
        elf = ELFFile(stream)
        verdef = elf.get_section_by_name('.gnu.version_d')
        versym = elf.get_section_by_name('.gnu.version')
        offset = verdef['sh_offset']
        for version, _ in verdef.iter_versions():
            if version['vd_ndx'] == old_index:
                stream.seek(offset + 4)  # Elf_Verdef.vd_ndx
                stream.write(struct.pack('<H', new_index))
                break
            offset += version['vd_next']
        for n in range(versym.num_symbols()):
            pos = versym['sh_offset'] + n * versym['sh_entsize']
            stream.seek(pos)
            raw = struct.unpack('<H', stream.read(2))[0]
            if (raw & 0x7fff) == old_index:
                stream.seek(pos)
                stream.write(struct.pack('<H', new_index | (raw & 0x8000)))

    @staticmethod
    def _set_hidden(stream, symbol_index, hidden):
        elf = ELFFile(stream)
        versym = elf.get_section_by_name('.gnu.version')
        pos = versym['sh_offset'] + symbol_index * versym['sh_entsize']
        stream.seek(pos)
        raw = struct.unpack('<H', stream.read(2))[0]
        stream.seek(pos)
        stream.write(
            struct.pack('<H', (raw & 0x7fff) | (0x8000 if hidden else 0)))

    @staticmethod
    def _replace_dynstr(stream, old, new):
        """ Replace a NUL-terminated dynstr string in place, padding with
            NULs; new must not be longer than old. """
        elf = ELFFile(stream)
        dynstr = elf.get_section_by_name('.dynstr')
        pos = dynstr.data().find(old + b'\x00')
        assert pos >= 0
        stream.seek(dynstr['sh_offset'] + pos)
        stream.write(new + b'\x00' * (len(old) + 1 - len(new)))

    def test_renumbering_is_not_a_semantic_change(self):
        old_stream = self._versioned_stream()
        new_stream = self._versioned_stream()
        # The hidden function1@VER_1.2 only moves from local index 4 to 42.
        self._renumber_version(new_stream, 4, 42)

        diff = compare_versions(ELFFile(old_stream), ELFFile(new_stream))

        self.assertFalse(diff.has_semantic_changes)
        self.assertEqual(diff.added, [])
        self.assertEqual(diff.removed, [])
        self.assertEqual(diff.default_changes, [])
        self.assertEqual(diff.provider_changes, [])
        self.assertIn({
            'symbol': 'function1', 'name': 'VER_1.2', 'filename': None,
            'old_index': 4, 'new_index': 42}, diff.renumbered)
        self.assertIn({
            'symbol': 'VER_1.2', 'name': 'VER_1.2', 'filename': None,
            'old_index': 4, 'new_index': 42}, diff.renumbered)

        # Each file's versym table still reports its own local numbering.
        old_versym = ELFFile(old_stream).get_section_by_name('.gnu.version')
        new_versym = ELFFile(new_stream).get_section_by_name('.gnu.version')
        self.assertEqual(old_versym.get_symbol_version(15)['index'], 4)
        self.assertEqual(new_versym.get_symbol_version(15)['index'], 42)

    def test_default_version_change(self):
        old_stream = self._versioned_stream()
        new_stream = self._versioned_stream()
        self._renumber_version(new_stream, 4, 42)
        # function1@VER_1.2 becomes the default visible version while
        # function1@VER_1.0 turns hidden.
        self._set_hidden(new_stream, 15, False)
        self._set_hidden(new_stream, 17, True)

        diff = compare_versions(ELFFile(old_stream), ELFFile(new_stream))

        self.assertTrue(diff.has_semantic_changes)
        self.assertEqual(diff.default_changes, [{
            'symbol': 'function1',
            'old_name': 'VER_1.0', 'new_name': 'VER_1.2',
            'old_index': 2, 'new_index': 42,
            'old_symbol_index': 17, 'new_symbol_index': 15}])
        self.assertIn({
            'symbol': 'function1', 'name': 'VER_1.2', 'filename': None,
            'old_index': 4, 'new_index': 42}, diff.renumbered)

    def test_provider_change(self):
        old_stream = self._versioned_stream()
        new_stream = self._versioned_stream()
        # ZLIB_1.2.3.5 is now required from libc.so.6 instead of libz.so.1.
        self._replace_dynstr(new_stream, b'libz.so.1', b'libc.so.6')

        diff = compare_versions(ELFFile(old_stream), ELFFile(new_stream))

        self.assertTrue(diff.has_semantic_changes)
        self.assertEqual(diff.provider_changes, [{
            'name': 'ZLIB_1.2.3.5',
            'old_filename': 'libz.so.1', 'new_filename': 'libc.so.6',
            'old_index': 7, 'new_index': 7}])
        self.assertIn(('gzoffset', 'ZLIB_1.2.3.5', 'libc.so.6'),
                      [(s.symbol, s.name, s.filename) for s in diff.added])
        self.assertIn(('gzoffset', 'ZLIB_1.2.3.5', 'libz.so.1'),
                      [(s.symbol, s.name, s.filename) for s in diff.removed])

    def test_same_version_name_from_another_library(self):
        old_stream = self._versioned_stream()
        new_stream = self._versioned_stream()
        # libz.so.1 now declares a GLIBC_2.4 requirement too; pairing must
        # key on (provider, name), not on the first matching string.
        self._replace_dynstr(new_stream, b'ZLIB_1.2.3.5', b'GLIBC_2.4')

        diff = compare_versions(ELFFile(old_stream), ELFFile(new_stream))

        self.assertEqual(diff.provider_changes, [])
        self.assertIn(('gzoffset', 'GLIBC_2.4', 'libz.so.1'),
                      [(s.symbol, s.name, s.filename) for s in diff.added])
        self.assertIn(('gzoffset', 'ZLIB_1.2.3.5', 'libz.so.1'),
                      [(s.symbol, s.name, s.filename) for s in diff.removed])


if __name__ == '__main__':
    unittest.main()
