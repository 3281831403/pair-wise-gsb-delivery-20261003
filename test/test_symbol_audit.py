"""Per-round symbol table audits: staged vs. published vs. rejected."""
import os
import struct
import time
import tracemalloc
import unittest
from io import BytesIO
from types import SimpleNamespace

from elftools.construct import Container
from elftools.elf.elffile import ELFFile
from elftools.elf.sections import StringTableSection, SymbolTableSection
from elftools.elf.structs import ELFStructs
from elftools.elf.symbol_audit import (
    ObservationState,
    audit_round,
    audit_rounds,
)


def pack_entry(st_name, st_value, st_size, st_info, st_other, st_shndx,
               elfclass=64, little_endian=True):
    if elfclass == 32:
        fmt = ('<' if little_endian else '>') + 'IIIBBH'
        return struct.pack(fmt, st_name, st_value, st_size,
                           st_info, st_other, st_shndx)
    fmt = ('<' if little_endian else '>') + 'IBBHQQ'
    return struct.pack(fmt, st_name, st_info, st_other,
                       st_shndx, st_value, st_size)


def make_symbol_table(data, strings=b'\0', *, elfclass=64, little_endian=True,
                      entsize=None, declared_size=None, declared_strsize=None):
    structs = ELFStructs(elfclass=elfclass, little_endian=little_endian)
    structs.create_basic_structs()
    structs.create_advanced_structs()
    if entsize is None:
        entsize = structs.Elf_Sym.sizeof()
    elf = SimpleNamespace(stream=BytesIO(data), structs=structs)
    strtab = StringTableSection(Container(
        sh_offset=0,
        sh_size=len(strings) if declared_strsize is None else declared_strsize,
        sh_flags=0, sh_addralign=1), '.strtab', elf)
    strtab.stream = BytesIO(strings)
    return SymbolTableSection(Container(
        sh_offset=0,
        sh_size=len(data) if declared_size is None else declared_size,
        sh_entsize=entsize, sh_flags=0, sh_addralign=1), '.symtab', elf, strtab)


def make_entries(count, elfclass=64, little_endian=True, padding=0):
    entries = []
    for i in range(count):
        entries.append(pack_entry(
            st_name=1 + i * 6, st_value=0x1000 + i, st_size=4 * i,
            st_info=(i % 256), st_other=255 - (i % 256), st_shndx=i % 0xff00,
            elfclass=elfclass, little_endian=little_endian) + b'\xa5' * padding)
    return entries


NAMES = b'\0' + b''.join(b'name%d\0' % i for i in range(200))


class TestPublishedRound(unittest.TestCase):
    def test_all_observations_published(self):
        entries = make_entries(8)
        table = make_symbol_table(b''.join(entries), NAMES)
        report = audit_round(table, range(8), round_id='run')
        self.assertTrue(report.final_confirmation)
        self.assertEqual(report.static_count, 8)
        self.assertEqual(report.committed, 8)
        self.assertEqual(report.staged, 0)
        self.assertEqual(report.rejected, 0)
        self.assertEqual(report.unknown, 0)
        for i, record in enumerate(report.records):
            self.assertIs(record.state, ObservationState.PUBLISHED)
            self.assertEqual(record.index, i)
            symbol = table.get_symbol(i)
            self.assertEqual(record.entry, symbol.entry)
            self.assertEqual(record.name, symbol.name)
            self.assertEqual(record.name, 'name%d' % i)

    def test_committed_and_rejected_counts_are_independent(self):
        table = make_symbol_table(b''.join(make_entries(4)), NAMES)
        report = audit_round(table, [-1, 0, 1, 4, 2, 3, 10**9])
        self.assertEqual(report.committed, 4)
        self.assertEqual(report.rejected, 3)
        self.assertEqual(report.staged, 0)
        self.assertEqual(report.unknown, 0)
        rejected = report.by_state(ObservationState.REJECTED)
        self.assertEqual([r.index for r in rejected], [-1, 4, 10**9])
        for record in rejected:
            self.assertIsNone(record.entry)
            self.assertIn('extent', record.detail)

    def test_both_elfclasses_and_byte_orders(self):
        for elfclass in (32, 64):
            for little_endian in (False, True):
                for padding in (0, 8):
                    with self.subTest(elfclass=elfclass,
                                      little_endian=little_endian,
                                      padding=padding):
                        entries = make_entries(5, elfclass, little_endian,
                                               padding)
                        table = make_symbol_table(
                            b''.join(entries), NAMES, elfclass=elfclass,
                            little_endian=little_endian,
                            entsize=len(entries[0]))
                        report = audit_round(table, range(5))
                        self.assertEqual(report.committed, 5)
                        for i, record in enumerate(report.records):
                            symbol = table.get_symbol(i)
                            self.assertEqual(record.entry, symbol.entry)
                            self.assertEqual(record.name, symbol.name)


