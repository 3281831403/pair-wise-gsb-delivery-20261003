#-------------------------------------------------------------------------------
# Tests for the ifunc_diag diagnostic package.
#
# These tests are fully local and deterministic: synthetic ELF objects exercise
# the static reader, and hand-built JSONL event streams exercise every runtime
# classification path (including module unload and run isolation), without
# needing QEMU, a guest OS or a working ELF linker.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
import json
import os
import sys
import unittest
import uuid

sys.path[0:0] = ['.', 'test']

from ifunc_diag.addressbook import AddressBook, AddressState
from ifunc_diag.cli import main as cli_main
from ifunc_diag.compare import (
    ImplementationVerdict,
    compare_runs,
)
from ifunc_diag.elfstatic import StaticELF
from ifunc_diag.ingest import (
    ELFSymbolProvider,
    build_run_record,
    load_run_record,
    load_trace,
)
from ifunc_diag.model import EvidenceKind, ResolveStatus
from ifunc_elf_builder import build_sample_ifunc_elf


def _writable_path(filename: str) -> str:
    """Return a unique file path inside an already-writable directory.

    The restricted sandbox used here blocks creating new writable
    subdirectories while still permitting new files in existing writable
    directories, so tests must not rely on tempfile.mkdtemp().
    """
    unique = f'{uuid.uuid4().hex}_{filename}'
    for base in (
        os.path.join(os.getcwd(), 'test'),
        os.getcwd(),
    ):
        candidate = os.path.join(base, unique)
        try:
            with open(candidate, 'w', encoding='utf-8'):
                pass
            os.remove(candidate)
            return candidate
        except OSError:
            continue
    raise OSError('no writable directory available for test fixtures')


def _event(**kwargs):
    return json.dumps(kwargs)


def _run_start(run_id='run-a', cpu='baseline', target='/tmp/prog'):
    return _event(
        event='run_start', run_id=run_id, cpu_label=cpu,
        target=target, argv=['./prog'],
    )


def _module(soname='libc.so.6', start=0x700000, end=0x780000,
            bias=0x700000, vaddr_base=0, loaded=True, path='/lib/libc.so.6'):
    return _event(
        event='module_load', soname=soname, path=path, build_id='abc123',
        load_bias=hex(bias), vaddr_base=hex(vaddr_base),
        start=hex(start), end=hex(end),
    )


class StaticELFTests(unittest.TestCase):
    def setUp(self):
        self.elf_path = _writable_path('sample.elf')
        build_sample_ifunc_elf(self.elf_path)

    def tearDown(self):
        if os.path.exists(self.elf_path):
            os.remove(self.elf_path)

    def test_detects_gnu_ifunc_and_plain_import(self):
        with StaticELF(self.elf_path) as reader:
            ifunc = reader.symbol_evidence('memcpy', 'sample.elf')
            plain = reader.symbol_evidence('puts', 'sample.elf')

        self.assertIsNotNone(ifunc)
        self.assertTrue(ifunc.is_ifunc)
        self.assertFalse(ifunc.is_import)
        self.assertTrue(ifunc.defined_here)
        self.assertEqual(ifunc.resolver_vaddr, 0x10)
        self.assertEqual(ifunc.got_plt_vaddr, 0x2010)

        self.assertIsNotNone(plain)
        self.assertFalse(plain.is_ifunc)
        self.assertTrue(plain.is_import)
        self.assertFalse(plain.defined_here)
        self.assertEqual(plain.got_plt_vaddr, 0x2018)

    def test_unknown_symbol_returns_none(self):
        with StaticELF(self.elf_path) as reader:
            self.assertIsNone(
                reader.symbol_evidence('does_not_exist', 'sample.elf')
            )


class AddressBookTests(unittest.TestCase):
    def _record_modules(self):
        lines = [
            _run_start(),
            _module(start=0x700000, end=0x780000, bias=0x700000),
        ]
        record = load_trace(lines)
        return record.modules

    def test_maps_runtime_address_to_image_offset(self):
        book = AddressBook(self._record_modules())
        resolution = book.resolve(0x701234)
        self.assertEqual(resolution.state, AddressState.MAPPED)
        self.assertEqual(resolution.file_offset, 0x1234)
        self.assertEqual(resolution.static_vaddr, 0x1234)

    def test_unloaded_mapping_is_not_backfilled(self):
        book = AddressBook(self._record_modules())
        book.mark_unloaded('libc.so.6')
        resolution = book.resolve(0x701234)
        self.assertEqual(resolution.state, AddressState.UNLOADED)
        self.assertFalse(resolution.is_usable)
        self.assertIsNone(resolution.file_offset)

    def test_unknown_address(self):
        book = AddressBook(self._record_modules())
        self.assertEqual(book.resolve(0x1).state, AddressState.UNKNOWN)
        self.assertEqual(book.resolve(None).state, AddressState.UNKNOWN)


