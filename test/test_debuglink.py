#-------------------------------------------------------------------------------
# elftools tests
#
# Gabriele Digregorio - Io_no
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import binascii
import io
import os
import struct
import tempfile
import unittest
from typing import IO

from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile

try:
    from typeguard import suppress_type_checks
except ImportError:
    def suppress_type_checks(f):  # type: ignore[no-redef]
        return f


FIXTURE_DIR = 'test/testfiles_for_unittests'
MAIN_PATH = os.path.join(FIXTURE_DIR, 'debuglink')
DEBUG_PATH = os.path.join(FIXTURE_DIR, 'debuglink.debug')
EXPECTED_SUBPROGRAMS = {b'main': (0x1161, 0x52), b'addNumbers': (0x1149, 0x18)}
MAIN_LINK_CHECKSUM = 0x29b7c5f1

with open(MAIN_PATH, 'rb') as _f:
    MAIN_BYTES = _f.read()
with open(DEBUG_PATH, 'rb') as _f:
    DEBUG_BYTES = _f.read()


class RecordingLoader:
    """ A stream_loader stand-in that replays the lookup of linked files
        from a fixed filename -> bytes mapping, without touching any host
        debug paths. Records every request and every stream it hands out.
    """
    def __init__(self, label: str, files: dict[str, bytes]) -> None:
        self.label = label
        self.files = files
        self.requests: list[str] = []
        self.streams: list[IO[bytes]] = []

    def __call__(self, filename: str) -> IO[bytes]:
        self.requests.append(filename)
        if filename not in self.files:
            raise FileNotFoundError(f'{self.label}: no such file: {filename}')
        stream = io.BytesIO(self.files[filename])
        self.streams.append(stream)
        return stream


