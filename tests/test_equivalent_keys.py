import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alectryon.equivalent_keys import (
    CATEGORY_ONLY,
    COUNTEREXAMPLE,
    INSUFFICIENT_EVIDENCE,
    UNSATISFIABLE_PREMISES,
    VALUE_PRESERVED,
    build_benchmark_material,
    process_material,
    render_json,
    run_benchmark,
)

FIXTURE = ROOT / "recipes" / "equivalent_keys" / "course_material.json"
COQ_SOURCE = ROOT / "recipes" / "equivalent_keys" / "EquivalentKeys.v"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def by_id(report):
    return {item["id"]: item for item in report["results"]}


class EquivalentKeysReportTests(unittest.TestCase):
    def test_fixture_separates_category_value_unknown_and_unsatisfiable(self):
        report = process_material(load_fixture())
        results = by_id(report)

        self.assertEqual(
            [item["id"] for item in report["results"]],
            [item["id"] for item in load_fixture()["declarations"]],
        )

        category_pair = results["pair-4-6-category"]
        self.assertEqual(category_pair["status"], CATEGORY_ONLY)
        self.assertEqual(category_pair["label_zh"], "只保住类别")
        propositions = {item["kind"]: item for item in category_pair["propositions"]}
        self.assertIs(propositions["same_category"]["verdict"], True)
        self.assertIs(propositions["same_value"]["verdict"], False)
        self.assertEqual(
            category_pair["accepted_conclusion"]["kind"], "same_category"
        )

        self.assertEqual(results["pair-4-6-value"]["status"], COUNTEREXAMPLE)
        self.assertEqual(
            results["candidate-category-to-value-4-6"]["status"], COUNTEREXAMPLE
        )
        self.assertEqual(
            results["candidate-category-to-value-4-7"]["status"],
            UNSATISFIABLE_PREMISES,
        )
        self.assertNotEqual(
            results["candidate-category-to-value-4-6"]["status"],
            results["candidate-category-to-value-4-7"]["status"],
        )
        self.assertEqual(
            results["candidate-exact-4-4"]["status"], VALUE_PRESERVED
        )
        self.assertEqual(
            results["underconstrained-item"]["status"], INSUFFICIENT_EVIDENCE
        )
        self.assertEqual(results["underconstrained-item"]["label_zh"], "证据不足")

        main_filter = results["filter-even-4-6-versus-4-8"]
        comparison = main_filter["evidence"]["comparison"]
        self.assertEqual(main_filter["status"], CATEGORY_ONLY)
        self.assertEqual(comparison["before_filtered"], [4, 6, 6])
        self.assertEqual(comparison["after_filtered"], [4, 8, 8])
        self.assertEqual(comparison["count_before"], 3)
        self.assertEqual(comparison["count_after"], 3)
        self.assertTrue(comparison["category_signature_preserved"])
        self.assertFalse(comparison["output_values_equal"])

        unretained = results["filter-unretained-odd-change"]
        unretained_comparison = unretained["evidence"]["comparison"]
        self.assertEqual(unretained["status"], VALUE_PRESERVED)
        self.assertEqual(
            unretained_comparison["before_filtered"],
            unretained_comparison["after_filtered"],
            [4, 6, 6],
        )
        self.assertTrue(unretained_comparison["output_values_equal"])
        self.assertFalse(unretained_comparison["source_values_equal"])

        self.assertEqual(
            results["filter-zero-duplicates"]["status"], VALUE_PRESERVED
        )

        mod3_four_six = results["mod3-4-6-category"]
        mod3_three_six = results["mod3-3-6-category"]
        self.assertEqual(mod3_four_six["status"], COUNTEREXAMPLE)
        self.assertEqual(mod3_three_six["status"], CATEGORY_ONLY)

        counts = report["summary"]["status_counts"]
        self.assertEqual(counts[CATEGORY_ONLY], 3)
        self.assertEqual(counts[VALUE_PRESERVED], 3)
        self.assertEqual(counts[COUNTEREXAMPLE], 3)
        self.assertEqual(counts[UNSATISFIABLE_PREMISES], 1)
        self.assertEqual(counts[INSUFFICIENT_EVIDENCE], 1)

    def test_course_entry_handoff_preserves_old_segment_namespace(self):
        first_material = {
            "course_id": "course-a",
            "rules": {
                "parity-same": {
                    "rule_id": "parity-same",
                    "kind": "declarative",
                    "classes": [
                        {"name": "same_class", "match": {"parity": "even"}}
                    ],
                    "default_category": "other",
                }
            },
            "segments": [
                {
                    "id": "math-page",
                    "rule": "parity-same",
                    "filter_category": "same_class",
                }
            ],
            "declarations": [
                {
                    "id": "old-category-4-6",
                    "segment_id": "math-page",
                    "kind": "pair",
                    "left": 4,
                    "right": 6,
                    "claim": "category",
                },
                {
                    "id": "old-value-4-4",
                    "segment_id": "math-page",
                    "kind": "pair",
                    "left": 4,
                    "right": 4,
                    "claim": "value",
                },
            ],
        }
        first_report = process_material(first_material)
        entry = first_report["course_entry"]
        self.assertEqual(entry["conclusion_count"], 2)
        old_category = next(
            item
            for item in entry["conclusions"]
            if item["declaration_id"] == "old-category-4-6"
        )

        second_material = {
            "course_id": "course-b",
            "rules": {
                "mod3-same": {
                    "rule_id": "mod3-same",
                    "kind": "declarative",
                    "classes": [
                        {
                            "name": "same_class",
                            "match": {"modulo": {"divisor": 3, "remainder": 0}},
                        }
                    ],
                    "default_category": "other",
                }
            },
            "segments": [
                {
                    "id": "mod3-page",
                    "rule": "mod3-same",
                    "filter_category": "same_class",
                }
            ],
            "declarations": [
                {
                    "id": "new-mod3-4-6",
                    "segment_id": "mod3-page",
                    "kind": "pair",
                    "left": 4,
                    "right": 6,
                    "claim": "category",
                },
                {
                    "id": "new-mod3-3-6",
                    "segment_id": "mod3-page",
                    "kind": "pair",
                    "left": 3,
                    "right": 6,
                    "claim": "category",
                },
            ],
        }
        second_report = process_material(second_material, course_entry=entry)
        second_results = by_id(second_report)
        self.assertEqual(second_results["new-mod3-4-6"]["status"], COUNTEREXAMPLE)
        self.assertEqual(second_results["new-mod3-3-6"]["status"], CATEGORY_ONLY)

        exported = second_report["course_entry"]
        exported_by_id = {item["conclusion_id"]: item for item in exported["conclusions"]}
        self.assertIn(old_category["conclusion_id"], exported_by_id)
        preserved = exported_by_id[old_category["conclusion_id"]]
        self.assertEqual(preserved["rule_fingerprint"], old_category["rule_fingerprint"])
        self.assertEqual(
            preserved["segment_namespace"], old_category["segment_namespace"]
        )
        self.assertEqual(preserved["segment_id"], "math-page")
        self.assertEqual(preserved["raw_values"], {"left": 4, "right": 6})
        self.assertEqual(exported["conclusion_count"], 3)

    def test_failed_item_does_not_block_later_ordered_conclusions(self):
        material = {
            "course_id": "isolation",
            "rules": {"parity": {"rule_id": "parity", "kind": "parity"}},
            "segments": [{"id": "parity", "rule": "parity"}],
            "declarations": [
                {
                    "id": "before",
                    "segment_id": "parity",
                    "kind": "pair",
                    "left": 4,
                    "right": 6,
                    "claim": "category",
                },
                {
                    "id": "malformed-candidate",
                    "segment_id": "parity",
                    "kind": "candidate",
                    "premises": "not-a-list",
                    "conclusion": {"kind": "same_value", "left": 1, "right": 2},
                },
                {
                    "id": "after",
                    "segment_id": "parity",
                    "kind": "pair",
                    "left": 4,
                    "right": 4,
                    "claim": "value",
                },
            ],
        }
        report = process_material(material)
        results = report["results"]
        self.assertEqual([item["id"] for item in results], ["before", "malformed-candidate", "after"])
        self.assertEqual(results[0]["status"], CATEGORY_ONLY)
        self.assertEqual(results[1]["status"], "invalid_declaration")
        self.assertIn("error", results[1])
        self.assertEqual(results[2]["status"], VALUE_PRESERVED)
        self.assertIsNotNone(results[2]["accepted_conclusion"])

    def test_hundred_short_declarations_meet_resource_limits(self):
        benchmark = run_benchmark(100)
        self.assertTrue(benchmark["ok"], benchmark)
        self.assertLess(benchmark["elapsed_seconds"], 12.0)
        self.assertLessEqual(benchmark["evidence_bytes"], 16 * 1024 * 1024)

        report = process_material(build_benchmark_material(100))
        payload = render_json(report).encode("utf-8")
        self.assertEqual(report["summary"]["declaration_count"], 100)
        self.assertLessEqual(len(payload), 16 * 1024 * 1024)

    def test_cli_processes_fixture_and_exports_entry(self):
        report_path = ROOT / "tests" / ".equivalent-keys-report.json"
        entry_path = ROOT / "tests" / ".equivalent-keys-entry.json"
        try:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "alectryon.equivalent_keys",
                    str(FIXTURE),
                    "--output",
                    str(report_path),
                    "--entry-output",
                    str(entry_path),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            entry = json.loads(entry_path.read_text(encoding="utf-8"))
            self.assertEqual(report["declaration_count"], 11)
            self.assertGreaterEqual(entry["conclusion_count"], 6)
        finally:
            report_path.unlink(missing_ok=True)
            entry_path.unlink(missing_ok=True)

    @unittest.skipUnless(shutil.which("coqc") is not None, "coqc is required")
    def test_coq_exercise_compiles_in_clean_session(self):
        coqc = shutil.which("coqc")
        completed = subprocess.run(
            [coqc, "-color", "no", "-quiet", "-q", str(COQ_SOURCE)],
            cwd=str(COQ_SOURCE.parent),
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stdout[-4000:] + completed.stderr[-4000:],
        )
        for generated in (
            COQ_SOURCE.with_name(".EquivalentKeys.aux"),
            COQ_SOURCE.with_name("EquivalentKeys.glob"),
            COQ_SOURCE.with_name("EquivalentKeys.vo"),
            COQ_SOURCE.with_name("EquivalentKeys.vok"),
            COQ_SOURCE.with_name("EquivalentKeys.vos"),
        ):
            generated.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
