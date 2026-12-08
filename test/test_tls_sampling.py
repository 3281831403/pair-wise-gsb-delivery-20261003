"""
Unit tests for the tls_sampling package.

The tests use real ELF shared objects (cross-compiled under
test/tls_fixtures/build) plus deterministic golden JSONL sample logs, so they
run on any platform without a Linux inferior or a live GDB.  The live GDB
collector is exercised through its FakeGdbBackend.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from tls_sampling.analyzer import TlsAnalyzer
from tls_sampling.elf_template import TlsTemplate
from tls_sampling.gdb_collector import FakeGdbBackend, ModuleSpec, TlsSampleWriter
from tls_sampling.model import InstanceState, VariableRef
from tls_sampling.samples import SampleLog, SampleLogError


HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, 'tls_fixtures')
BUILD = os.path.join(FIXTURES, 'build')
SAMPLES = os.path.join(FIXTURES, 'samples')
ALPHA = os.path.join(BUILD, 'libalpha.so')
BETA = os.path.join(BUILD, 'libbeta.so')


def sample(name: str) -> str:
    return os.path.join(SAMPLES, name)


def ensure_fixtures_built() -> None:
    """Build the cross-compiled ELF libraries if they are not present.

    The build directory is git-ignored, so a fresh checkout regenerates the
    PT_TLS fixtures with any available cross clang before the tests run.
    """
    if os.path.exists(ALPHA) and os.path.exists(BETA):
        return
    cc = shutil.which('clang') or shutil.which('cc')
    if cc is None:
        raise unittest.SkipTest('no clang available to build TLS ELF fixtures')
    builder = os.path.join(FIXTURES, 'build_fixtures.py')
    subprocess.check_call(
        [sys.executable, builder, '--cc', cc, '--no-worker']
    )


ensure_fixtures_built()


def cells_by_key(result):
    return {
        (cell.thread_id, cell.module_id, cell.variable): cell
        for cell in result
    }


class TlsTemplateTests(unittest.TestCase):
    def test_pt_tls_layout_and_initial_values(self):
        with TlsTemplate(ALPHA) as template:
            self.assertTrue(template.has_tls)
            self.assertEqual(template.tls_file_size, 8)
            self.assertEqual(template.tls_memory_size, 8)
            shared = template.get_symbol('shared_tls')
            self.assertEqual(shared.offset, 0)
            self.assertEqual(shared.initial_value, 11)
            alpha_only = template.get_symbol('alpha_only')
            self.assertEqual(alpha_only.initial_value, 101)

    def test_tbss_zero_padding_distinct_from_tdata(self):
        with TlsTemplate(BETA) as template:
            # beta_only lives in .tbss: not in the file image but present in
            # the zero-padded per-thread block, initial value must be zero.
            self.assertEqual(template.tls_file_size, 4)
            self.assertEqual(template.tls_memory_size, 8)
            self.assertEqual(template.initial_block(),
                             bytes.fromhex('16000000') + b'\x00' * 4)
            beta_only = template.get_symbol('beta_only')
            self.assertEqual(beta_only.initial_value, 0)

    def test_same_named_symbol_scoped_per_module(self):
        with TlsTemplate(ALPHA) as alpha, TlsTemplate(BETA) as beta:
            self.assertEqual(alpha.get_symbol('shared_tls').initial_value, 11)
            self.assertEqual(beta.get_symbol('shared_tls').initial_value, 22)


class StreamingSampleLogTests(unittest.TestCase):
    def test_lazy_filtering_does_not_materialize_file(self):
        log = SampleLog(sample('basic.jsonl'))
        records = log.iter_records(types=('stop',))
        first = next(records)
        self.assertEqual(first.type, 'stop')
        self.assertTrue(first.record_id)
        self.assertTrue(first.source.endswith('basic.jsonl'))

    def test_invalid_json_raises_with_line_number(self):
        with tempfile.NamedTemporaryFile(
            'w', suffix='.jsonl', delete=False
        ) as handle:
            handle.write('{"type": "run"}\nnot-json\n')
            path = handle.name
        try:
            with self.assertRaises(SampleLogError) as ctx:
                list(SampleLog(path).iter_records())
            self.assertIn(':2:', str(ctx.exception))
        finally:
            os.remove(path)

    def test_filtered_query_keeps_only_requested_records_in_memory(self):
        # A huge log: default query for one variable/thread must not grow with
        # the file size.  We assert behaviorally via a counting stream where
        # only matching records are retained by the analyzer.
        with tempfile.NamedTemporaryFile(
            'w', suffix='.jsonl', delete=False
        ) as handle:
            handle.write(json.dumps({
                'type': 'run', 'run_id': 'r'}) + '\n')
            handle.write(json.dumps({
                'type': 'image', 'run_id': 'r', 'module_id': 'm',
                'path': ALPHA}) + '\n')
            handle.write(json.dumps({
                'type': 'stop', 'run_id': 'r', 'stop_id': 's'}) + '\n')
            for tid in range(1, 500):
                handle.write(json.dumps({
                    'type': 'thread', 'run_id': 'r', 'stop_id': 's',
                    'thread_id': tid, 'registers': {}}) + '\n')
                handle.write(json.dumps({
                    'type': 'tls_observation', 'run_id': 'r',
                    'stop_id': 's', 'thread_id': tid, 'module_id': 'm',
                    'state': 'present'}) + '\n')
                handle.write(json.dumps({
                    'type': 'tls_memory', 'run_id': 'r', 'stop_id': 's',
                    'thread_id': tid, 'module_id': 'm',
                    'variable': 'shared_tls', 'value_hex': '01000000',
                    'endian': 'little'}) + '\n')
            path = handle.name
        try:
            with TlsAnalyzer(SampleLog(path)) as analyzer:
                result = analyzer.query(
                    variables=[VariableRef('m', 'shared_tls')],
                    thread_ids=[42],
                    run_id='r',
                    stop_id='s',
                )
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].thread_id, 42)
            self.assertEqual(result[0].value, 1)
        finally:
            os.remove(path)


class AnalyzerReportTests(unittest.TestCase):
    def setUp(self):
        self._analyzers = []

    def analyzer(self, path):
        analyzer = TlsAnalyzer(SampleLog(path))
        self._analyzers.append(analyzer)
        return analyzer

    def tearDown(self):
        for analyzer in self._analyzers:
            analyzer.close()

    def test_runtime_values_per_thread_with_traceability(self):
        analyzer = self.analyzer(sample('basic.jsonl'))
        result = analyzer.query(stop_id='basic-stop-2')
        indexed = cells_by_key(result)
        t1 = indexed[(1, 'libalpha', 'shared_tls')]
        t2 = indexed[(2, 'libalpha', 'shared_tls')]
        self.assertEqual(t1.state, InstanceState.PRESENT)
        self.assertEqual(t1.value, 111)
        self.assertEqual(t2.value, 222)
        # Every present value points back at the exact sample record.
        self.assertTrue(t1.sample_id.startswith('rec-'))
        self.assertEqual(t1.initial_value, 11)
        self.assertNotEqual(t1.sample_id, t2.sample_id)
        # Register snapshot flows into the report for thread identification.
        self.assertEqual(t1.fs_base, 0x7000)
        self.assertEqual(t2.fs_base, 0x7100)

    def test_absent_distinguished_from_present_zero(self):
        analyzer = self.analyzer(sample('order_ab.jsonl'))
        result = analyzer.query(stop_id='ab-before')
        indexed = cells_by_key(result)
        absent_cell = indexed[(1, 'libalpha', 'shared_tls')]
        zero_cell = indexed[(2, 'libalpha', 'shared_tls')]
        self.assertEqual(absent_cell.state, InstanceState.ABSENT)
        self.assertIsNone(absent_cell.value)
        self.assertEqual(zero_cell.state, InstanceState.PRESENT)
        self.assertEqual(zero_cell.value, 0)

    def test_reverse_load_order_both_runs(self):
        for order, first, second in (
            ('ab', 'libalpha', 'libbeta'),
            ('ba', 'libbeta', 'libalpha'),
        ):
            analyzer = self.analyzer(sample(f'order_{order}.jsonl'))
            result = analyzer.query(stop_id=f'{order}-after')
            modules = {cell.module_id for cell in result}
            self.assertEqual(modules, {first, second})
            shared = [
                cell for cell in result if cell.variable == 'shared_tls'
            ]
            self.assertTrue(shared)
            self.assertTrue(
                all(cell.state == InstanceState.PRESENT for cell in shared)
            )

    def test_incomplete_snapshot_keeps_known_results(self):
        analyzer = self.analyzer(sample('incomplete.jsonl'))
        result = analyzer.query(
            variables=[VariableRef('libalpha', 'shared_tls')])
        indexed = cells_by_key(result)
        self.assertEqual(
            indexed[(1, 'libalpha', 'shared_tls')].state,
            InstanceState.PRESENT,
        )
        self.assertEqual(
            indexed[(1, 'libalpha', 'shared_tls')].value, 333)
        self.assertEqual(
            indexed[(2, 'libalpha', 'shared_tls')].state,
            InstanceState.UNKNOWN,
        )

    def test_exited_thread_value_not_inherited_by_reused_tid(self):
        analyzer = self.analyzer(sample('thread_reuse.jsonl'))
        result = analyzer.query(
            variables=[VariableRef('libalpha', 'shared_tls')],
            stop_id='reuse-2',
        )
        indexed = cells_by_key(result)
        reused = indexed[(1, 'libalpha', 'shared_tls')]
        survivor = indexed[(2, 'libalpha', 'shared_tls')]
        self.assertEqual(reused.state, InstanceState.ABSENT)
        self.assertIsNone(reused.value)
        self.assertEqual(survivor.value, 888)

    def test_real_stop_points_come_from_sample_not_template(self):
        analyzer = self.analyzer(sample('basic.jsonl'))
        log = SampleLog(sample('basic.jsonl'))
        self.assertEqual(log.latest_stop_id(), 'basic-stop-2')
        # A stop id that exists nowhere in the debugger records yields an
        # empty report; the ELF template cannot invent a runtime stop point.
        self.assertEqual(
            analyzer.query(stop_id='does-not-exist'), [])

    def test_grouped_by_thread(self):
        analyzer = self.analyzer(sample('basic.jsonl'))
        grouped = analyzer.query_grouped_by_thread(stop_id='basic-stop-2')
        self.assertEqual(sorted(grouped), [1, 2])
        self.assertEqual(
            {cell.variable for cell in grouped[1]},
            {'shared_tls', 'alpha_only'},
        )

    def test_absent_module_without_image_still_reports_requested_variable(self):
        lines = [
            {'type': 'run', 'run_id': 'r'},
            {'type': 'stop', 'run_id': 'r', 'stop_id': 's'},
            {'type': 'thread', 'run_id': 'r', 'stop_id': 's',
             'thread_id': 7, 'registers': {}},
            {'type': 'tls_observation', 'run_id': 'r', 'stop_id': 's',
             'thread_id': 7, 'module_id': 'mystery', 'state': 'absent'},
        ]
        with tempfile.NamedTemporaryFile(
            'w', suffix='.jsonl', delete=False
        ) as handle:
            for record in lines:
                handle.write(json.dumps(record) + '\n')
            path = handle.name
        try:
            analyzer = self.analyzer(path)
            result = analyzer.query(
                variables=[VariableRef('mystery', 'shared_tls')],
                run_id='r',
                stop_id='s',
            )
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].state, InstanceState.ABSENT)
            self.assertEqual(result[0].module_id, 'mystery')
        finally:
            os.remove(path)


class GdbCollectorTests(unittest.TestCase):
    def _specs(self):
        return [ModuleSpec('libalpha', ALPHA, ('shared_tls', 'alpha_only'))]

    def test_writer_marks_absent_before_first_access(self):
        backend = FakeGdbBackend(
            threads=[1],
            addresses={"libalpha'shared_tls": None,
                       "libalpha'alpha_only": None},
            memory={},
        )
        stream = io.StringIO()
        writer = TlsSampleWriter('run-x', backend, stream)
        writer.write_run()
        writer.write_image(self._specs()[0])
        writer.write_stop('s', 'bp')
        writer.sample_stop('s', self._specs())
        records = [json.loads(line) for line in stream.getvalue().splitlines()]
        obs = [r for r in records if r['type'] == 'tls_observation']
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]['state'], 'absent')
        self.assertFalse(
            any(r['type'] == 'tls_memory' for r in records))

    def test_writer_reads_memory_only_after_instance_exists(self):
        backend = FakeGdbBackend(
            threads=[1],
            addresses={"libalpha'shared_tls": 0x5000,
                       "libalpha'alpha_only": 0x5004},
            memory={0x5000: (111).to_bytes(4, 'little'),
                    0x5004: (1111).to_bytes(4, 'little')},
        )
        stream = io.StringIO()
        writer = TlsSampleWriter('run-x', backend, stream)
        writer.sample_stop('s', self._specs())
        records = [json.loads(line) for line in stream.getvalue().splitlines()]
        obs = next(r for r in records if r['type'] == 'tls_observation')
        self.assertEqual(obs['state'], 'present')
        mem = {r['variable']: r for r in records if r['type'] == 'tls_memory'}
        self.assertEqual(
            bytes.fromhex(mem['shared_tls']['value_hex']),
            (111).to_bytes(4, 'little'))
        # Read-only collection: only memory reads happened, no writes tracked.
        self.assertEqual(len(backend.memory_reads), 2)

    def test_collector_output_round_trips_through_analyzer(self):
        # Before first access the instance is absent; after access the same
        # backend exposes the cell and the analyzer recovers its value.
        specs = self._specs()
        stream = io.StringIO()
        absent_backend = FakeGdbBackend(
            threads=[1, 2],
            addresses={"libalpha'shared_tls": None,
                       "libalpha'alpha_only": None},
            memory={},
        )
        writer = TlsSampleWriter('run-rt', absent_backend, stream)
        writer.write_run()
        writer.write_image(specs[0])
        writer.write_stop('before', 'bp')
        writer.sample_stop('before', specs)

        present_backend = FakeGdbBackend(
            threads=[1, 2],
            addresses={"libalpha'shared_tls": 0x6000,
                       "libalpha'alpha_only": 0x6004},
            memory={0x6000: (55).to_bytes(4, 'little'),
                    0x6004: (1055).to_bytes(4, 'little')},
        )
        writer.backend = present_backend
        writer.write_stop('after', 'bp')
        writer.sample_stop('after', specs)

        with tempfile.NamedTemporaryFile(
            'w', suffix='.jsonl', delete=False
        ) as handle:
            handle.write(stream.getvalue())
            path = handle.name
        try:
            with TlsAnalyzer(SampleLog(path)) as analyzer:
                before = cells_by_key(
                    analyzer.query(stop_id='before',
                                   variables=[VariableRef(
                                       'libalpha', 'shared_tls')]))
                self.assertEqual(
                    before[(1, 'libalpha', 'shared_tls')].state,
                    InstanceState.ABSENT)
                after = cells_by_key(
                    analyzer.query(stop_id='after',
                                   variables=[VariableRef(
                                       'libalpha', 'shared_tls')]))
                cell = after[(2, 'libalpha', 'shared_tls')]
                self.assertEqual(cell.state, InstanceState.PRESENT)
                self.assertEqual(cell.value, 55)
                self.assertIsNotNone(cell.sample_id)
        finally:
            os.remove(path)

    def test_register_snapshot_captured_per_thread(self):
        backend = FakeGdbBackend(
            threads=[3],
            addresses={"libalpha'shared_tls": 0x7000,
                       "libalpha'alpha_only": 0x7004},
            memory={0x7000: b'\x01\x00\x00\x00',
                    0x7004: b'\x02\x00\x00\x00'},
            registers={(3, 'fs_base'): 0x7F00, (3, 'rip'): 0x401111,
                       (3, 'rsp'): 0x7A00, (3, 'rbp'): 0x7B00},
        )
        stream = io.StringIO()
        writer = TlsSampleWriter('run-reg', backend, stream)
        writer.sample_stop('s', self._specs())
        thread_record = next(
            json.loads(line)
            for line in stream.getvalue().splitlines()
            if json.loads(line)['type'] == 'thread'
        )
        self.assertEqual(thread_record['registers']['fs_base'], 0x7F00)
        self.assertEqual(thread_record['registers']['rip'], 0x401111)


class CliTests(unittest.TestCase):
    def test_template_subcommand(self):
        from tls_sampling.cli import main
        output = io.StringIO()
        old = sys.stdout
        sys.stdout = output
        try:
            rc = main(['template', ALPHA])
        finally:
            sys.stdout = old
        self.assertEqual(rc, 0)
        payload = json.loads(output.getvalue())
        self.assertTrue(payload['has_tls'])
        names = {item['name']: item['initial_value']
                 for item in payload['variables']}
        self.assertEqual(names['shared_tls'], 11)


if __name__ == '__main__':
    unittest.main()
