from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path

import pytest

from uint8_sampling.cases import generate_case_plan
from uint8_sampling.lean_certificate import (
    CANONICAL_LEAN_PATH,
    verify_generic_with_pantograph,
)
from uint8_sampling.model import (
    ARCHIVE_LIMIT_BYTES,
    MODULUS,
    Region,
    exhaustive_model_check,
    observe,
)
from uint8_sampling.runner import _process_candidate, run_batch


def test_prompt_examples_keep_natural_and_device_meanings() -> None:
    ordinary = observe(7, 10)
    assert ordinary.reading == 17
    assert ordinary.total == 17
    assert ordinary.carry is False
    assert ordinary.region is Region.ORDINARY_SMALL

    wrapped = observe(250, 10)
    assert wrapped.reading == 4
    assert wrapped.reading_hex == "0x04"
    assert wrapped.total == 260
    assert wrapped.carry is True
    assert wrapped.region is Region.ROLLOVER


def test_reading_four_has_two_distinct_provenance_states() -> None:
    raw_four = observe(4, 0)
    wrapped_four = observe(250, 10)
    assert raw_four.reading == wrapped_four.reading == 4
    assert (raw_four.carry, raw_four.total, raw_four.region) == (
        False,
        4,
        Region.ORDINARY_SMALL,
    )
    assert (wrapped_four.carry, wrapped_four.total, wrapped_four.region) == (
        True,
        260,
        Region.ROLLOVER,
    )
    assert raw_four != wrapped_four


def test_three_regions_are_disjoint_for_all_pairs() -> None:
    anchors = {
        Region.ORDINARY_SMALL: [(7, 10), (4, 0), (0, 0)],
        Region.MAX_REPRESENTABLE: [(245, 10), (255, 0)],
        Region.ROLLOVER: [(246, 10), (250, 10), (255, 255)],
    }
    for expected_region, pairs in anchors.items():
        for a, b in pairs:
            assert observe(a, b).region is expected_region

    counts = {region: 0 for region in Region}
    for a in range(MODULUS):
        for b in range(MODULUS):
            counts[observe(a, b).region] += 1
    assert counts[Region.MAX_REPRESENTABLE] == 256
    assert counts[Region.ROLLOVER] == 256 * 255 // 2
    assert counts[Region.ORDINARY_SMALL] == 256 * 256 - counts[Region.ROLLOVER] - 256


def test_default_plan_is_160_consecutive_window_with_anchors() -> None:
    plan = generate_case_plan()
    assert len(plan) == 160
    assert [case.sequence for case in plan] == list(range(160))
    assert len({case.case_id for case in plan}) == 160
    assert [(case.a, case.b) for case in plan] == [
        ((245 + index) % MODULUS, 10) for index in range(160)
    ]
    by_id = {case.case_id: case for case in plan}
    assert by_id["case-001"].a == 245
    assert by_id["case-002"].a == 246
    assert by_id["case-006"].a == 250
    assert by_id["case-019"].a == 7


def test_exhaustive_oracle_identifies_ambiguous_readings() -> None:
    result = exhaustive_model_check()
    assert result["status"] == "verified"
    assert result["ordered_pairs"] == 65_536
    assert result["ambiguous_reading_count"] == 255
    assert result["ambiguous_readings"] == list(range(255))
    assert result["max_representable_reading_carry_values"] == [False]
    assert result["same_reading_state_map"]["4"] == {
        "no_carry_total": 4,
        "carry_total": 260,
        "carry_possible": True,
    }
    assert result["same_reading_state_map"]["255"]["carry_total"] is None


def test_candidate_failure_does_not_lose_other_results(tmp_path: Path) -> None:
    results_path = tmp_path / "results.jsonl"
    record_dir = tmp_path / "records"
    failed = _process_candidate(
        identifier_key="case_id",
        identifier="case-invalid",
        sequence=0,
        a=300,
        b=10,
        extra={"group": "negative-test", "description": "invalid byte"},
        results_path=results_path,
        record_dir=record_dir,
    )
    good = _process_candidate(
        identifier_key="case_id",
        identifier="case-good",
        sequence=1,
        a=7,
        b=10,
        extra={"group": "negative-test", "description": "prompt example"},
        results_path=results_path,
        record_dir=record_dir,
    )
    assert failed["status"] == "failed"
    assert failed["error"]["type"] == "Uint8DomainError"
    assert good["status"] == "verified"
    lines = results_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["case_id"] == "case-invalid"
    assert json.loads(lines[1])["case_id"] == "case-good"
    assert (record_dir / "case-invalid.json").is_file()
    assert (record_dir / "case-good.json").is_file()


