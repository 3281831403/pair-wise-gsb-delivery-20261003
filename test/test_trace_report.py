from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from elftools.trace_report import (
    MAX_RUN_RECORD_BYTES,
    CallCandidate,
    ImageResolver,
    TraceRecorder,
    build_report,
    load_trace_file,
    load_trace_paths,
)

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_ELF = ROOT / "test" / "testfiles_for_unittests" / "sample_exe64.elf"
RISCV_SYMBOL_ELF = ROOT / "test" / "testfiles_for_unittests" / "simple_gcc.elf.riscv"


class TraceReportTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.tempdir = Path(self._tempdir.name)

    def tearDown(self) -> None:
        self._tempdir.cleanup()

    def _write_ordered_runs(self) -> tuple[Path, Path, list[CallCandidate]]:
        run_a = self.tempdir / "round-a.jsonl"
        with TraceRecorder(run_a, "round-a", image=SAMPLE_ELF) as recorder:
            self.assertTrue(
                recorder.record_call(
                    callee_address=0x4004EC,
                    return_address=0x4004F7,
                    return_value=42,
                    source_id="upstream_a",
                    timestamp_ns=100,
                )
            )
            self.assertTrue(
                recorder.record_call(
                    callee_address=0x4004EC,
                    return_address=0x40050C,
                    return_value=42,
                    source_id="upstream_b",
                    timestamp_ns=200,
                )
            )

        run_b = self.tempdir / "round-b.jsonl"
        with TraceRecorder(run_b, "round-b", image=SAMPLE_ELF) as recorder:
            self.assertTrue(
                recorder.record_call(
                    callee_address=0x4004EC,
                    return_address=0x40050C,
                    return_value=42,
                    source_id="upstream_b",
                    timestamp_ns=300,
                )
            )
            self.assertTrue(
                recorder.record_call(
                    callee_address=0x4004EC,
                    return_address=0x4004F7,
                    return_value=42,
                    source_id="upstream_a",
                    timestamp_ns=400,
                )
            )

        candidates = [
            CallCandidate(
                candidate_id="upstream_a",
                source_file="z.c",
                source_line=3,
                return_address=0x4004F7,
                caller_symbol="main",
                callee_symbol="shared_read",
            ),
            CallCandidate(
                candidate_id="upstream_b",
                source_file="z.c",
                source_line=4,
                return_address=0x40050C,
                caller_symbol="main",
                callee_symbol="shared_read",
            ),
        ]
        return run_a, run_b, candidates

    def test_recorder_enforces_one_mib_default(self) -> None:
        self.assertEqual(MAX_RUN_RECORD_BYTES, 1024 * 1024)
        path = self.tempdir / "default-limit.jsonl"
        with TraceRecorder(path, "default-limit") as recorder:
            for _ in range(100):
                recorder.record_call(callee_address=0x1000, return_address=0x1010)
        self.assertLessEqual(path.stat().st_size, MAX_RUN_RECORD_BYTES)

    def test_recorder_small_budget_marks_truncation_without_exceeding(self) -> None:
        path = self.tempdir / "bounded.jsonl"
        with TraceRecorder(path, "bounded", max_bytes=512) as recorder:
            for index in range(10):
                recorder.record_call(
                    callee_address=0x4004EC,
                    return_address=0x4004F7 + index,
                    return_value=42,
                    source_id=f"site-{index}",
                )
            self.assertTrue(recorder.limit_reached)
            self.assertGreaterEqual(recorder.dropped_count, 1)

        self.assertLessEqual(path.stat().st_size, 512)
        run = load_trace_file(path, max_bytes=512)
        self.assertTrue(run.limit_reached)
        self.assertFalse(run.evidence_complete)
        self.assertGreaterEqual(len(run.calls), 1)
        self.assertTrue(any(issue.code == "record_limit_marker" for issue in run.issues))

    def test_multi_run_reports_keep_identity_order_and_duplicate_occurrences(
        self,
    ) -> None:
        run_a_path, run_b_path, candidates = self._write_ordered_runs()
        runs = load_trace_paths([run_a_path, run_b_path])
        self.assertEqual([run.run_id for run in runs], ["round-a", "round-b"])

        with ImageResolver(SAMPLE_ELF) as resolver:
            report = build_report(runs, resolver=resolver, candidates=candidates)

        self.assertEqual(report.image, str(SAMPLE_ELF))
        self.assertEqual([run["run_id"] for run in report.runs], ["round-a", "round-b"])
        self.assertEqual(report.runs[0]["proven_order"], ["upstream_a", "upstream_b"])
        self.assertEqual(report.runs[1]["proven_order"], ["upstream_b", "upstream_a"])
        self.assertEqual(report.runs[0]["call_count"], 2)
        self.assertEqual(report.runs[1]["call_count"], 2)

        first_run_calls = report.runs[0]["calls"]
        self.assertEqual(first_run_calls[0]["return_location"]["precision"], "source-line")
        self.assertEqual(first_run_calls[0]["return_location"]["source_file"], "z.c")
        self.assertEqual(first_run_calls[0]["return_location"]["source_line"], 3)
        self.assertEqual(first_run_calls[1]["return_location"]["source_line"], 4)
        for call in (*report.runs[0]["calls"], *report.runs[1]["calls"]):
            self.assertEqual(call["attribution"]["status"], "confirmed")

        for run_report in report.runs:
            group = run_report["payload_groups"][0]
            self.assertEqual(group["callee_address"], "0x4004ec")
            self.assertEqual(group["return_value"], 42)
            self.assertEqual(group["occurrence_count"], 2)
            self.assertEqual(group["occurrence_orders"], [1, 2])

        for candidate in report.candidates:
            self.assertTrue(candidate["observed"])
            self.assertEqual(len(candidate["confirmed_matches"]), 2)

        comparison = report.cross_run["pairwise_order_comparisons"][0]
        self.assertEqual(comparison["relation"], "different-order")
        self.assertEqual(comparison["run_ids"], ["round-a", "round-b"])

        serialized = report.to_json()
        decoded = json.loads(serialized)
        self.assertEqual(sum(run["call_count"] for run in decoded["runs"]), 4)
        text = render_text_safe(report)
        self.assertIn("round-a", text)
        self.assertIn("round-b", text)
        self.assertIn("->", text)
        self.assertIn("相同被调地址/返回值不去重", text)

    def test_address_only_records_are_resolved_by_static_candidates(self) -> None:
        path = self.tempdir / "no-source.jsonl"
        with TraceRecorder(path, "no-source") as recorder:
            recorder.record_call(
                callee_address=0x4004EC,
                return_address=0x4004F7,
                return_value=42,
            )
            recorder.record_call(
                callee_address=0x4004EC,
                return_address=0x40050C,
                return_value=42,
            )

        candidates = [
            CallCandidate("site-a", source_file="z.c", source_line=3,
                          return_address=0x4004F7),
            CallCandidate("site-b", source_file="z.c", source_line=4,
                          return_address=0x40050C),
        ]
        run = load_trace_file(path)
        with ImageResolver(SAMPLE_ELF) as resolver:
            report = build_report([run], resolver=resolver, candidates=candidates)

        self.assertEqual(report.runs[0]["proven_order"], ["site-a", "site-b"])
        self.assertEqual(
            report.runs[0]["calls"][0]["attribution"]["evidence"],
            "exact-return-address",
        )
        self.assertEqual(report.candidates[0]["confirmed_matches"][0]["order"], 1)

    def test_missing_line_info_is_symbol_precision_only(self) -> None:
        with ImageResolver(RISCV_SYMBOL_ELF) as resolver:
            location = resolver.resolve(0x101A0)

        self.assertEqual(location.precision, "symbol")
        self.assertEqual(location.symbol, "main")
        self.assertEqual(location.symbol_address, 0x1019C)
        self.assertEqual(location.symbol_offset, 4)
        self.assertIsNone(location.source_line)
        self.assertTrue(any("符号级精度" in note for note in location.notes))

        path = self.tempdir / "symbol-only.jsonl"
        with TraceRecorder(path, "symbol-only") as recorder:
            recorder.record_call(
                callee_address=0x1019C,
                return_address=0x101A0,
                return_value=7,
            )
        candidates = [
            CallCandidate("candidate-one", source_file="measurement.c", source_line=12),
            CallCandidate("candidate-two", source_file="measurement.c", source_line=18),
        ]
        run = load_trace_file(path)
        with ImageResolver(RISCV_SYMBOL_ELF) as resolver:
            report = build_report([run], resolver=resolver, candidates=candidates)

        call = report.runs[0]["calls"][0]
        self.assertEqual(call["return_location"]["precision"], "symbol")
        self.assertEqual(call["attribution"]["status"], "unproven")
        self.assertEqual([candidate["observed"] for candidate in report.candidates],
                         [False, False])
        text = render_text_safe(report)
        self.assertIn("未被本轮记录证实", text)
        self.assertIn("不能据此声称某个候选点必然发生", text)

    def test_multiple_matching_candidates_are_ambiguous_not_both_confirmed(self) -> None:
        path = self.tempdir / "ambiguous.jsonl"
        with TraceRecorder(path, "ambiguous") as recorder:
            recorder.record_call(
                callee_address=0x4004EC,
                return_address=0x4004F7,
                return_value=42,
            )
        candidates = [
            CallCandidate("candidate-x", return_address=0x4004F7),
            CallCandidate("candidate-y", return_address=0x4004F7),
        ]
        run = load_trace_file(path)
        with ImageResolver(SAMPLE_ELF) as resolver:
            report = build_report([run], resolver=resolver, candidates=candidates)

        attribution = report.runs[0]["calls"][0]["attribution"]
        self.assertEqual(attribution["status"], "ambiguous")
        self.assertEqual(attribution["candidate_ids"], ["candidate-x", "candidate-y"])
        for candidate in report.candidates:
            self.assertFalse(candidate["observed"])
            self.assertEqual(len(candidate["ambiguous_matches"]), 1)
        self.assertEqual(report.runs[0]["evidence_complete"], True)
        self.assertTrue(any("只能给出候选集合" in warning for warning in report.warnings))

    def test_malformed_line_does_not_fill_from_other_run(self) -> None:
        incomplete = self.tempdir / "incomplete.jsonl"
        with incomplete.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "run", "run_id": "incomplete"}) + "\n")
            stream.write(
                json.dumps(
                    {
                        "type": "call",
                        "run_id": "incomplete",
                        "sequence": 1,
                        "callee_address": 0x1000,
                        "return_address": 0x1010,
                        "return_value": 1,
                    }
                )
                + "\n"
            )
            stream.write("{not valid json}\n")

        complete = self.tempdir / "complete.jsonl"
        with TraceRecorder(complete, "complete") as recorder:
            recorder.record_call(
                callee_address=0x2000,
                return_address=0x2010,
                return_value=2,
                source_id="other-run-site",
            )

        runs = load_trace_paths([incomplete, complete])
        report = build_report(runs)
        by_id = {run["run_id"]: run for run in report.runs}
        self.assertFalse(by_id["incomplete"]["evidence_complete"])
        self.assertEqual(by_id["incomplete"]["call_count"], 1)
        self.assertEqual(
            by_id["incomplete"]["calls"][0]["return_address"], "0x1010"
        )
        self.assertEqual(by_id["complete"]["call_count"], 1)
        self.assertEqual(
            by_id["complete"]["calls"][0]["source_id"], "other-run-site"
        )

    def test_cli_report_and_query(self) -> None:
        record_path, _, candidates = self._write_ordered_runs()
        candidates_path = self.tempdir / "candidates.json"
        candidates_path.write_text(
            json.dumps(
                {
                    "candidates": [
                        {
                            "candidate_id": "upstream_a",
                            "source_file": "z.c",
                            "source_line": 3,
                            "return_address": "0x4004f7",
                        },
                        {
                            "candidate_id": "upstream_b",
                            "source_file": "z.c",
                            "source_line": 4,
                            "return_address": "0x40050c",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        cli = ROOT / "scripts" / "trace_report.py"

        report_proc = subprocess.run(
            [
                sys.executable,
                str(cli),
                "report",
                str(record_path),
                "--elf",
                str(SAMPLE_ELF),
                "--candidates",
                str(candidates_path),
                "--format",
                "json",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(report_proc.returncode, 0, report_proc.stderr)
        cli_report = json.loads(report_proc.stdout)
        self.assertEqual(cli_report["runs"][0]["proven_order"],
                         ["upstream_a", "upstream_b"])

        query_proc = subprocess.run(
            [
                sys.executable,
                str(cli),
                "query",
                "0x4004f7",
                "--elf",
                str(SAMPLE_ELF),
                "--format",
                "json",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(query_proc.returncode, 0, query_proc.stderr)
        location = json.loads(query_proc.stdout)
        self.assertEqual(location["precision"], "source-line")
        self.assertEqual(location["source_line"], 3)


def render_text_safe(report: object) -> str:
    from elftools.trace_report import render_text

    return render_text(report)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