class IngestClassificationTests(unittest.TestCase):
    def test_insufficient_when_symbol_never_reached(self):
        lines = [_run_start(), _module()]
        record = load_trace(lines)
        # No symbol events at all -> nothing observed, nothing to confirm.
        self.assertEqual(record.symbols, {})

    def test_not_resolved_when_got_still_points_at_trampoline(self):
        lines = [
            _run_start(),
            _module(start=0x700000, end=0x780000, bias=0x700000),
            _event(
                event='symbol_break', symbol='memcpy',
                trampoline=hex(0x710050), stop=hex(0x710050),
                got_slot=hex(0x2010), got_value=hex(0x710050),
            ),
        ]
        record = load_trace(lines)
        observation = record.symbols['memcpy']
        self.assertEqual(observation.status, ResolveStatus.NOT_RESOLVED)
        # Three distinct meanings preserved on the observation object.
        self.assertEqual(observation.addresses.trampoline_vaddr, 0x710050)
        self.assertIsNone(observation.addresses.post_call_vaddr)
        self.assertEqual(observation.addresses.stop_vaddr, 0x710050)

    def test_resolved_locates_image_relative_position(self):
        lines = [
            _run_start(),
            _module(start=0x700000, end=0x780000, bias=0x700000),
            _event(
                event='symbol_break', symbol='memcpy',
                trampoline=hex(0x710050), stop=hex(0x710050),
                got_slot=hex(0x2010), got_value=hex(0x710050),
            ),
            _event(
                event='symbol_resolved', symbol='memcpy',
                post_call=hex(0x720200), stop=hex(0x720200),
                insn_bytes='f30f1fa0', return_value=0,
            ),
        ]
        record = load_trace(lines)
        observation = record.symbols['memcpy']
        self.assertEqual(observation.status, ResolveStatus.RESOLVED)
        self.assertEqual(observation.target_module_soname, 'libc.so.6')
        self.assertEqual(observation.target_file_offset, 0x20200)
        self.assertEqual(observation.target_static_vaddr, 0x20200)
        self.assertEqual(observation.target_insn_bytes, 'f30f1fa0')

    def test_unload_after_resolution_downgrades_and_never_backfills(self):
        lines = [
            _run_start(),
            _module(start=0x700000, end=0x780000, bias=0x700000),
            _event(
                event='symbol_break', symbol='memcpy',
                trampoline=hex(0x710050), stop=hex(0x710050),
                got_slot=hex(0x2010), got_value=hex(0x710050),
            ),
            _event(
                event='symbol_resolved', symbol='memcpy',
                post_call=hex(0x720200), stop=hex(0x720200),
            ),
            _event(event='module_unload', soname='libc.so.6'),
        ]
        record = load_trace(lines)
        observation = record.symbols['memcpy']
        self.assertEqual(observation.status, ResolveStatus.INSUFFICIENT_TRACE)
        self.assertIsNone(observation.target_module_soname)
        self.assertTrue(
            any('retired' in note or 'unloaded' in note for note in observation.notes)
        )

    def test_plain_import_control_is_tracked_alongside_ifunc(self):
        lines = [
            _run_start(),
            _module(),
            _event(
                event='symbol_break', symbol='memcpy',
                trampoline=hex(0x710050), stop=hex(0x710050),
                got_slot=hex(0x2010), got_value=hex(0x710050),
            ),
            _event(
                event='symbol_break', symbol='puts',
                trampoline=hex(0x710080), stop=hex(0x710080),
                got_slot=hex(0x2018), got_value=hex(0x710080),
            ),
        ]
        record = load_trace(lines)
        self.assertIn('memcpy', record.symbols)
        self.assertIn('puts', record.symbols)
        self.assertEqual(
            record.symbols['puts'].status, ResolveStatus.NOT_RESOLVED
        )