def test_full_batch_report_lean_certificate_and_archive(tmp_path: Path) -> None:
    output = tmp_path / "uint8-report"
    started = time.perf_counter()
    report = run_batch(output_dir=output, case_count=160)
    wall_seconds = time.perf_counter() - started
    assert wall_seconds < 12.0

    assert report["summary"]["overall_status"] == "verified"
    assert report["summary"]["total"] == 160
    assert report["summary"]["verified"] == 160
    assert report["summary"]["failed"] == 0
    assert report["summary"]["within_time_budget"] is True
    assert report["proof"]["lean"]["status"] == "verified"
    assert report["proof"]["lean"]["error_count"] == 0
    assert report["proof"]["lean"]["returncode"] == 0

    assert len(report["cases"]) == 160
    assert all(record["status"] == "verified" for record in report["cases"])
    assert all(group["distinguishable"] for group in report["dual_provenance_groups"])
    reading_four = next(
        group
        for group in report["dual_provenance_groups"]
        if group["group_id"] == "reading-4-prompt-ambiguity"
    )
    assert reading_four["carry_values"] == [False, True]
    assert reading_four["total_values"] == [4, 260]

    results_lines = (output / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(results_lines) == 160
    assert (output / "report.json").is_file()
    assert (output / "report.md").is_file()
    assert (output / "dual-provenance.json").is_file()
    assert (output / "cases.csv").is_file()
    assert (output / "lean" / "Certificate.lean").is_file()

    archive_path = output / "evidence.zip"
    assert archive_path.is_file()
    assert archive_path.stat().st_size <= ARCHIVE_LIMIT_BYTES
    assert report["artifacts"]["archive"]["within_limit"] is True
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert "report.json" in names
        assert "report.md" in names
        assert "dual-provenance.json" in names
        assert "cases.csv" in names
        assert "results.jsonl" in names
        assert "lean/Certificate.lean" in names
        assert "source/Uint8SamplingWrap.lean" in names
        case_members = [
            name
            for name in names
            if name.startswith("case-records/") and name.endswith(".json")
        ]
        witness_members = [
            name
            for name in names
            if name.startswith("witness-records/") and name.endswith(".json")
        ]
        assert len(case_members) == 160
        assert len(witness_members) == 8

    dual_report = json.loads(
        (output / "dual-provenance.json").read_text(encoding="utf-8")
    )
    assert len(dual_report["groups"]) == 5
    assert all(group["distinguishable"] for group in dual_report["groups"])


def test_parameter_change_uses_new_fingerprint_and_results(tmp_path: Path) -> None:
    output = tmp_path / "same-output"
    first = run_batch(output_dir=output, case_count=160)
    second = run_batch(
        output_dir=output,
        case_count=8,
        run_lean=False,
    )
    assert first["fingerprint"] != second["fingerprint"]
    assert second["summary"]["total"] == 8
    assert len(second["cases"]) == 8
    lines = (output / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 8
    assert json.loads(lines[0])["case_id"] == "case-001"
    assert json.loads(lines[-1])["case_id"] == "case-008"


@pytest.mark.skipif(
    not CANONICAL_LEAN_PATH.is_file(),
    reason="Lean certificate source is absent",
)
def test_canonical_lean_source_has_no_sorry() -> None:
    source = CANONICAL_LEAN_PATH.read_text(encoding="utf-8").lower()
    assert "sorry" not in source


def test_pantograph_generic_uint8_theorem_is_accepted() -> None:
    result = verify_generic_with_pantograph(timeout=30)
    assert result["status"] == "verified"
    assert "UInt8.toNat_add" in result["root_excerpt"]
