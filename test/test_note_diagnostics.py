import json
import os
import struct
import unittest
from io import BytesIO

from elftools.elf.elffile import ELFFile
from elftools.elf.notes import diagnose_notes as diagnose_notes_from_notes
from elftools.elf.note_diagnostics import diagnose_notes, report_to_json


def elf_header(phnum: int, shnum: int, shoff: int) -> bytes:
    ident = b'\x7fELF\x02\x01\x01' + b'\0' * 9
    return ident + struct.pack(
        '<HHIQQQIHHHHHH',
        1, 62, 1, 0, 64, shoff, 0,
        64, 56, phnum, 64, shnum, 1,
    )


def program_header(offset: int, filesz: int, note_type: int = 4) -> bytes:
    return struct.pack(
        '<IIQQQQQQ',
        note_type, 0, offset, 0, 0, filesz, filesz, 4,
    )


def section_header(
    name: int,
    kind: int,
    offset: int = 0,
    size: int = 0,
    alignment: int = 1,
) -> bytes:
    return struct.pack(
        '<IIQQQQIIQQ',
        name, kind, 0, 0, offset, size, 0, 0, alignment, 0,
    )


def build_fixture(
    second_build_id: bytes = b'abcd',
    corruption: str = 'owner',
) -> tuple[bytes, dict[str, int]]:
    phnum = 4
    shnum = 3
    shoff = 64 + phnum * 56
    shstrtab_offset = shoff + shnum * 64
    section_names = b'\0.shstrtab\0.note.build\0'
    first_offset = (shstrtab_offset + len(section_names) + 3) // 4 * 4

    first_record = struct.pack('<III', 4, 4, 3) + b'GNU\0' + b'abcd'
    second_offset = first_offset + len(first_record)
    second_record = (
        struct.pack('<III', 4, len(second_build_id), 3)
        + b'GNU\0'
        + second_build_id
    )

    other_offset = second_offset + len(second_record)
    # n_namesz=6 requires two padding bytes to reach the 4-byte name alignment.
    other_record = (
        struct.pack('<III', 6, 4, 3)
        + b'OTHER\0'
        + b'\0\0'
        + b'\x12\x34\x56\x78'
    )

    bad_offset = other_offset + len(other_record)
    if corruption == 'owner':
        bad_tail = struct.pack('<III', 16, 4, 123) + b'BAD'
        bad_segment_size = 32
    elif corruption == 'header':
        bad_tail = struct.pack('<III', 16, 4, 123)[:5]
        bad_segment_size = 32
    elif corruption == 'descriptor':
        bad_tail = (
            struct.pack('<III', 4, 16, 123)
            + b'BAD\0'
            + b'abcde'
        )
        bad_segment_size = 32
    else:
        raise ValueError(f'Unknown corruption kind: {corruption!r}')

    program_headers = b''.join([
        program_header(first_offset, 16),
        program_header(second_offset, len(second_record)),
        program_header(other_offset, len(other_record)),
        program_header(bad_offset, bad_segment_size),
    ])
    section_headers = b''.join([
        section_header(0, 0),
        section_header(1, 3, shstrtab_offset, len(section_names)),
        section_header(11, 7, first_offset, len(first_record), alignment=4),
    ])

    image = b''.join([
        elf_header(phnum, shnum, shoff),
        program_headers,
        section_headers,
        section_names,
        b'\0' * (first_offset - (shstrtab_offset + len(section_names))),
        first_record,
        second_record,
        other_record,
        bad_tail,
    ])

    layout = {
        'file_size': len(image),
        'first_offset': first_offset,
        'first_end': first_offset + len(first_record),
        'short_segment_end': first_offset + 16,
        'second_offset': second_offset,
        'second_end': second_offset + len(second_record),
        'other_offset': other_offset,
        'other_end': other_offset + len(other_record),
        'bad_offset': bad_offset,
        'bad_end': bad_offset + bad_segment_size,
        'bad_available_end': bad_offset + len(bad_tail),
    }
    return image, layout


