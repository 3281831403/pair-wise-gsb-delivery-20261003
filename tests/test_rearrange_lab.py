"""Contract tests for the multiplicity-aware rearrangement lab."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from rearrange_lab import EVIDENCE_LIMIT_BYTES
from rearrange_lab.archive import build_evidence_archive
from rearrange_lab.batch import run_batch
from rearrange_lab.dataset import build_dataset, duplicate_bearing, namespace_for
from rearrange_lab.lean_bridge import REPO_ROOT, PantographVerifier, compile_lean_file
from rearrange_lab.lean_source import render_batch_lean
from rearrange_lab.oracle import (
    diagnose_set_only,
    evaluate,
)


def test_dataset_is_exactly_200_deterministic_duplicate_groups():
    groups = build_dataset(200)
    assert len(groups) == 200
    assert [group.group_id for group in groups] == [
        f"G{index:04d}" for index in range(1, 201)
    ]
    assert all(duplicate_bearing(group) for group in groups)
    assert all(group.probes for group in groups)
    assert build_dataset(200) == groups

    verdicts = {group.group_id: evaluate(group) for group in groups}
    normal = sum(1 for verdict in verdicts.values() if verdict.status == "accepted")
    rejected = 200 - normal
    assert (normal, rejected) == (100, 100)

    families = {group.family for group in groups}
    assert {
        "demo_two_five_drop_duplicate",
        "name_collision_beta",
        "name_collision_alpha",
        "target_missing_everywhere",
        "multiplicity_mismatch_same_set",
        "value_set_mismatch",
        "target_absent",
    }.issubset(families)


def test_headline_two_five_cases_match_expected_verdicts():
    groups = {group.group_id: group for group in build_dataset(8)}
    g0001 = evaluate(groups["G0001"])
    g0002 = evaluate(groups["G0002"])
    g0006 = evaluate(groups["G0006"])

    assert g0001.status == "rejected"
    assert g0001.kind == "multiplicity_mismatch_same_set"
    five = next(point for point in g0001.points if point.value == 5)
    assert (five.count_a, five.count_b) == (1, 2)

    assert g0002.status == "accepted"
    assert g0002.kind == "permutation"

    assert g0006.status == "accepted"
    assert all(point.count_a == 0 and point.count_b == 0 for point in g0006.points)
    assert {point.value for point in g0006.points} == {2, 5, 99}


def test_name_collision_groups_keep_distinct_identities():
    groups = {group.group_id: group for group in build_dataset(8)}
    assert groups["G0001"].a == groups["G0004"].a == (2, 5)
    assert groups["G0001"].b == groups["G0004"].b == (2, 5, 5)
    assert namespace_for(groups["G0001"]) == "Group_0001"
    assert namespace_for(groups["G0004"]) == "Group_0004"
    assert namespace_for(groups["G0002"]) == "Group_0002"
    assert namespace_for(groups["G0005"]) == "Group_0005"


def test_set_only_diagnosis_is_incomplete_for_equal_sets():
    incomplete = diagnose_set_only({2, 5}, {2, 5})
    assert incomplete.status == "incomplete"
    assert incomplete.code == "SET_ONLY_EQUAL_INSUFFICIENT"
    assert incomplete.witness is not None
    assert incomplete.required_information

    rejected = diagnose_set_only({2, 5}, {2, 3})
    assert rejected.status == "rejected"
    assert rejected.code == "SET_MISMATCH_SUFFICIENT"


def test_rendered_lean_is_namespaced_and_compiles(tmp_path: Path):
    groups = build_dataset(8)
    verdicts = {group.group_id: evaluate(group) for group in groups}
    source = render_batch_lean(groups, verdicts)

    assert source.count("def left : List Nat") == 8
    assert source.count("def right : List Nat") == 8
    assert "namespace Group_0001" in source
    assert "namespace Group_0008" in source
    assert "theorem sample_points_consumer" in source
    assert "theorem arbitrary_target_contract" in source
    assert "List.perm_iff_count" in source

    batch_file = tmp_path / "Batch8.lean"
    batch_file.write_text(source, encoding="utf-8")
    ok, output = compile_lean_file(batch_file)
    assert ok, output[-4000:]

    guarantee = REPO_ROOT / "lean" / "RearrangeGuarantee.lean"
    ok, output = compile_lean_file(guarantee)
    assert ok, output[-4000:]


def test_pantograph_live_curated_checks_and_frontend():
    groups = build_dataset(8)
    verdicts = {group.group_id: evaluate(group) for group in groups}
    verifier = PantographVerifier(timeout=120)
    try:
        for index, group in enumerate(groups):
            proof = verifier.verify_group(
                group, verdicts[group.group_id],
                root_check=(index < 8), verify_points=True,
            )
            assert proof.arrangement_verified
            assert len(proof.points) == len(group.probes)
        report = verifier.process_source(render_batch_lean(groups, verdicts))
        assert report.error_count == 0
        assert report.unit_count > 50
    finally:
        verifier.close()


def test_batch_contract_timing_counts_and_archive(tmp_path: Path):
    output = tmp_path / "batch"
    summary = run_batch(output_dir=output, size=40)

    counts = summary["counts"]
    assert counts["normal"] + counts["rejected"] == 40
    assert counts["failures"] == 0
    assert summary["within_time_limit"] is True
    assert summary["timing_s"]["total_s"] < 12.0

    registry = json.loads((output / "verified_relations.json").read_text(encoding="utf-8"))
    assert len(registry["relations"]) == 40
    jsonl_lines = [
        line for line in (output / "batch_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(jsonl_lines) == 40

    archive = output / "evidence.zip"
    assert archive.is_file()
    assert archive.stat().st_size <= EVIDENCE_LIMIT_BYTES
    with zipfile.ZipFile(archive) as zipped:
        names = set(zipped.namelist())
    assert any(name.endswith("GeneratedBatch.lean") for name in names)
    assert any(name.endswith("verified_relations.json") for name in names)

    manifest = build_evidence_archive(output)
    assert manifest["within_limit"]


def test_failed_instance_is_isolated_and_usable_in_new_session(tmp_path: Path):
    output = tmp_path / "fault"
    summary = run_batch(
        output_dir=output, size=24, inject_fail="G0002",
    )
    assert summary["counts"]["failures"] == 1
    assert summary["counts"]["verified_relations"] == 23

    registry = json.loads((output / "verified_relations.json").read_text(encoding="utf-8"))
    assert all(record["group_id"] != "G0002" for record in registry["relations"])
    assert any(failure["group_id"] == "G0002" for failure in registry["failures"])

    consumer_report = output / "consumer.json"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "run_rearrange_consumer.py"),
            "--registry", str(output / "verified_relations.json"),
            "--targets", "2,5,99",
            "--out", str(consumer_report),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        env=env,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(consumer_report.read_text(encoding="utf-8"))
    assert report["all_verified"] is True
    assert report["check_total"] == 33
    assert all(check["group_id"] != "G0002" for check in report["checks"])
    collision = [
        check for check in report["checks"]
        if check["group_id"] == "G0005" and check["target"] == 99
    ]
    assert len(collision) == 1 and collision[0]["verified"] is True
