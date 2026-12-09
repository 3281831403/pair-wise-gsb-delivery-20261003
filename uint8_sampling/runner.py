"""End-to-end deterministic batch verification runner."""

from __future__ import annotations

import csv
import platform
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .cases import canonical_witnesses, generate_case_plan
from .lean_certificate import (
    CANONICAL_LEAN_PATH,
    render_certificate,
    run_lean_certificate,
    verify_generic_with_pantograph,
)
from .markdown_report import render_markdown
from .model import (
    ARCHIVE_LIMIT_BYTES,
    CASE_COUNT,
    SCHEMA_VERSION,
    TIME_BUDGET_SECONDS,
    Region,
    exhaustive_model_check,
    observe,
    verify_observation_invariants,
)
from .report import build_dual_provenance_groups, create_evidence_archive
from .storage import (
    append_jsonl,
    atomic_write_json,
    atomic_write_text,
    canonical_json,
    sha256_file,
    sha256_text,
)


def _record_hash(record: dict[str, Any]) -> str:
    without_hash = {
        key: value for key, value in record.items() if key != "record_sha256"
    }
    return sha256_text(canonical_json(without_hash))


def _process_candidate(
    *,
    identifier_key: str,
    identifier: str,
    sequence: int,
    a: int,
    b: int,
    extra: dict[str, Any],
    results_path: Path,
    record_dir: Path,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        identifier_key: identifier,
        "sequence": sequence,
        "source": {"a": a, "b": b},
        **extra,
    }
    started = time.perf_counter()
    try:
        observation = observe(a, b)
        checks = verify_observation_invariants(observation)
        record["status"] = "verified"
        record["observation"] = observation.to_dict()
        record["invariant_checks"] = checks
    except Exception as exc:  # One candidate failure must not stop the batch.
        record["status"] = "failed"
        record["error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
        }
    record["duration_seconds"] = round(time.perf_counter() - started, 6)
    record["record_sha256"] = _record_hash(record)
    atomic_write_json(record_dir / f"{identifier}.json", record)
    append_jsonl(results_path, record)
    return record