class TestDebuglink(unittest.TestCase):
    """ This test verifies that the .gnu_debuglink section is followed and parsed correctly.
        The test file contains a .gnu_debuglink section that points to a debug file
        containing DWARF info.
        We verify that the subprograms are correctly retrieved from the debug file.
    """

    def stream_loader(self, external_filename: str) -> IO[bytes]:
        """
        This function takes an external filename to load a supplementary object file,
        and returns a stream suitable for creating a new ELFFile.
        Args:
            external_filename (str): The relative file path to load.

        Returns:
            stream (IO[bytes]): A stream suitable for creating a new ELFFile.
        """
        self.assertEqual(external_filename, 'debuglink.debug')
        # The caller owns the returned stream.
        stream = open(  # noqa: SIM115
            'test/testfiles_for_unittests/' + external_filename, 'rb'
        )
        return stream

    def subprograms_from_debuglink(self, elf: ELFFile) -> dict[str, tuple[int, int]]:
        """Returns a dictionary containing the subprograms of the specified ELF file from the linked
        debug file.
        Args:
            elf (ELFFile): The ELF file.

        Returns:
            dict: A dictionary containing the subprograms of the specified ELF file.
        """
        subprograms = {}

        # Retrieve the subprograms from the DWARF info
        dwarf_info = elf.get_dwarf_info(follow_links=True, relocate_dwarf_sections=True)

        if dwarf_info:
            for CU in dwarf_info.iter_CUs():
                for DIE in CU.iter_DIEs():
                    if DIE.tag == 'DW_TAG_subprogram':
                        attributes = DIE.attributes
                        lowpc_attr = attributes.get('DW_AT_low_pc')
                        highpc_attr = attributes.get('DW_AT_high_pc')
                        name_attr = attributes.get('DW_AT_name')
                        if not lowpc_attr or not highpc_attr or not name_attr:
                            continue
                        lowpc = lowpc_attr.value
                        if highpc_attr.form == 'DW_FORM_addr':
                            # highpc is an absolute address
                            size = highpc_attr.value - lowpc
                        elif highpc_attr.form in {'DW_FORM_data2','DW_FORM_data4',
                                                    'DW_FORM_data8', 'DW_FORM_data1',
                                                    'DW_FORM_udata'}:
                            # highpc is an offset from lowpc
                            size = highpc_attr.value
                        name = name_attr.value
                        subprograms[name] = (lowpc, size)
        return subprograms

    def test_debuglink(self):
        with open('test/testfiles_for_unittests/debuglink', "rb") as elf_file:
            elf = ELFFile(elf_file, stream_loader=self.stream_loader)
            # Contains eh_frame and gnu_debuglink, but no DWARF
            self.assertTrue(elf.has_dwarf_info(False))
            self.assertFalse(elf.has_dwarf_info(True))
            self.assertTrue(elf.has_dwarf_link())

            link = elf.get_dwarf_link()
            self.assertIsNotNone(link)
            self.assertEqual(link.filename, b'debuglink.debug')
            self.assertEqual(link.checksum, 0x29b7c5f1)

            subprograms = self.subprograms_from_debuglink(elf)
            self.assertEqual(subprograms, {b'main': (0x1161, 0x52), b'addNumbers': (0x1149, 0x18)})

        # Test the filesystem aware ELFFile loading
        elf = ELFFile.load_from_path('test/testfiles_for_unittests/debuglink')
        subprograms = self.subprograms_from_debuglink(elf)
        self.assertEqual(subprograms, {b'main': (0x1161, 0x52), b'addNumbers': (0x1149, 0x18)})
        elf.close()

    def test_get_build_id(self):
        with open(MAIN_PATH, 'rb') as elf_file:
            elf = ELFFile(elf_file)
            self.assertEqual(
                elf.get_build_id(),
                'f5d41d8cbc24e069c7e7a9f52cd8ab24a8f19900')

    def test_resolve_debuglink_candidates(self):
        # The same linked filename is offered by several caches: one does
        # not have it, one has a readable ELF from another build round, and
        # one has the object the link actually declares.
        missing = RecordingLoader('cache-missing', {})
        stale = RecordingLoader('cache-stale', {'debuglink.debug': MAIN_BYTES})
        good = RecordingLoader('cache-good', {'debuglink.debug': DEBUG_BYTES})
        with open(MAIN_PATH, 'rb') as main_stream:
            elf = ELFFile(main_stream)
            resolution = elf.resolve_debuglink([missing, stale, good])

            self.assertEqual(
                [attempt.status for attempt in resolution.attempts],
                ['open_failed', 'identity_mismatch', 'selected'])
            self.assertIn('checksum', resolution.attempts[1].detail)
            # The rejected candidate's stream was closed.
            self.assertTrue(stale.streams[0].closed)
            # The last candidate was adopted and yields the DWARF info.
            selected = resolution.selected
            self.assertIsNotNone(selected)
            self.assertFalse(good.streams[0].closed)
            self.assertEqual(
                self.subprograms_from_debuglink(selected), EXPECTED_SUBPROGRAMS)
            explanation = resolution.explain()
            self.assertIn('open_failed', explanation)
            self.assertIn('identity_mismatch', explanation)
            resolution.close()
            self.assertTrue(good.streams[0].closed)

    def test_resolve_debuglink_all_candidates_fail(self):
        missing = RecordingLoader('cache-missing', {})
        stale = RecordingLoader('cache-stale', {'debuglink.debug': MAIN_BYTES})
        with open(MAIN_PATH, 'rb') as main_stream:
            elf = ELFFile(main_stream)
            resolution = elf.resolve_debuglink([missing, stale])

            self.assertIsNone(resolution.selected)
            self.assertEqual(
                [attempt.status for attempt in resolution.attempts],
                ['open_failed', 'identity_mismatch'])
            # Everything that was opened was closed again.
            self.assertTrue(stale.streams[0].closed)
            # The caller's main object is untouched and still readable.
            self.assertTrue(elf.has_dwarf_info(False))
            self.assertEqual(elf.get_dwarf_link().checksum, MAIN_LINK_CHECKSUM)
            self.assertIsNotNone(elf.get_dwarf_info(follow_links=False))
            self.assertIn('left untouched', resolution.explain())

    def test_resolve_debuglink_duplicate_identity(self):
        # The same identity is seen twice in the caches: the first
        # occurrence is adopted, the second loader is never consulted.
        first = RecordingLoader('cache-first', {'debuglink.debug': DEBUG_BYTES})
        second = RecordingLoader('cache-second', {'debuglink.debug': DEBUG_BYTES})
        with open(MAIN_PATH, 'rb') as main_stream:
            elf = ELFFile(main_stream)
            resolution = elf.resolve_debuglink([first, second])

            self.assertEqual(
                [attempt.status for attempt in resolution.attempts],
                ['selected', 'skipped'])
            self.assertEqual(second.requests, [])
            self.assertIn('first candidate', resolution.explain())
            resolution.close()

    def test_resolve_debuglink_recursion_depth_and_context(self):
        # Build a two-level chain main -> inner -> debuglink.debug: 'inner'
        # is the stripped main fixture with its link filename rewritten to
        # 'innerlink.debug', and the main object's declared checksum is
        # rewritten to inner's CRC32 so the link identity corresponds.
        inner_bytes = MAIN_BYTES.replace(b'debuglink.debug', b'innerlink.debug')
        self.assertNotEqual(inner_bytes, MAIN_BYTES)
        inner_crc = binascii.crc32(inner_bytes)
        chained_main_bytes = MAIN_BYTES.replace(
            struct.pack('<I', MAIN_LINK_CHECKSUM), struct.pack('<I', inner_crc))
        self.assertNotEqual(chained_main_bytes, MAIN_BYTES)

        stale = RecordingLoader('cache-stale', {'debuglink.debug': MAIN_BYTES})
        cache = RecordingLoader('cache-good', {
            'debuglink.debug': inner_bytes,
            'innerlink.debug': DEBUG_BYTES,
        })
        elf = ELFFile(io.BytesIO(chained_main_bytes))

        # With the recursion limited to one level, the inner object's
        # own link is not followed.
        resolution = elf.resolve_debuglink([stale, cache], max_depth=1)
        self.assertEqual(len(resolution.chain), 1)
        self.assertEqual(cache.requests, ['debuglink.debug'])
        resolution.close()

        # With two levels, the inner object's link is resolved through
        # the loader it was actually obtained from; the stale cache is
        # not consulted again.
        stale = RecordingLoader('cache-stale', {'debuglink.debug': MAIN_BYTES})
        cache = RecordingLoader('cache-good', {
            'debuglink.debug': inner_bytes,
            'innerlink.debug': DEBUG_BYTES,
        })
        resolution = elf.resolve_debuglink([stale, cache], max_depth=2)
        self.assertEqual(len(resolution.chain), 2)
        self.assertEqual(stale.requests, ['debuglink.debug'])
        self.assertEqual(cache.requests, ['debuglink.debug', 'innerlink.debug'])
        self.assertEqual(
            [attempt.status for attempt in resolution.attempts],
            ['identity_mismatch', 'selected', 'selected'])
        self.assertEqual(
            self.subprograms_from_debuglink(resolution.selected),
            EXPECTED_SUBPROGRAMS)
        resolution.close()

    def test_resolve_debuglink_build_id_mismatch(self):
        # A candidate whose checksum the main object will declare, but
        # whose build ID belongs to a different build.
        build_id = bytes.fromhex(ELFFile(io.BytesIO(MAIN_BYTES)).get_build_id())
        foreign_debug = DEBUG_BYTES.replace(build_id, bytes(len(build_id)))
        self.assertNotEqual(foreign_debug, DEBUG_BYTES)
        foreign_crc = binascii.crc32(foreign_debug)
        chained_main_bytes = MAIN_BYTES.replace(
            struct.pack('<I', MAIN_LINK_CHECKSUM), struct.pack('<I', foreign_crc))

        cache = RecordingLoader('cache-foreign', {'debuglink.debug': foreign_debug})
        elf = ELFFile(io.BytesIO(chained_main_bytes))
        resolution = elf.resolve_debuglink([cache])

        self.assertIsNone(resolution.selected)
        self.assertEqual(
            [attempt.status for attempt in resolution.attempts],
            ['identity_mismatch'])
        self.assertIn('build ID', resolution.attempts[0].detail)
        self.assertTrue(cache.streams[0].closed)

    def test_relative_loader_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base_path = os.path.join(tmpdir, 'bin', 'sample.elf')
            os.makedirs(os.path.dirname(base_path))
            loader = ELFFile.make_relative_loader(base_path)

            with self.assertRaisesRegex(ELFError, 'escapes the ELF file directory'):
                loader('../outside.debug')

    def test_relative_loader_rejects_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base_path = os.path.join(tmpdir, 'bin', 'sample.elf')
            os.makedirs(os.path.dirname(base_path))
            loader = ELFFile.make_relative_loader(base_path)

            with self.assertRaisesRegex(ELFError, 'must be relative'):
                loader(os.path.abspath(os.path.join(tmpdir, 'outside.debug')))

    @suppress_type_checks
    def test_relative_loader_rejects_bytes_paths(self):
        with self.assertRaisesRegex(TypeError, 'base_path must be str'):
            ELFFile.make_relative_loader(b'sample.elf')

        with tempfile.TemporaryDirectory() as tmpdir:
            base_path = os.path.join(tmpdir, 'bin', 'sample.elf')
            os.makedirs(os.path.dirname(base_path))
            loader = ELFFile.make_relative_loader(base_path)

            with self.assertRaisesRegex(TypeError, 'rel_path must be str'):
                loader(b'outside.debug')

if __name__ == '__main__':
    unittest.main()