class NoteDiagnosticsTest(unittest.TestCase):
    def assertReportShape(self, report: dict) -> None:
        json.loads(report_to_json(report))
        self.assertTrue(report['read_only'])
        self.assertEqual(report['schema_version'], 1)

    def test_original_iteration_interfaces_remain_available(self) -> None:
        image, layout = build_fixture()
        elf = ELFFile(BytesIO(image))

        section_notes = list(elf.get_section(2).iter_notes())
        segment_notes = [
            list(segment.iter_notes())
            for segment in elf.iter_segments()
        ]

        self.assertEqual(
            [note['n_offset'] for note in section_notes],
            [layout['first_offset']],
        )
        self.assertEqual(section_notes[0]['n_desc'], '61626364')
        self.assertEqual(
            [len(notes) for notes in segment_notes],
            [0, 1, 1, 0],
        )
        self.assertEqual(
            segment_notes[1][0]['n_offset'],
            layout['second_offset'],
        )
        self.assertEqual(segment_notes[2][0]['n_name'], 'OTHER')
        self.assertEqual(segment_notes[2][0]['n_type'], 3)

    def test_joint_report_keeps_physical_records_and_prefix_view(self) -> None:
        image, layout = build_fixture(b'abcd')
        stream = BytesIO(image)
        elf = ELFFile(stream)
        stream.seek(0)
        report = diagnose_notes(elf)
        self.assertIs(diagnose_notes_from_notes, diagnose_notes)
        self.assertEqual(elf.diagnose_notes()['summary'], report['summary'])
        self.assertReportShape(report)
        self.assertEqual(stream.tell(), 0)

        sources = {source['id']: source for source in report['sources']}
        self.assertEqual(
            sorted(sources),
            ['section:2', 'segment:0', 'segment:1', 'segment:2', 'segment:3'],
        )
        self.assertEqual(report['summary']['source_count'], 5)
        self.assertEqual(report['summary']['physical_record_count'], 4)
        self.assertEqual(report['summary']['verified_record_count'], 3)
        self.assertEqual(report['summary']['gnu_build_id_count'], 2)
        self.assertEqual(report['summary']['distinct_build_id_count'], 1)
        self.assertEqual(report['summary']['duplicate_build_id_groups'], 1)
        self.assertFalse(report['summary']['conflicting_build_ids'])

        records = {
            tuple(record['range']): record
            for record in report['records']
        }
        first = records[(layout['first_offset'], layout['first_end'])]
        second = records[(layout['second_offset'], layout['second_end'])]
        other = records[(layout['other_offset'], layout['other_end'])]
        bad = records[(layout['bad_offset'], layout['bad_end'])]

        self.assertEqual(first['status'], 'verified')
        self.assertEqual(first['owner'], 'GNU')
        self.assertEqual(first['type_number'], 3)
        self.assertEqual(first['build_id'], '61626364')
        self.assertEqual([source['id'] for source in first['read_by']], ['section:2'])
        prefix_observation = next(
            observation
            for observation in first['observations']
            if observation['source_id'] == 'segment:0'
        )
        self.assertEqual(prefix_observation['status'], 'partial_source_range')
        self.assertEqual(
            prefix_observation['missing_source_range'],
            [layout['short_segment_end'], layout['first_end']],
        )

        self.assertEqual(second['status'], 'verified')
        self.assertEqual(second['build_id'], '61626364')
        self.assertEqual([source['id'] for source in second['read_by']], ['segment:1'])

        self.assertEqual(other['owner'], 'OTHER')
        self.assertEqual(other['type_number'], 3)
        self.assertFalse(other['is_gnu_build_id'])
        self.assertIsNone(other['build_id'])
        self.assertEqual([source['id'] for source in other['read_by']], ['segment:2'])

        self.assertEqual(bad['status'], 'unverified')
        self.assertEqual(bad['type_number'], 123)
        self.assertIsNone(bad['owner'])
        self.assertEqual(bad['observations'][0]['owner_prefix'], 'BAD')
        self.assertEqual(bad['read_by'], [])

        self.assertEqual(
            report['build_ids'],
            [
                {
                    'build_id': '61626364',
                    'range': [layout['first_offset'], layout['first_end']],
                    'record_id': first['record_id'],
                    'sources': ['section:2'],
                },
                {
                    'build_id': '61626364',
                    'range': [layout['second_offset'], layout['second_end']],
                    'record_id': second['record_id'],
                    'sources': ['segment:1'],
                },
            ],
        )
        self.assertEqual(len(report['build_id_groups'][0]['records']), 2)

        self.assertEqual(len(report['partial_coverages']), 1)
        coverage = report['partial_coverages'][0]
        self.assertEqual(coverage['relation'], 'prefix')
        self.assertEqual(coverage['source']['id'], 'segment:0')
        self.assertEqual(
            coverage['source_range'],
            [layout['first_offset'], layout['short_segment_end']],
        )
        self.assertEqual(
            coverage['covered_range'],
            [layout['first_offset'], layout['short_segment_end']],
        )
        self.assertEqual(
            coverage['uncovered_ranges'],
            [[layout['short_segment_end'], layout['first_end']]],
        )

        unverified = {
            item['source']['id']: item
            for item in report['unverified_ranges']
        }
        self.assertEqual(
            sorted(unverified),
            ['segment:0', 'segment:3'],
        )
        self.assertEqual(
            unverified['segment:0']['observation_status'],
            'partial_source_range',
        )
        self.assertEqual(
            unverified['segment:3']['observation_status'],
            'truncated_file',
        )
        self.assertEqual(
            unverified['segment:3']['missing_file_range'],
            [layout['file_size'], layout['bad_end']],
        )
        self.assertIn('segment:3', unverified['segment:3']['reason'])

    def test_conflicting_build_ids_use_real_ranges(self) -> None:
        image, layout = build_fixture(b'efgh')
        report = diagnose_notes(ELFFile(BytesIO(image)))

        self.assertTrue(report['summary']['conflicting_build_ids'])
        self.assertEqual(report['summary']['distinct_build_id_count'], 2)
        self.assertEqual(len(report['conflicts']), 1)
        conflict = report['conflicts'][0]
        self.assertEqual(
            conflict['ranges'],
            [
                [[layout['first_offset'], layout['first_end']], '61626364'],
                [[layout['second_offset'], layout['second_end']], '65666768'],
            ],
        )
        self.assertEqual(
            [(claim['range'], claim['build_id']) for claim in report['build_ids']],
            [
                ([layout['first_offset'], layout['first_end']], '61626364'),
                ([layout['second_offset'], layout['second_end']], '65666768'),
            ],
        )
        self.assertEqual(len(report['partial_coverages']), 1)
        self.assertEqual(
            report['unverified_ranges'][-1]['source']['id'],
            'segment:3',
        )

    def test_unreadable_note_header_remains_a_declaration(self) -> None:
        image, layout = build_fixture(corruption='header')
        report = diagnose_notes(ELFFile(BytesIO(image)))

        self.assertEqual(report['summary']['physical_record_count'], 3)
        unverified = [
            item
            for item in report['unverified_ranges']
            if item['source']['id'] == 'segment:3'
        ]
        self.assertEqual(len(unverified), 1)
        item = unverified[0]
        self.assertEqual(item['observation_status'], 'header_unreadable')
        self.assertEqual(
            item['range'],
            [layout['bad_offset'], layout['bad_available_end']],
        )
        self.assertIsNone(item['declared_note_range'])
        self.assertIsNotNone(item['missing_file_range'])
        self.assertEqual(
            report['build_ids'][-1]['range'],
            [layout['second_offset'], layout['second_end']],
        )

    def test_truncated_descriptor_reports_size_and_file_mismatch(self) -> None:
        image, layout = build_fixture(corruption='descriptor')
        report = diagnose_notes(ELFFile(BytesIO(image)))

        item = next(
            item
            for item in report['unverified_ranges']
            if item['source']['id'] == 'segment:3'
        )
        self.assertEqual(item['observation_status'], 'truncated_file')
        self.assertEqual(item['owner'], 'BAD')
        self.assertEqual(
            item['declared_note_range'],
            [layout['bad_offset'], layout['bad_end']],
        )
        self.assertEqual(
            item['missing_file_range'],
            [layout['bad_available_end'], layout['bad_end']],
        )

    def test_real_padded_note_does_not_report_alignment_tail_as_corrupt(self) -> None:
        path = os.path.join(
            'test',
            'testfiles_for_unittests',
            'note_with_segment_padding',
            'main.elf',
        )
        with ELFFile.load_from_path(path) as elf:
            report = diagnose_notes(elf)

        self.assertEqual(report['summary']['source_count'], 2)
        self.assertEqual(report['summary']['physical_record_count'], 1)
        record = report['records'][0]
        self.assertEqual(record['range'], [5808, 5828])
        self.assertEqual(
            [source['id'] for source in record['read_by']],
            ['section:24', 'segment:4'],
        )
        self.assertEqual(report['unverified_ranges'], [])
        self.assertEqual(report['partial_coverages'], [])


if __name__ == '__main__':
    unittest.main()
