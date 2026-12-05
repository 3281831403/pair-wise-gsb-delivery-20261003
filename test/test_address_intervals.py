#-------------------------------------------------------------------------------
# elftools tests: address-ordered PT_LOAD interval views
#
# This code is in the public domain
#-------------------------------------------------------------------------------
import io
import os
import unittest

from elftools.elf.addressmap import AddressIntervalView
from elftools.elf.elffile import ELFFile


class CountingBytesIO(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.read_count = 0
        self.seek_count = 0

    def read(self, size=-1):
        self.read_count += 1
        return super().read(size)

    def seek(self, offset, whence=io.SEEK_SET):
        self.seek_count += 1
        return super().seek(offset, whence)


class SyntheticLoadELF(ELFFile):
    def __init__(self, segments, stream):
        self._segments = segments
        self.stream = stream
        self.stream_len = len(stream.getvalue())

    def iter_segments(self, type=None):
        if type == 'PT_LOAD':
            return iter(self._segments)
        return iter(())


class CountingSegmentsELF(SyntheticLoadELF):
    def __init__(self, segments, stream):
        super().__init__(segments, stream)
        self.segment_iteration_count = 0

    def iter_segments(self, type=None):
        self.segment_iteration_count += 1
        return super().iter_segments(type)


class TestAddressIntervals(unittest.TestCase):
    def test_cross_segment_interval_view(self):
        segments = [
            {'p_type': 'PT_LOAD', 'p_vaddr': 100, 'p_filesz': 4,
             'p_memsz': 6, 'p_offset': 10},
            {'p_type': 'PT_LOAD', 'p_vaddr': 106, 'p_filesz': 4,
             'p_memsz': 4, 'p_offset': 40},
        ]
        elf = SyntheticLoadELF(segments, io.BytesIO(b'\0' * 100))

        view = elf.address_intervals(103, 5)
        self.assertIsInstance(view, AddressIntervalView)
        self.assertEqual(
            [(item.start, item.end, item.file_offset, item.kind)
             for item in view],
            [(103, 104, 13, 'file'),
             (104, 106, None, 'zero'),
             (106, 108, 40, 'file')])
        self.assertEqual(
            [(item.start, item.end, item.file_offset, item.kind)
             for item in elf.address_interval_range(103, 108)],
            [(103, 104, 13, 'file'),
             (104, 106, None, 'zero'),
             (106, 108, 40, 'file')])

        # The old entry still answers only requests wholly covered by one
        # segment. The full [103, 108) range crosses three source states.
        self.assertEqual(tuple(elf.address_offsets(103, 5)), ())
        self.assertEqual(tuple(elf.address_offsets(103, 1)), (13,))
        self.assertEqual(tuple(elf.address_offsets(101, 2)), (11,))

    def test_overlapping_candidates_and_truncated_source(self):
        payload = bytearray(83)
        payload[10:14] = b'FILE'
        payload[40:44] = b'LOAD'
        payload[80:83] = b'CUT'
        stream = CountingBytesIO(bytes(payload))
        segments = [
            {'p_type': 'PT_LOAD', 'p_vaddr': 100, 'p_filesz': 4,
             'p_memsz': 6, 'p_offset': 10},
            {'p_type': 'PT_LOAD', 'p_vaddr': 106, 'p_filesz': 4,
             'p_memsz': 4, 'p_offset': 40},
            # Declared [104, 108); its four declared file bytes would end
            # at file offset 84, but the synthetic source is only 83 bytes.
            {'p_type': 'PT_LOAD', 'p_vaddr': 104, 'p_filesz': 4,
             'p_memsz': 4, 'p_offset': 80},
        ]
        elf = SyntheticLoadELF(segments, stream)

        view = elf.address_interval_range(103, 108)

        def signature(interval):
            return (
                interval.start,
                interval.end,
                interval.kind,
                interval.file_offset,
                tuple(
                    (candidate.segment_index, candidate.kind,
                     candidate.file_offset,
                     candidate.declared_file_offset)
                    for candidate in interval.candidates),
            )

        self.assertEqual(
            [signature(interval) for interval in view],
            [
                (103, 104, 'file', 13,
                 ((0, 'file', 13, 13),)),
                (104, 106, 'overlap', None,
                 ((0, 'zero', None, None),
                  (2, 'file', 80, 80))),
                (106, 107, 'overlap', None,
                 ((1, 'file', 40, 40),
                  (2, 'file', 82, 82))),
                (107, 108, 'overlap', None,
                 ((1, 'file', 41, 41),
                  (2, 'truncated', None, 83))),
            ])
        self.assertEqual(
            [tuple(candidate.segment_index for candidate in interval.candidates)
             for interval in view],
            [(0,), (0, 2), (1, 2), (1, 2)])
        self.assertEqual([interval.start for interval in view],
                         [103, 104, 106, 107])
        self.assertEqual([interval.end for interval in view],
                         [104, 106, 107, 108])
        self.assertEqual(sum(interval.length for interval in view), 5)

        # Valid positions can be checked against the synthetic source bytes.
        self.assertEqual(payload[13], ord('E'))
        self.assertEqual(bytes(payload[40:42]), b'LO')
        self.assertEqual(payload[view[2].candidates[1].file_offset],
                         ord('T'))
        self.assertEqual(payload[view[3].candidates[0].file_offset],
                         ord('O'))
        truncated = view[3].candidates[1]
        self.assertIsNone(truncated.file_offset)
        self.assertEqual(truncated.declared_file_offset, len(payload))
        self.assertEqual(bytes(payload[truncated.declared_file_offset:]),
                         b'')

        # Every candidate can be recomputed from its segment declaration.
        for interval in view:
            for candidate in interval.candidates:
                segment = candidate.segment
                relative_address = candidate.start - segment['p_vaddr']
                declared_offset = segment['p_offset'] + relative_address
                if candidate.kind == 'file':
                    self.assertEqual(candidate.file_offset,
                                     declared_offset)
                    self.assertLessEqual(
                        candidate.file_offset + interval.length,
                        elf.stream_len)
                elif candidate.kind == 'truncated':
                    self.assertEqual(candidate.declared_file_offset,
                                     declared_offset)
                    self.assertGreaterEqual(
                        candidate.declared_file_offset, elf.stream_len)

        # The metadata query must not read or seek through the source stream.
        self.assertEqual(stream.read_count, 0)
        self.assertEqual(stream.seek_count, 0)

        # The old entry cannot locate the complete expanded range in one
        # continuous segment, while a wholly contained query still works.
        self.assertEqual(tuple(elf.address_offsets(103, 5)), ())
        self.assertEqual(tuple(elf.address_offsets(104, 4)), (80,))

    def test_large_hole_and_empty_range_have_boundary_cost(self):
        segments = [
            {'p_type': 'PT_LOAD', 'p_vaddr': 100, 'p_filesz': 2,
             'p_memsz': 2, 'p_offset': 10},
        ]
        stream = CountingBytesIO(b'\0' * 20)
        elf = CountingSegmentsELF(segments, stream)

        self.assertEqual(elf.address_intervals(103, 0), [])
        self.assertEqual(
            elf.address_interval_range(103, 103).candidates, ())
        self.assertEqual(elf.segment_iteration_count, 0)

        for end in (10 ** 6, 10 ** 18):
            view = elf.address_interval_range(0, end)
            self.assertEqual(
                [(item.start, item.end, item.kind) for item in view],
                [(0, 100, 'unmapped'),
                 (100, 102, 'file'),
                 (102, end, 'unmapped')])
            self.assertEqual(sum(item.length for item in view), end)
            self.assertEqual(len(view), 3)

        self.assertEqual(elf.segment_iteration_count, 2)
        self.assertEqual(stream.read_count, 0)
        self.assertEqual(stream.seek_count, 0)

    def test_real_elf_interval_boundaries(self):
        path = os.path.join(
            os.path.dirname(__file__), 'testfiles_for_unittests',
            'sample_exe64.elf')
        with open(path, 'rb') as stream:
            elf = ELFFile(stream)
            view = elf.address_interval_range(6295578, 6295602)
            self.assertEqual(
                [(item.start, item.end, item.file_offset, item.kind)
                 for item in view],
                [(6295578, 6295580, 4122, 'file'),
                 (6295580, 6295600, None, 'zero'),
                 (6295600, 6295602, None, 'unmapped')])

            load = list(elf.iter_segments(type='PT_LOAD'))[1]
            stream.seek(4122)
            self.assertEqual(stream.read(2), load.data()[514:516])


if __name__ == '__main__':
    unittest.main()
