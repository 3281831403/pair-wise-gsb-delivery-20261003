"""Tests for measurement-only firmware write diagnostics."""

import contextlib
import io
import json
import statistics
import tempfile
import time
import unittest
from pathlib import Path

from elftools.elf.write_audit import (
    DEFAULT_MAX_JOURNAL_BYTES,
    OBSERVATION_PARTIAL,
    OUTCOME_CONFIRMED,
    OUTCOME_FAILED,
    OUTCOME_UNCONFIRMED,
    CompactWriteAudit,
    DiagnosticRecorder,
    MemoryReading,
    MemoryDevice,
    RunIdentity,
    compare_run_reports,
    execute_write,
    load_reports_from_directory,
    main,
    report_from_journal,
    resolve_address_layout,
    resolve_symbol_address,
    save_run_bundle,
    sequence_failure_policy,
)

ROOT = Path(__file__).resolve().parent.parent
COUNTER_ELF = ROOT / "test" / "testfiles_for_readelf" / "riscv-relocs.o.elf"
SAME_VALUE = 0x2A


class FirmwareWriteAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.layout = resolve_address_layout(COUNTER_ELF, "counter")

    def test_elf_layout_reports_original_counter_address(self) -> None:
        self.assertEqual(resolve_symbol_address(COUNTER_ELF, "counter"), 0x40)
        self.assertEqual(self.layout.address, 0x40)
        self.assertEqual(self.layout.name, "counter")
        self.assertEqual(self.layout.size, 4)
        self.assertEqual(self.layout.section_name, ".bss")
        self.assertEqual(self.layout.section_address, 0)
        self.assertEqual(self.layout.offset_in_section, 0x40)
        self.assertEqual(self.layout.section_type, "SHT_NOBITS")
        self.assertIsNone(self.layout.file_offset)
        self.assertEqual(self.layout.address_kind, "ordinary")

    def test_two_runs_same_final_value_have_different_evidence(self) -> None:
        success_identity = RunIdentity(
            run_id="run-success",
            run_uuid="a" * 32,
            started_at="2026-12-11T00:00:00Z",
        )
        success_recorder = DiagnosticRecorder(
            "run-success", self.layout, identity=success_identity
        )
        success_device = MemoryDevice(
            self.layout.address, SAME_VALUE, self.layout.size or 4
        )
        success_result = execute_write(
            success_recorder,
            "counter-round",
            success_device,
            value=SAME_VALUE,
            width=self.layout.size or 4,
            symbol="counter",
        )
        success_report = success_recorder.report()

        failure_identity = RunIdentity(
            run_id="run-failure",
            run_uuid="b" * 32,
            started_at="2026-12-11T00:01:00Z",
        )
        failure_recorder = DiagnosticRecorder(
            "run-failure", self.layout, identity=failure_identity
        )
        failure_device = MemoryDevice(
            self.layout.address,
            SAME_VALUE,
            self.layout.size or 4,
            failure_policy=sequence_failure_policy(["E_DEVICE_ALLOWED_FAILURE"]),
        )
        failure_result = execute_write(
            failure_recorder,
            "counter-round",
            failure_device,
            value=SAME_VALUE,
            width=self.layout.size or 4,
            symbol="counter",
        )
        failure_report = failure_recorder.report()

        self.assertEqual(success_result.final_outcome, OUTCOME_CONFIRMED)
        self.assertEqual(success_result.final_value, SAME_VALUE)
        self.assertEqual(failure_result.final_outcome, OUTCOME_FAILED)
        self.assertEqual(failure_result.final_value, SAME_VALUE)
        self.assertEqual(success_device.read(self.layout.address), SAME_VALUE)
        self.assertEqual(failure_device.read(self.layout.address), SAME_VALUE)

        self.assertEqual(success_report.identity.run_uuid, "a" * 32)
        self.assertEqual(failure_report.identity.run_uuid, "b" * 32)
        self.assertEqual(len(success_report.identity.fingerprint()), 64)
        self.assertEqual(success_report.status, OUTCOME_CONFIRMED)
        self.assertEqual(failure_report.status, OUTCOME_FAILED)

        success_round = success_report.round("counter-round")
        failure_round = failure_report.round("counter-round")
        self.assertEqual(success_round.final_reading.value, SAME_VALUE)
        self.assertEqual(failure_round.final_reading.value, SAME_VALUE)
        self.assertEqual(success_round.counts.attempts, 1)
        self.assertEqual(success_round.counts.confirmed, 1)
        self.assertEqual(success_round.counts.failed, 0)
        self.assertEqual(failure_round.counts.attempts, 1)
        self.assertEqual(failure_round.counts.confirmed, 0)
        self.assertEqual(failure_round.counts.failed, 1)
        self.assertEqual(failure_round.counts.allowed_failures, 1)

        success_observation = success_result.observations[0]
        failure_observation = failure_result.observations[0]
        self.assertTrue(success_observation.confirmed)
        self.assertIsNotNone(success_observation.confirmation.ack_id)
        self.assertFalse(failure_observation.confirmed)
        self.assertEqual(
            failure_observation.confirmation.error_code,
            "E_DEVICE_ALLOWED_FAILURE",
        )
        self.assertTrue(failure_observation.confirmation.allowed_failure)

        comparison = compare_run_reports([success_report, failure_report])
        self.assertTrue(comparison.same_address)
        self.assertTrue(comparison.layout_matches)
        self.assertEqual(comparison.address, 0x40)
        self.assertEqual(
            [row.status for row in comparison.rows],
            [OUTCOME_CONFIRMED, OUTCOME_FAILED],
        )
        table = comparison.render_table()
        self.assertIn("run-success", table)
        self.assertIn("run-failure", table)
        self.assertIn("0x40", table)

        json.dumps(success_report.to_dict(), ensure_ascii=False)
        json.dumps(failure_report.to_dict(), ensure_ascii=False)

    def test_failed_retries_remain_in_same_run_after_success(self) -> None:
        recorder = DiagnosticRecorder("run-retry-persists", self.layout)
        device = MemoryDevice(
            self.layout.address,
            SAME_VALUE,
            self.layout.size or 4,
            failure_policy=sequence_failure_policy(["E_BUSY", "E_BUSY", "E_BUSY"]),
        )
        result = execute_write(
            recorder,
            "retry-round",
            device,
            value=SAME_VALUE,
            width=self.layout.size or 4,
            retries=3,
        )
        report = recorder.report()
        round_report = report.round("retry-round")

        self.assertEqual(result.final_outcome, OUTCOME_CONFIRMED)
        self.assertEqual(len(round_report.attempts), 4)
        self.assertEqual(
            [observation.outcome for observation in round_report.attempts],
            [OUTCOME_FAILED, OUTCOME_FAILED, OUTCOME_FAILED, OUTCOME_CONFIRMED],
        )
        counts = round_report.counts
        self.assertEqual(counts.attempts, 4)
        self.assertEqual(counts.failed, 3)
        self.assertEqual(counts.confirmed, 1)
        self.assertEqual(counts.retries, 3)
        self.assertEqual(counts.failed_retries, 2)
        self.assertEqual(counts.successful_retries, 1)
        self.assertEqual(counts.recovered_write_chains, 1)

        failed_attempt_ids = [
            observation.attempt.attempt_id
            for observation in round_report.attempts
            if observation.outcome == OUTCOME_FAILED
        ]
        self.assertEqual(len(failed_attempt_ids), 3)
        self.assertEqual(len(set(failed_attempt_ids)), 3)

        journal = recorder.journal_bytes
        self.assertLessEqual(len(journal), DEFAULT_MAX_JOURNAL_BYTES)
        restored = report_from_journal(journal)
        self.assertEqual(
            restored.round("retry-round").counts.to_dict(),
            counts.to_dict(),
        )
        self.assertEqual(
            [item.outcome for item in restored.round("retry-round").attempts],
            [OUTCOME_FAILED, OUTCOME_FAILED, OUTCOME_FAILED, OUTCOME_CONFIRMED],
        )

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            journal_path, report_path = save_run_bundle(directory, recorder)
            self.assertTrue(journal_path.is_file())
            loaded = load_reports_from_directory(directory)[0]
            self.assertEqual(
                loaded.round("retry-round").counts.failed_retries, 2
            )
            self.assertEqual(
                loaded.round("retry-round").counts.confirmed, 1
            )

    def test_incomplete_observation_reports_values_without_inferring_attempt(self) -> None:
        memory_only = DiagnosticRecorder("run-memory-only", self.layout)
        memory_only.record_memory_read(
            "observed-round",
            address=self.layout.address,
            value=SAME_VALUE,
            width=self.layout.size or 4,
            phase="final",
        )
        report = memory_only.report()
        round_report = report.round("observed-round")

        self.assertFalse(report.observation_complete)
        self.assertEqual(report.status, OBSERVATION_PARTIAL)
        self.assertEqual(round_report.counts.attempts, 0)
        self.assertEqual(round_report.counts.memory_reads, 1)
        self.assertEqual(round_report.final_reading.value, SAME_VALUE)
        payload = report.to_dict()
        self.assertEqual(payload["rounds"]["observed-round"]["attempts"], [])

        open_attempt = DiagnosticRecorder("run-open-attempt", self.layout)
        attempt = open_attempt.record_attempt(
            "open-round",
            requested_value=SAME_VALUE,
            before=MemoryReading(self.layout.address, SAME_VALUE, 4),
        )
        report = open_attempt.report()
        round_report = report.round("open-round")
        observation = round_report.attempts[0]

        self.assertEqual(attempt.attempt_id, observation.attempt.attempt_id)
        self.assertIsNone(observation.confirmation)
        self.assertIsNone(observation.confirmed)
        self.assertEqual(observation.outcome, OUTCOME_UNCONFIRMED)
        self.assertEqual(round_report.counts.unconfirmed, 1)
        self.assertFalse(report.observation_complete)
        self.assertEqual(round_report.final_reading.value, SAME_VALUE)

    def test_journal_budget_is_honored(self) -> None:
        recorder = DiagnosticRecorder(
            "budget-run",
            self.layout,
            max_journal_bytes=1024,
        )
        for index in range(100):
            recorder.record_memory_read(
                "bulk-round",
                address=self.layout.address,
                value=index,
                phase="bulk",
            )
        journal = recorder.journal_bytes
        self.assertLessEqual(len(journal), 1024)
        self.assertTrue(recorder.truncated)
        self.assertGreater(recorder.dropped_records, 0)

        compact = CompactWriteAudit("compact-bulk", self.layout)
        device = MemoryDevice(self.layout.address, 0, 4)
        for _ in range(2000):
            execute_write(
                compact,
                "bulk-round",
                device,
                value=SAME_VALUE,
                width=4,
            )
        journal = compact.journal_bytes
        self.assertLessEqual(len(journal), DEFAULT_MAX_JOURNAL_BYTES)
        self.assertEqual(compact.report().counts.confirmed, 2000)

    def test_rounds_remain_independent_in_side_by_side_store(self) -> None:
        recorder = DiagnosticRecorder("multi-round-run", self.layout)
        completed_device = MemoryDevice(self.layout.address, SAME_VALUE, 4)
        failed_device = MemoryDevice(
            self.layout.address,
            SAME_VALUE,
            4,
            failure_policy=sequence_failure_policy(["E_ROUND_FAILURE"]),
        )
        execute_write(
            recorder,
            "round-completed",
            completed_device,
            value=SAME_VALUE,
            width=4,
        )
        execute_write(
            recorder,
            "round-failed",
            failed_device,
            value=SAME_VALUE,
            width=4,
        )

        report = recorder.report()
        self.assertEqual(
            report.round("round-completed").counts.confirmed, 1
        )
        self.assertEqual(report.round("round-completed").counts.failed, 0)
        self.assertEqual(report.round("round-failed").counts.failed, 1)
        self.assertEqual(report.round("round-failed").counts.confirmed, 0)
        self.assertEqual(report.counts.confirmed, 1)
        self.assertEqual(report.counts.failed, 1)

        comparison = compare_run_reports([report])
        self.assertEqual(
            {row.round_id: row.status for row in comparison.rows},
            {
                "round-completed": OUTCOME_CONFIRMED,
                "round-failed": OUTCOME_FAILED,
            },
        )

        with tempfile.TemporaryDirectory() as temporary:
            save_run_bundle(Path(temporary), recorder)
            loaded = load_reports_from_directory(temporary)[0]
            self.assertEqual(
                loaded.round("round-completed").counts.confirmed, 1
            )
            self.assertEqual(loaded.round("round-failed").counts.failed, 1)

    def test_cli_compare_reads_saved_round_reports(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            recorder = DiagnosticRecorder("cli-compare-run", self.layout)
            device = MemoryDevice(self.layout.address, SAME_VALUE, 4)
            execute_write(
                recorder,
                "cli-round",
                device,
                value=SAME_VALUE,
                width=4,
            )
            save_run_bundle(directory, recorder)

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exit_code = main(["compare", str(directory)])

            self.assertEqual(exit_code, 0)
            rendered = output.getvalue()
            self.assertIn("cli-compare-run", rendered)
            self.assertIn("cli-round", rendered)
            self.assertIn("0x40", rendered)
            self.assertIn(OUTCOME_CONFIRMED, rendered)

    def test_compact_replay_overhead_is_bounded_for_realistic_loop(self) -> None:
        iterations = 500
        work_units = 96
        repeats = 5

        def baseline() -> int:
            device = MemoryDevice(self.layout.address, SAME_VALUE, 4)
            checksum = 0
            for index in range(iterations):
                for work in range(work_units):
                    checksum = (checksum * 31 + index + work) & 0xFFFFFFFF
                device.read(self.layout.address, 4)
                device.write(self.layout.address, SAME_VALUE, 4)
                device.read(self.layout.address, 4)
            return checksum + device.write_count

        def instrumented() -> int:
            recorder = CompactWriteAudit("perf-run", self.layout)
            device = MemoryDevice(self.layout.address, SAME_VALUE, 4)
            checksum = 0
            for index in range(iterations):
                for work in range(work_units):
                    checksum = (checksum * 31 + index + work) & 0xFFFFFFFF
                execute_write(
                    recorder,
                    "perf-round",
                    device,
                    value=SAME_VALUE,
                    width=4,
                )
            return checksum + recorder.round_counts["perf-round"].confirmed

        ratios = []
        for _ in range(repeats):
            started = time.perf_counter()
            baseline_result = baseline()
            baseline_elapsed = time.perf_counter() - started

            started = time.perf_counter()
            instrumented_result = instrumented()
            instrumented_elapsed = time.perf_counter() - started
            ratios.append(instrumented_elapsed / baseline_elapsed)

        self.assertEqual(baseline_result, instrumented_result)
        ratio = statistics.median(ratios)
        self.assertLess(ratio, 2.0, f"instrumentation ratio was {ratio:.2f}x")


if __name__ == "__main__":
    unittest.main()