def run_batch(
    output_dir: str | Path = "artifacts/uint8-sampling",
    case_count: int = CASE_COUNT,
    lean_exe: str | None = None,
    run_pantograph: bool = False,
    run_lean: bool = True,
    time_budget_seconds: float = TIME_BUDGET_SECONDS,
) -> dict[str, Any]:
    """Run the complete 160-case report and return the public report dict."""

    started_perf = time.perf_counter()
    started_at = datetime.now().astimezone().isoformat()
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)

    lean_dir = output / "lean"
    lean_dir.mkdir(parents=True, exist_ok=True)
    case_record_root = output / "case-records"
    witness_record_root = output / "witness-records"

    plan = generate_case_plan(case_count)
    witnesses = canonical_witnesses()
    canonical_source = CANONICAL_LEAN_PATH.read_text(encoding="utf-8")
    source_sha256 = sha256_text(canonical_source)

    fingerprint_input = {
        "schema_version": SCHEMA_VERSION,
        "case_count": case_count,
        "plan": [spec.to_dict() for spec in plan],
        "witnesses": [witness.to_dict() for witness in witnesses],
        "lean_source_sha256": source_sha256,
        "package": "uint8_sampling",
    }
    fingerprint = sha256_text(canonical_json(fingerprint_input))[:16]

    case_record_dir = case_record_root / fingerprint
    witness_record_dir = witness_record_root / fingerprint
    case_record_dir.mkdir(parents=True, exist_ok=True)
    witness_record_dir.mkdir(parents=True, exist_ok=True)

    results_path = output / "results.jsonl"
    witness_results_path = output / "witness-results.jsonl"
    atomic_write_text(results_path, "")
    atomic_write_text(witness_results_path, "")

    atomic_write_json(
        output / "run-state.json",
        {
            "fingerprint": fingerprint,
            "status": "running",
            "case_count": case_count,
            "started_at": started_at,
        },
    )

    region_counts = {region.value: 0 for region in Region}
    case_records: list[dict[str, Any]] = []
    case_verified = 0
    case_failed = 0
    for spec in plan:
        record = _process_candidate(
            identifier_key="case_id",
            identifier=spec.case_id,
            sequence=spec.sequence,
            a=spec.a,
            b=spec.b,
            extra={"group": spec.group, "description": spec.description},
            results_path=results_path,
            record_dir=case_record_dir,
        )
        case_records.append(record)
        if record["status"] == "verified":
            case_verified += 1
            region_counts[record["observation"]["region"]] += 1
        else:
            case_failed += 1

    witness_records: list[dict[str, Any]] = []
    witness_verified = 0
    witness_failed = 0
    for sequence, witness in enumerate(witnesses):
        record = _process_candidate(
            identifier_key="witness_id",
            identifier=witness.witness_id,
            sequence=sequence,
            a=witness.a,
            b=witness.b,
            extra={
                "role": witness.role,
                "provenance": witness.provenance,
            },
            results_path=witness_results_path,
            record_dir=witness_record_dir,
        )
        witness_records.append(record)
        if record["status"] == "verified":
            witness_verified += 1
        else:
            witness_failed += 1

    try:
        exhaustive = exhaustive_model_check()
    except Exception as exc:
        exhaustive = {
            "status": "failed",
            "error": {"type": type(exc).__name__, "message": str(exc)},
        }
    atomic_write_json(output / "exhaustive-check.json", exhaustive)

    lean_checks: list[dict[str, Any]] = []
    for record in case_records + witness_records:
        if record.get("status") != "verified":
            continue
        observation = record["observation"]
        identifier = record.get("case_id") or record["witness_id"]
        lean_checks.append(
            {
                "theorem_id": f"generated_{identifier}",
                "a": observation["a"],
                "b": observation["b"],
                "reading": observation["reading"],
                "total": observation["total"],
                "carry": observation["carry"],
                "region": Region(observation["region"]),
            }
        )

    certificate_path = lean_dir / "Certificate.lean"
    certificate_source = render_certificate(canonical_source, lean_checks)
    atomic_write_text(certificate_path, certificate_source)

    if run_lean:
        lean_result = run_lean_certificate(
            certificate_path, lean_exe=lean_exe, timeout=60
        )
        lean_report = lean_result.to_report_dict("lean/lean-check.log")
        atomic_write_text(lean_dir / "lean-check.log", lean_result.raw_log)
    else:
        lean_report = {
            "backend": "lean-kernel",
            "status": "skipped",
            "version": None,
            "duration_seconds": 0.0,
            "error_count": 0,
        }

    if run_pantograph:
        try:
            pantograph_report = verify_generic_with_pantograph(timeout=30)
        except Exception as exc:
            pantograph_report = {
                "backend": "pantograph-repl",
                "status": "failed",
                "error": {"type": type(exc).__name__, "message": str(exc)},
            }
    else:
        pantograph_report = {"backend": "pantograph-repl", "status": "skipped"}
    atomic_write_json(output / "pantograph-check.json", pantograph_report)

    dual_groups = build_dual_provenance_groups(case_records, witness_records)
    dual_groups_verified = sum(group["status"] == "verified" for group in dual_groups)
    atomic_write_json(
        output / "dual-provenance.json",
        {
            "schema_version": SCHEMA_VERSION,
            "fingerprint": fingerprint,
            "groups": dual_groups,
        },
    )
    csv_path = output / "cases.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "sequence",
                "case_id",
                "a",
                "b",
                "reading",
                "reading_hex",
                "total",
                "carry",
                "region",
                "boundary_tag",
                "status",
            ],
        )
        writer.writeheader()
        for record in case_records:
            observation = record.get("observation") or {}
            source = record.get("source") or {}
            writer.writerow(
                {
                    "sequence": record.get("sequence"),
                    "case_id": record.get("case_id"),
                    "a": source.get("a"),
                    "b": source.get("b"),
                    "reading": observation.get("reading"),
                    "reading_hex": observation.get("reading_hex"),
                    "total": observation.get("total"),
                    "carry": observation.get("carry"),
                    "region": observation.get("region"),
                    "boundary_tag": observation.get("boundary_tag"),
                    "status": record.get("status"),
                }
            )

    verification_elapsed = time.perf_counter() - started_perf
    lean_ok = lean_report["status"] == "verified"
    pantograph_ok = (
        not run_pantograph or pantograph_report["status"] == "verified"
    )
    exhaustive_ok = exhaustive.get("status") == "verified"
    groups_ok = dual_groups_verified == len(dual_groups)
    all_cases_ok = case_failed == 0 and case_verified == case_count
    all_witnesses_ok = witness_failed == 0 and witness_verified == len(witnesses)
    overall_status = (
        "verified"
        if all_cases_ok
        and all_witnesses_ok
        and lean_ok
        and pantograph_ok
        and exhaustive_ok
        and groups_ok
        else "failed"
    )
    within_time_budget = verification_elapsed <= time_budget_seconds

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": started_at,
        "fingerprint": fingerprint,
        "task_summary": {
            "width_bits": 8,
            "examples": {
                "ordinary": {"a": 7, "b": 10, "natural_total": 17, "device_reading": 17},
                "wrap": {"a": 250, "b": 10, "natural_total": 260, "device_reading": 4},
                "ambiguous_reading": 4,
                "raw_origin": {"a": 4, "b": 0, "natural_total": 4},
            },
            "separate_channels": ["device_reading", "carry", "original_total"],
        },
        "parameters": {
            "width": 8,
            "modulus": 256,
            "uint8_max": 255,
            "case_count": case_count,
            "default_window_start": 245,
            "default_addend": 10,
            "time_budget_seconds": time_budget_seconds,
            "archive_limit_bytes": ARCHIVE_LIMIT_BYTES,
        },
        "toolchain": {
            "python": platform.python_version(),
            "python_executable": sys.executable,
            "platform": platform.platform(),
            "lean": lean_report.get("version"),
            "lean_exe": lean_report.get("exe"),
        },
        "proof": {
            "canonical_file": "formal/Uint8SamplingWrap.lean",
            "source_sha256": source_sha256,
            "generic_theorems": [
                "Uint8SamplingWrap.reading_eq_mod",
                "Uint8SamplingWrap.total_reconstruction",
                "Uint8SamplingWrap.same_reading_different_carry_total_differs",
            ],
            "batch_certificate": "lean/Certificate.lean",
            "lean": lean_report,
            "pantograph": pantograph_report,
        },
        "summary": {
            "overall_status": overall_status,
            "total": case_count,
            "verified": case_verified,
            "failed": case_failed,
            "witness_total": len(witness_records),
            "witness_verified": witness_verified,
            "witness_failed": witness_failed,
            "dual_group_count": len(dual_groups),
            "dual_groups_verified": dual_groups_verified,
            "region_counts": region_counts,
            "exhaustive_pairs": exhaustive.get("ordered_pairs", 0),
            "elapsed_seconds": round(verification_elapsed, 4),
            "within_time_budget": within_time_budget,
            "time_budget_seconds": time_budget_seconds,
        },
        "exhaustive": exhaustive,
        "cases": case_records,
        "witnesses": witness_records,
        "dual_provenance_groups": dual_groups,
        "artifacts": {
            "report_json": "report.json",
            "report_markdown": "report.md",
            "results_jsonl": "results.jsonl",
            "witness_results_jsonl": "witness-results.jsonl",
            "dual_provenance_json": "dual-provenance.json",
            "cases_csv": "cases.csv",
            "evidence_zip": "evidence.zip",
            "run_manifest": "run-manifest.json",
            "archive_manifest": "archive-manifest.json",
        },
    }

    atomic_write_json(output / "report.json", report)
    atomic_write_text(output / "report.md", render_markdown(report))
    atomic_write_json(
        output / "run-manifest.json",
        {
            "fingerprint": fingerprint,
            "overall_status": overall_status,
            "case_count": case_count,
            "verification_elapsed_seconds": round(verification_elapsed, 4),
            "report_sha256": sha256_file(output / "report.json"),
            "markdown_sha256": sha256_file(output / "report.md"),
            "proof": report["proof"],
            "summary": report["summary"],
        },
    )

    archive_info = create_evidence_archive(
        output,
        case_record_dir=case_record_dir,
        witness_record_dir=witness_record_dir,
    )
    total_elapsed = time.perf_counter() - started_perf
    atomic_write_json(
        output / "archive-manifest.json",
        {
            "fingerprint": fingerprint,
            "total_elapsed_seconds": round(total_elapsed, 4),
            "within_time_budget": total_elapsed <= time_budget_seconds,
            "archive": archive_info,
        },
    )
    atomic_write_json(
        output / "run-state.json",
        {
            "fingerprint": fingerprint,
            "status": "completed",
            "overall_status": overall_status,
            "case_count": case_count,
            "total_elapsed_seconds": round(total_elapsed, 4),
            "completed_at": datetime.now().astimezone().isoformat(),
        },
    )
    report["summary"]["total_elapsed_seconds"] = round(total_elapsed, 4)
    report["artifacts"]["archive"] = {
        "file_name": archive_info["file_name"],
        "bytes": archive_info["bytes"],
        "sha256": archive_info["sha256"],
        "within_limit": archive_info["within_limit"],
    }
    return report
