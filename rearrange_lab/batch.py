"""End-to-end local batch runner.

Pipeline per run:

1. build the deterministic 200-group dataset and the Python oracle verdicts;
2. render the namespaced Lean batch file and the set-only diagnostics;
3. verify every group through one Pantograph REPL session, one isolated
   instance at a time (a failure is recorded and the batch continues);
4. compile the generated Lean source through ``frontend.process``;
5. persist ``verified_relations.json`` + ``batch_results.jsonl`` and build
   the <= 16 MiB ``evidence.zip`` archive.

The returned summary contains per-stage timing so the 12-second batch
contract is directly measurable.
"""

from __future__ import annotations

import json
import platform
import sys
import time
from pathlib import Path
from typing import Any

from . import BATCH_TIME_LIMIT_S, EVIDENCE_LIMIT_BYTES
from .archive import build_evidence_archive
from .dataset import CURATED_GROUPS, build_dataset
from .lean_bridge import (
    REPO_ROOT,
    PantographVerifier,
    compile_lean_file,
    find_lean,
)
from .lean_source import render_batch_lean
from .oracle import diagnose_set_only, evaluate
from .registry import build_record, failure_record, utc_now_iso, write_registry

DEFAULT_OUTPUT = REPO_ROOT / "rearrange_output"
GUARANTEE_SOURCE = REPO_ROOT / "lean" / "RearrangeGuarantee.lean"


