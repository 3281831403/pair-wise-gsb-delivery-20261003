"""Local benchmark and resource checks for short quota requests."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core import (
    DEFAULT_SIZE_LIMIT_BYTES,
    DEFAULT_TIME_LIMIT_SECONDS,
    CandidateClaim,
    CandidateScope,
    QuotaInput,
    QuotaKernel,
    QuotaLedger,
)
from .page import render_learning_page
from .records import path_size, read_jsonl, records_to_jsonl, write_jsonl


REQUIRED_REQUESTS: tuple[QuotaInput, ...] = (
    QuotaInput(4, 7, "capacity-four-request-seven"),
    QuotaInput(7, 7, "capacity-seven-request-seven"),
    QuotaInput(0, 0, "zero-capacity-exact"),
    QuotaInput(0, 1, "zero-capacity-over-quota"),
    QuotaInput(5, 2, "positive-balance"),
    QuotaInput(3, 3, "exact-exhaustion"),
    QuotaInput(1, 0, "zero-request"),
    QuotaInput(10, 12, "over-quota-by-two"),
)


def build_short_requests(count: int = 200) -> list[QuotaInput]:
    if not isinstance(count, int) or count <= 0:
        raise ValueError("count must be a positive integer")
    requests = list(REQUIRED_REQUESTS[:count])
    for index in range(len(requests), count):
        capacity = index % 11
        request = (index * 5 + 3) % 13
        requests.append(QuotaInput(capacity, request))
    return requests


@dataclass(frozen=True, slots=True)
class BenchmarkReport:
    request_count: int
    elapsed_seconds: float
    evaluation_seconds: float
    candidate_review_seconds: float
    record_serialization_seconds: float
    record_read_seconds: float
    page_render_seconds: float
    records_bytes: int
    page_bytes: int
    artifact_bytes: int
    available_count: int
    unavailable_count: int
    confirmed_count: int
    readable: bool
    verification_passed: bool
    canonical_collision_distinguished: bool
    time_limit_seconds: float
    size_limit_bytes: int
    output_dir: str | None
    zero_remainder_inputs: tuple[dict[str, Any], ...]

    @property
    def passed(self) -> bool:
        return (
            self.readable
            and self.verification_passed
            and self.canonical_collision_distinguished
            and self.elapsed_seconds <= self.time_limit_seconds
            and self.artifact_bytes <= self.size_limit_bytes
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_count": self.request_count,
            "elapsed_seconds": round(self.elapsed_seconds, 6),
            "evaluation_seconds": round(self.evaluation_seconds, 6),
            "candidate_review_seconds": round(self.candidate_review_seconds, 6),
            "record_serialization_seconds": round(self.record_serialization_seconds, 6),
            "record_read_seconds": round(self.record_read_seconds, 6),
            "page_render_seconds": round(self.page_render_seconds, 6),
            "records_bytes": self.records_bytes,
            "page_bytes": self.page_bytes,
            "artifact_bytes": self.artifact_bytes,
            "available_count": self.available_count,
            "unavailable_count": self.unavailable_count,
            "confirmed_count": self.confirmed_count,
            "readable": self.readable,
            "verification_passed": self.verification_passed,
            "canonical_collision_distinguished": self.canonical_collision_distinguished,
            "time_limit_seconds": self.time_limit_seconds,
            "size_limit_bytes": self.size_limit_bytes,
            "output_dir": self.output_dir,
            "passed": self.passed,
            "zero_remainder_inputs": list(self.zero_remainder_inputs),
        }


def run_benchmark(
    *,
    count: int = 200,
    output_dir: str | Path | None = "quota-recovery-output",
    time_limit_seconds: float = DEFAULT_TIME_LIMIT_SECONDS,
    size_limit_bytes: int = DEFAULT_SIZE_LIMIT_BYTES,
) -> BenchmarkReport:
    started_at = time.perf_counter()
    output_path = Path(output_dir) if output_dir is not None else None
    if output_path is not None:
        output_path.mkdir(parents=True, exist_ok=True)

    ledger = QuotaLedger(QuotaKernel(kernel_id="ordinary-local-benchmark"))
    requests = build_short_requests(count)

    evaluation_started = time.perf_counter()
    group = ledger.evaluate_group(requests)
    evaluations = list(group.evaluations)
    evaluation_seconds = time.perf_counter() - evaluation_started

    candidate_started = time.perf_counter()
    widened_candidate = CandidateClaim(
        name="zero-remainder-wide-recovery",
        scope=CandidateScope.ZERO_DISPLAYED_REMAINING,
        statement="Every input displaying zero can restore its original capacity.",
        required_premise="displayed_remaining == 0",
    )
    ledger.review_candidate(
        widened_candidate,
        (QuotaInput(4, 7), QuotaInput(7, 7)),
    )
    candidate_review_seconds = time.perf_counter() - candidate_started

    records = [evaluation.to_dict() for evaluation in evaluations]
    serialization_started = time.perf_counter()
    records_text = records_to_jsonl(records)
    if output_path is not None:
        records_path = write_jsonl(output_path / "quota-recovery-records.jsonl", records)
        records_bytes = path_size(records_path)
    else:
        records_bytes = len(records_text.encode("utf-8"))
    record_serialization_seconds = time.perf_counter() - serialization_started

    read_started = time.perf_counter()
    required_keys = {
        "schema_version",
        "evaluation_id",
        "input",
        "conditions",
        "observations",
        "recovery",
        "kernel_state",
        "result_digest",
    }
    if output_path is not None:
        loaded_records = read_jsonl(output_path / "quota-recovery-records.jsonl")
    else:
        loaded_records = [
            json.loads(line) for line in records_text.splitlines() if line.strip()
        ]
    readable = (
        len(loaded_records) == count
        and all(required_keys.issubset(record) for record in loaded_records)
    )
    record_read_seconds = time.perf_counter() - read_started

    page_started = time.perf_counter()
    page_html = render_learning_page(
        evaluations,
        confirmed=ledger.confirmed_conclusions,
        reviews=ledger.reviews,
    )
    if output_path is not None:
        page_path = output_path / "quota-recovery-learning-page.html"
        with page_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(page_html)
        page_bytes = path_size(page_path)
    else:
        page_bytes = len(page_html.encode("utf-8"))
    page_render_seconds = time.perf_counter() - page_started

    verification_passed = all(evaluation.verify() for evaluation in evaluations)
    by_key = {evaluation.input.key: evaluation for evaluation in evaluations}
    capacity_four_request_seven = by_key.get((4, 7))
    capacity_seven_request_seven = by_key.get((7, 7))
    canonical_collision_distinguished = (
        capacity_four_request_seven is not None
        and capacity_seven_request_seven is not None
        and capacity_four_request_seven.displayed_remaining == 0
        and capacity_seven_request_seven.displayed_remaining == 0
        and capacity_four_request_seven.availability.value == "unavailable"
        and capacity_seven_request_seven.availability.value == "available"
        and not capacity_four_request_seven.recovery.confirmed
        and capacity_seven_request_seven.recovery.confirmed
    )

    zero_remainder_inputs = tuple(
        {
            "capacity": evaluation.input.capacity,
            "request": evaluation.input.request,
            "displayed_remaining": evaluation.displayed_remaining,
            "availability": evaluation.availability.value,
            "balance_class": evaluation.balance_class.value,
            "recovery_confirmed": evaluation.recovery.confirmed,
            "evaluation_id": evaluation.evaluation_id,
            "input_fingerprint": evaluation.input.fingerprint,
        }
        for evaluation in evaluations
        if evaluation.displayed_remaining == 0
    )

    elapsed_seconds = time.perf_counter() - started_at
    report = BenchmarkReport(
        request_count=count,
        elapsed_seconds=elapsed_seconds,
        evaluation_seconds=evaluation_seconds,
        candidate_review_seconds=candidate_review_seconds,
        record_serialization_seconds=record_serialization_seconds,
        record_read_seconds=record_read_seconds,
        page_render_seconds=page_render_seconds,
        records_bytes=records_bytes,
        page_bytes=page_bytes,
        artifact_bytes=records_bytes + page_bytes,
        available_count=len(group.available),
        unavailable_count=len(group.unavailable),
        confirmed_count=len(ledger.confirmed_conclusions),
        readable=readable,
        verification_passed=verification_passed,
        canonical_collision_distinguished=canonical_collision_distinguished,
        time_limit_seconds=time_limit_seconds,
        size_limit_bytes=size_limit_bytes,
        output_dir=str(output_path) if output_path is not None else None,
        zero_remainder_inputs=zero_remainder_inputs,
    )

    if output_path is not None:
        report_path = output_path / "benchmark-report.json"
        with report_path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(report.to_dict(), handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")

    return report