class TestTruncatedRound(unittest.TestCase):
    def make_truncated(self):
        # The image declares 8 records, but the stream only backs two full
        # entries plus half of the third.
        entries = make_entries(8)
        full = b''.join(entries)
        return make_symbol_table(full[:2 * 24 + 12], NAMES,
                                 declared_size=len(full))

    def test_staged_unknown_and_committed_are_distinct(self):
        report = audit_round(self.make_truncated(), range(8))
        states = [record.state for record in report.records]
        self.assertEqual(states, [ObservationState.PUBLISHED] * 2
                         + [ObservationState.STAGED]
                         + [ObservationState.UNKNOWN] * 5)
        self.assertEqual(report.committed, 2)
        self.assertEqual(report.staged, 1)
        self.assertEqual(report.unknown, 5)
        self.assertEqual(report.rejected, 0)
        self.assertFalse(report.final_confirmation)

    def test_static_count_is_not_reported_as_committed(self):
        # The image's constant table claims 8 records; taking that as the
        # completed count would misjudge a round that committed only 2.
        report = audit_round(self.make_truncated(), range(8))
        self.assertEqual(report.static_count, 8)
        self.assertNotEqual(report.committed, report.static_count)
        staged = report.by_state(ObservationState.STAGED)
        self.assertEqual(len(staged), 1)
        self.assertIsNone(staged[0].entry)


class TestIndependentRounds(unittest.TestCase):
    def test_identical_content_rounds_keep_separate_evidence(self):
        # Two rounds with identical record content, indices and slots: one
        # committed every record, the other only a few.  A report keyed on
        # content would merge them; the audit must not.
        data = b''.join(make_entries(8))
        complete = make_symbol_table(data, NAMES)
        truncated = make_symbol_table(data[:2 * 24 + 12], NAMES,
                                      declared_size=len(data))
        observations = list(range(8))
        reports = list(audit_rounds([
            (complete, observations),
            (truncated, observations),
        ]))
        self.assertEqual([r.round_id for r in reports], [0, 1])
        full, partial = reports
        self.assertEqual(full.committed, 8)
        self.assertEqual(partial.committed, 2)
        # The incomplete round keeps its own unknowns instead of inheriting
        # the other round's completed count.
        self.assertEqual(partial.unknown, 5)
        self.assertEqual(partial.staged, 1)
        self.assertFalse(partial.final_confirmation)
        self.assertTrue(full.final_confirmation)
        # Both rounds' conclusions stay viewable at the same time.
        self.assertEqual(full.committed + partial.committed, 10)
        for record in partial.by_state(ObservationState.UNKNOWN):
            self.assertIsNone(record.entry)
            self.assertIsNone(record.name)

    def test_round_does_not_touch_other_rounds_stream(self):
        data = b''.join(make_entries(4))
        broken = make_symbol_table(b'', NAMES, declared_size=len(data))
        healthy = make_symbol_table(data, NAMES)
        partial, full = list(audit_rounds([
            (broken, range(4)),
            (healthy, range(4)),
        ]))
        self.assertEqual(partial.committed, 0)
        self.assertEqual(partial.unknown, 4)
        self.assertEqual(full.committed, 4)