def _toolchain_meta() -> dict[str, Any]:
    meta: dict[str, Any] = {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "lean": find_lean(),
    }
    gsb_env = REPO_ROOT / ".gsb-environment.json"
    if gsb_env.is_file():
        try:
            meta["gsb_environment"] = json.loads(gsb_env.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    lean = find_lean()
    if lean:
        import subprocess

        try:
            completed = subprocess.run(
                [lean, "--version"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
            )
            meta["lean_version"] = (completed.stdout or completed.stderr).strip().splitlines()[0]
        except Exception as exc:  # noqa: BLE001
            meta["lean_version_error"] = str(exc)
    try:
        from pantograph.server import get_version

        meta["pantograph_repl_version"] = get_version()
    except Exception as exc:  # noqa: BLE001
        meta["pantograph_repl_version_error"] = str(exc)
    return meta


def _set_only_queries(groups, verdicts) -> list[dict[str, Any]]:
    queries: list[dict[str, Any]] = []
    canonical = [
        ("SET-DEMO-EQUAL-2-5", None, (2, 5), (2, 5, 5)),
        ("SET-DEMO-DIFFER-2-5-3", None, (2, 5), (2, 3)),
    ]
    for query_id, source_id, left, right in canonical:
        diagnosis = diagnose_set_only(left, right)
        queries.append(
            {
                "query_id": query_id,
                "source_group_id": source_id,
                "input_set_a": sorted(set(left)),
                "input_set_b": sorted(set(right)),
                "diagnosis": diagnosis.to_dict(),
            }
        )
    for group in groups:
        verdict = verdicts[group.group_id]
        if verdict.kind != "multiplicity_mismatch_same_set":
            continue
        diagnosis = diagnose_set_only(set(group.a), set(group.b))
        queries.append(
            {
                "query_id": f"SET-ONLY-{group.group_id}",
                "source_group_id": group.group_id,
                "input_set_a": sorted(set(group.a)),
                "input_set_b": sorted(set(group.b)),
                "diagnosis": diagnosis.to_dict(),
            }
        )
    return queries


def run_batch(
    output_dir: str | Path = DEFAULT_OUTPUT,
    size: int = 200,
    seed: int = 20261210,
    inject_fail: str | None = None,
    run_frontend_check: bool = False,
    run_lean_cli_check: bool = False,
    verify_point_goals: bool = False,
    build_archive: bool = True,
) -> dict[str, Any]:
    total_started = time.perf_counter()
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}

    stage_started = time.perf_counter()
    groups = build_dataset(size=size, seed=seed)
    verdicts = {group.group_id: evaluate(group) for group in groups}
    source = render_batch_lean(groups, verdicts)
    generated_path = output / "GeneratedBatch.lean"
    generated_path.write_text(source, encoding="utf-8")
    guarantee_copy = output / "RearrangeGuarantee.lean"
    guarantee_copy.write_text(
        GUARANTEE_SOURCE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    queries = _set_only_queries(groups, verdicts)
    (output / "set_only_diagnostics.json").write_text(
        json.dumps(
            {"generated_at": utc_now_iso(), "queries": queries},
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    meta = _toolchain_meta()
    (output / "environment.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    timings["dataset_render_s"] = time.perf_counter() - stage_started

    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    jsonl_path = output / "batch_results.jsonl"
    jsonl_handle = jsonl_path.open("w", encoding="utf-8")

    verifier = PantographVerifier(timeout=120)
    timings["repl_startup_s"] = time.perf_counter() - verifier.started_at
    verification_started = time.perf_counter()
    try:
        for index, group in enumerate(groups):
            if inject_fail is not None and group.group_id == inject_fail:
                failure = failure_record(
                    group,
                    stage="injected_fault",
                    error=f"injected inability to complete instance {group.group_id}",
                )
                failures.append(failure)
                jsonl_handle.write(
                    json.dumps(
                        {"record_type": "failure", **failure},
                        ensure_ascii=False,
                    ) + "\n"
                )
                jsonl_handle.flush()
                continue
            try:
                verdict = verdicts[group.group_id]
                proof = verifier.verify_group(
                    group,
                    verdict,
                    root_check=(index < len(CURATED_GROUPS)),
                    verify_points=verify_point_goals,
                )
                record = build_record(group, verdict, proof)
                records.append(record)
                jsonl_handle.write(
                    json.dumps(
                        {"record_type": "relation", **record},
                        ensure_ascii=False,
                    ) + "\n"
                )
                jsonl_handle.flush()
            except Exception as exc:  # noqa: BLE001 - isolate one instance
                failure = failure_record(
                    group, stage="pantograph_verification", error=repr(exc)
                )
                failures.append(failure)
                jsonl_handle.write(
                    json.dumps(
                        {"record_type": "failure", **failure},
                        ensure_ascii=False,
                    ) + "\n"
                )
                jsonl_handle.flush()
            if (index + 1) % 25 == 0:
                verifier.gc()
    finally:
        jsonl_handle.close()
        timings["pantograph_verification_s"] = time.perf_counter() - verification_started

    frontend_report: dict[str, Any] | None = None
    if run_frontend_check:
        frontend_started = time.perf_counter()
        report = verifier.process_source(source)
        timings["frontend_process_s"] = time.perf_counter() - frontend_started
        frontend_report = {
            "unit_count": report.unit_count,
            "error_count": report.error_count,
            "errors": report.errors,
        }
        if report.error_count:
            for error in report.errors:
                failures.append(
                    {
                        "schema": "rearrange-lab/verified-relations/1",
                        "group_id": None,
                        "family": "frontend.process",
                        "stage": "generated_lean_compile",
                        "error": json.dumps(error, ensure_ascii=False),
                        "recorded_at": utc_now_iso(),
                    }
                )
    verifier.close()

    lean_cli_report: dict[str, Any] | None = None
    if run_lean_cli_check:
        lean_started = time.perf_counter()
        guarantee_ok, guarantee_output = compile_lean_file(GUARANTEE_SOURCE)
        batch_ok, batch_output = compile_lean_file(generated_path)
        timings["lean_cli_check_s"] = time.perf_counter() - lean_started
        lean_cli_report = {
            "guarantee": {
                "path": str(GUARANTEE_SOURCE),
                "ok": guarantee_ok,
                "output_tail": guarantee_output[-4000:],
            },
            "generated_batch": {
                "path": str(generated_path),
                "ok": batch_ok,
                "output_tail": batch_output[-4000:],
            },
            "ok": guarantee_ok and batch_ok,
        }

    normal_count = sum(1 for record in records if record["result_class"] == "normal")
    rejected_count = sum(1 for record in records if record["result_class"] == "rejected")
    incomplete_set_only = sum(
        1 for query in queries if query["diagnosis"]["status"] == "incomplete"
    )

    meta = {
        "seed": seed,
        "size_requested": size,
        "inject_fail": inject_fail,
        "toolchain": meta,
        "frontend_check": frontend_report,
        "lean_cli_check": lean_cli_report,
    }
    registry_path = write_registry(
        output / "verified_relations.json", records, failures, meta
    )

    total_s = time.perf_counter() - total_started
    timings["total_s"] = total_s
    summary: dict[str, Any] = {
        "schema": "rearrange-lab/batch-summary/1",
        "created_at": utc_now_iso(),
        "output_dir": str(output),
        "batch_size": len(groups),
        "counts": {
            "normal": normal_count,
            "rejected": rejected_count,
            "verified_relations": len(records),
            "failures": len(failures),
            "set_only_queries": len(queries),
            "set_only_incomplete": incomplete_set_only,
        },
        "timing_s": {key: round(value, 4) for key, value in timings.items()},
        "time_limit_s": BATCH_TIME_LIMIT_S,
        "within_time_limit": total_s <= BATCH_TIME_LIMIT_S,
        "evidence_limit_bytes": EVIDENCE_LIMIT_BYTES,
        "archive": None,
        "frontend_check": frontend_report,
        "lean_cli_check": lean_cli_report,
        "registry": str(registry_path),
        "outputs": {
            "registry": "verified_relations.json",
            "jsonl": "batch_results.jsonl",
            "summary": "batch_summary.json",
            "lean_source": "GeneratedBatch.lean",
            "guarantee": "RearrangeGuarantee.lean",
            "set_only_diagnostics": "set_only_diagnostics.json",
            "archive": "evidence.zip",
        },
    }
    (output / "batch_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    archive_manifest: dict[str, Any] | None = None
    if build_archive:
        archive_started = time.perf_counter()
        archive_manifest = build_evidence_archive(output)
        timings["archive_s"] = time.perf_counter() - archive_started
        summary["timing_s"] = {key: round(value, 4) for key, value in timings.items()}
        total_s = time.perf_counter() - total_started
        timings["total_s"] = total_s
        summary["timing_s"] = {key: round(value, 4) for key, value in timings.items()}
        summary["within_time_limit"] = total_s <= BATCH_TIME_LIMIT_S
        summary["archive"] = archive_manifest
        (output / "batch_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    _write_report_text(output / "batch_report.txt", groups, records, failures, summary)
    return summary


def _write_report_text(path: Path, groups, records, failures, summary) -> None:
    record_by_id = {record["group_id"]: record for record in records}
    lines = [
        "Rearrange pure-check batch report",
        f"created_at: {summary['created_at']}",
        f"batch_size: {summary['batch_size']}",
        f"counts: normal={summary['counts']['normal']} "
        f"rejected={summary['counts']['rejected']} "
        f"failures={summary['counts']['failures']} "
        f"set_only_incomplete={summary['counts']['set_only_incomplete']}",
        f"total_seconds: {summary['timing_s'].get('total_s')} "
        f"(limit {summary['time_limit_s']}, within={summary['within_time_limit']})",
        f"archive_bytes: "
        f"{(summary.get('archive') or {}).get('archive_bytes_with_manifest')}",
        "",
        "group_id  class     kind                              detail",
        "-" * 78,
    ]
    for group in groups:
        record = record_by_id.get(group.group_id)
        if record is None:
            failure = next(
                (item for item in failures if item.get("group_id") == group.group_id),
                None,
            )
            detail = (failure or {}).get("error", "not verified")
            lines.append(
                f"{group.group_id}  ERROR     {'-':<33} {str(detail)[:40]}"
            )
            continue
        lines.append(
            f"{group.group_id}  {record['result_class']:<8} "
            f"{record['kind']:<33} {group.note[:40]}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