class ComparisonTests(unittest.TestCase):
    def _resolved_run(self, run_id, cpu, target_offset, insn, ret=7):
        lines = [
            _run_start(run_id=run_id, cpu=cpu),
            _module(start=0x700000, end=0x780000, bias=0x700000),
            _event(
                event='symbol_break', symbol='memcpy',
                trampoline=hex(0x710050), stop=hex(0x710050),
                got_slot=hex(0x2010), got_value=hex(0x710050),
            ),
            _event(
                event='symbol_resolved', symbol='memcpy',
                post_call=hex(0x700000 + target_offset),
                stop=hex(0x700000 + target_offset),
                insn_bytes=insn, return_value=ret,
            ),
        ]
        return load_trace(lines)

    def test_different_implementations_even_with_same_return_value(self):
        first = self._resolved_run('a', 'sse', 0x3000, '0f10')
        second = self._resolved_run('b', 'avx', 0x4000, 'c5f8', ret=7)
        comparison = compare_runs(first, second)
        item = next(item for item in comparison.symbols if item.symbol == 'memcpy')
        self.assertEqual(
            item.verdict, ImplementationVerdict.DIFFERENT_IMPLEMENTATION
        )
        self.assertEqual(item.return_values, (7, 7))
        self.assertTrue(
            any('return values match' in note for note in item.reasons)
        )

    def test_same_implementation_uses_offset_and_insn_not_runtime_addr(self):
        # Different runtime slide, identical image-relative entry + bytes.
        first_lines = [
            _run_start(run_id='a', cpu='sse'),
            _module(start=0x700000, end=0x780000, bias=0x700000),
            _event(event='symbol_resolved', symbol='memcpy',
                   post_call=hex(0x720300), stop=hex(0x720300),
                   insn_bytes='0f10'),
        ]
        second_lines = [
            _run_start(run_id='b', cpu='sse2'),
            _module(start=0x800000, end=0x880000, bias=0x800000),
            _event(event='symbol_resolved', symbol='memcpy',
                   post_call=hex(0x820300), stop=hex(0x820300),
                   insn_bytes='0f10'),
        ]
        comparison = compare_runs(
            load_trace(first_lines), load_trace(second_lines)
        )
        item = comparison.symbols[0]
        self.assertEqual(
            item.verdict, ImplementationVerdict.SAME_IMPLEMENTATION
        )

    def test_unconfirmed_when_one_run_did_not_resolve(self):
        resolved = self._resolved_run('a', 'sse', 0x3000, '0f10')
        unresolved_lines = [
            _run_start(run_id='b', cpu='avx'),
            _module(),
            _event(event='symbol_break', symbol='memcpy',
                   trampoline=hex(0x710050), stop=hex(0x710050),
                   got_slot=hex(0x2010), got_value=hex(0x710050)),
        ]
        comparison = compare_runs(resolved, load_trace(unresolved_lines))
        self.assertEqual(
            comparison.overall_verdict, ImplementationVerdict.UNCONFIRMED
        )


class PersistenceAndBatchTests(unittest.TestCase):
    def test_record_roundtrip_and_batch_cli(self):
        lines = [
            _run_start(),
            _module(),
            _event(event='symbol_resolved', symbol='memcpy',
                   post_call=hex(0x720200), stop=hex(0x720200),
                   insn_bytes='f30f'),
        ]
        record = build_run_record(lines)
        record_path = _writable_path('run.json')
        with open(record_path, 'w', encoding='utf-8') as handle:
            json.dump(record.to_dict(), handle)

        try:
            reloaded = load_run_record(record_path)
            self.assertEqual(reloaded.run_id, record.run_id)
            self.assertEqual(
                reloaded.symbols['memcpy'].status, ResolveStatus.RESOLVED
            )
            self.assertEqual(
                reloaded.modules[0].evidence, EvidenceKind.TRACE
            )

            # The batch command audits an arbitrary number of records while
            # only binding one record at a time.
            rc = cli_main(['batch', record_path])
            self.assertEqual(rc, 0)
        finally:
            if os.path.exists(record_path):
                os.remove(record_path)


class StaticPlusTraceTests(unittest.TestCase):
    def test_elf_declaration_and_trace_evidence_coexist(self):
        elf_path = _writable_path('joined.elf')
        build_sample_ifunc_elf(elf_path)
        provider = ELFSymbolProvider()
        try:
            lines = [
                _run_start(target=elf_path),
                _module(start=0x700000, end=0x780000, bias=0x700000),
                _event(
                    event='symbol_break', symbol='memcpy', is_ifunc=True,
                    trampoline=hex(0x710050), stop=hex(0x710050),
                    got_slot=hex(0x2010), got_value=hex(0x710050),
                ),
                _event(
                    event='symbol_resolved', symbol='memcpy', is_ifunc=True,
                    post_call=hex(0x720200), stop=hex(0x720200),
                ),
                _event(
                    event='symbol_break', symbol='puts',
                    trampoline=hex(0x710080), stop=hex(0x710080),
                    got_slot=hex(0x2018), got_value=hex(0x710080),
                ),
            ]
            record = load_trace(lines, provider)
        finally:
            provider.close()
            if os.path.exists(elf_path):
                os.remove(elf_path)

        memcpy = record.symbols['memcpy']
        self.assertIsNotNone(memcpy.static)
        self.assertTrue(memcpy.static.is_ifunc)
        self.assertTrue(memcpy.is_ifunc_subject)
        self.assertEqual(memcpy.status, ResolveStatus.RESOLVED)

        puts = record.symbols['puts']
        self.assertIsNotNone(puts.static)
        self.assertTrue(puts.static.is_import)
        self.assertFalse(puts.is_ifunc_subject)


if __name__ == '__main__':
    unittest.main()