class TestNameSampling(unittest.TestCase):
    def test_unterminated_or_missing_name_stays_unconfirmed(self):
        long_name = b'x' * 5000  # No terminator within the sample window.
        strings = b'\0ok\0' + long_name
        entries = [pack_entry(1, 0, 0, 0, 0, 0),
                   pack_entry(4, 0, 0, 0, 0, 0),
                   pack_entry(len(strings) + 10, 0, 0, 0, 0, 0)]
        table = make_symbol_table(b''.join(entries), strings)
        report = audit_round(table, range(3))
        self.assertEqual(report.committed, 3)
        names = [record.name for record in report.records]
        self.assertEqual(names, ['ok', None, None])


class TestDiagnosticFootprint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.count = 50_000
        cls.entries = make_entries(cls.count)
        cls.data = b''.join(cls.entries)
        cls.observations = [i * cls.count // 80 for i in range(80)]

    def fresh_table(self):
        return make_symbol_table(self.data, NAMES)

    def test_sampling_and_results_stay_under_one_mib(self):
        table = self.fresh_table()
        tracemalloc.start()
        try:
            report = audit_round(table, self.observations)
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(report.committed, 80)
        self.assertLess(peak, 1024 * 1024)
        # The audit samples single entries; it must not pull the section's
        # cached table buffers (the whole 1.2 MB table) into memory.
        self.assertNotIn('_symtab_data', table.__dict__)
        self.assertNotIn('_strtab_data', table.__dict__)

    def test_diagnostic_run_within_twice_normal_run(self):
        normal_table = self.fresh_table()
        start = time.perf_counter()
        self.assertEqual(len(list(normal_table.iter_symbols())), self.count)
        normal = time.perf_counter() - start

        diag_table = self.fresh_table()
        start = time.perf_counter()
        report = audit_round(diag_table, self.observations)
        diagnostic = time.perf_counter() - start
        self.assertEqual(report.committed, 80)
        self.assertLessEqual(diagnostic, 2 * normal)


class TestRealImage(unittest.TestCase):
    SAMPLE = os.path.join('examples', 'sample_exe64.elf')

    def symtab(self, stream):
        elf = ELFFile(stream)
        for section in elf.iter_sections():
            if isinstance(section, SymbolTableSection) \
                    and section.name == '.symtab':
                return section
        self.fail('no .symtab in %s' % self.SAMPLE)

    def test_events_check_against_image_and_actual_run(self):
        # The sample image's .symtab declares exactly 80 records; audit all
        # of them and cross-check every published record against one actual
        # run of the library's own iterator.
        with open(self.SAMPLE, 'rb') as stream:
            section = self.symtab(stream)
            self.assertEqual(section.num_symbols(), 80)
            expected = list(section.iter_symbols())
            report = audit_round(section, range(80))
            self.assertTrue(report.final_confirmation)
            self.assertEqual(report.static_count, 80)
            self.assertEqual(report.committed, 80)
            self.assertEqual(report.staged + report.rejected + report.unknown, 0)
            for record, symbol in zip(report.records, expected):
                self.assertEqual(record.entry, symbol.entry)
                self.assertEqual(record.name, symbol.name)

    def test_truncated_image_round(self):
        with open(self.SAMPLE, 'rb') as stream:
            data = stream.read()
        section = self.symtab(BytesIO(data))
        offset = section['sh_offset']
        # This run's stream backs 5 full records plus half of the sixth;
        # the image still declares all 80.
        section.stream = BytesIO(data[:offset + 5 * 24 + 12])
        report = audit_round(section, range(80))
        self.assertEqual(report.static_count, 80)
        self.assertEqual(report.committed, 5)
        self.assertEqual(report.staged, 1)
        self.assertEqual(report.unknown, 74)
        self.assertFalse(report.final_confirmation)
        published = report.by_state(ObservationState.PUBLISHED)
        self.assertEqual([r.index for r in published], list(range(5)))


if __name__ == '__main__':
    unittest.main()
