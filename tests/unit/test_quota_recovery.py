import json
from pathlib import Path

import pytest

from quota_recovery import (
    RECOVERY_NAME,
    SCHEMA_VERSION,
    Availability,
    BalanceClass,
    CandidateClaim,
    CandidateScope,
    InvalidQuotaInput,
    QuotaInput,
    QuotaKernel,
    QuotaLedger,
    natural_subtract,
    read_jsonl,
    render_learning_page,
    run_benchmark,
)


def test_canonical_zero_remainder_collision_is_distinguished() -> None:
    kernel = QuotaKernel()
    over_quota = kernel.evaluate(4, 7)
    exact_exhaustion = kernel.evaluate(7, 7)

    assert over_quota.displayed_remaining == 0
    assert exact_exhaustion.displayed_remaining == 0
    assert over_quota.availability == Availability.UNAVAILABLE
    assert exact_exhaustion.availability == Availability.AVAILABLE
    assert over_quota.balance_class == BalanceClass.OVER_QUOTA
    assert exact_exhaustion.balance_class == BalanceClass.EXACTLY_EXHAUSTED
    assert not over_quota.recovery.confirmed
    assert exact_exhaustion.recovery.confirmed

    assert over_quota.recovery.left == 7
    assert over_quota.recovery.right == 4
    assert not over_quota.recovery.holds
    assert exact_exhaustion.recovery.left == 7
    assert exact_exhaustion.recovery.right == 7
    assert exact_exhaustion.recovery.holds

    assert over_quota.verify()
    assert exact_exhaustion.verify()
    assert over_quota.kernel_state.input_fingerprint != (
        exact_exhaustion.kernel_state.input_fingerprint
    )


@pytest.mark.parametrize(
    ("capacity", "request_value", "remaining", "availability", "balance_class", "confirmed"),
    [
        (0, 0, 0, Availability.AVAILABLE, BalanceClass.EXACTLY_EXHAUSTED, True),
        (0, 1, 0, Availability.UNAVAILABLE, BalanceClass.OVER_QUOTA, False),
        (7, 7, 0, Availability.AVAILABLE, BalanceClass.EXACTLY_EXHAUSTED, True),
        (5, 2, 3, Availability.AVAILABLE, BalanceClass.POSITIVE_BALANCE, True),
        (4, 7, 0, Availability.UNAVAILABLE, BalanceClass.OVER_QUOTA, False),
        (10, 0, 10, Availability.AVAILABLE, BalanceClass.POSITIVE_BALANCE, True),
    ],
)
def test_required_boundary_classes(
    capacity: int,
    request_value: int,
    remaining: int,
    availability: Availability,
    balance_class: BalanceClass,
    confirmed: bool,
) -> None:
    evaluation = QuotaKernel().evaluate(capacity, request_value)

    assert evaluation.displayed_remaining == remaining
    assert evaluation.availability == availability
    assert evaluation.balance_class == balance_class
    assert evaluation.recovery.confirmed is confirmed
    assert evaluation.verify()


def test_recovery_meaning_is_preserved_for_all_small_natural_inputs() -> None:
    kernel = QuotaKernel()

    for capacity in range(32):
        for request in range(32):
            evaluation = kernel.evaluate(capacity, request)
            within_capacity = request <= capacity

            assert evaluation.displayed_remaining == natural_subtract(capacity, request)
            assert evaluation.verify()
            assert evaluation.recovery.premise_satisfied is within_capacity
            assert evaluation.recovery.holds is within_capacity
            assert evaluation.recovery.confirmed is within_capacity
            assert (
                evaluation.displayed_remaining + request == capacity
                if within_capacity
                else evaluation.displayed_remaining + request != capacity
            )


def test_input_identity_ignores_presentation_label() -> None:
    first = QuotaInput(7, 7, "first-page-example")
    second = QuotaInput(7, 7, "same-numeric-example")

    assert first.fingerprint == second.fingerprint
    assert first.key == second.key


@pytest.mark.parametrize(
    ("capacity", "request_value"),
    [(-1, 0), (1, -2), (1.0, 2), (True, 2), (1, False)],
)
def test_non_natural_inputs_are_rejected(capacity: object, request_value: object) -> None:
    with pytest.raises(InvalidQuotaInput):
        QuotaKernel().evaluate(capacity, request_value)  # type: ignore[arg-type]


def test_group_results_are_independent_when_one_premise_fails() -> None:
    group = QuotaKernel().evaluate_group([(4, 7), (5, 2)])
    over_quota = group[0]
    positive_balance = group[1]

    assert over_quota.observation("displayed_remaining").available is True
    assert over_quota.observation("availability").available is True
    assert over_quota.observation(RECOVERY_NAME).available is False
    assert positive_balance.observation("displayed_remaining").available is True
    assert positive_balance.observation("availability").available is True
    assert positive_balance.observation(RECOVERY_NAME).available is True

    assert len(group.available) == 1
    assert len(group.unavailable) == 1
    assert group.by_displayed_remaining(0) == (over_quota,)
    assert group.by_displayed_remaining(3) == (positive_balance,)


def test_zero_remainder_query_does_not_merge_distinct_inputs() -> None:
    ledger = QuotaLedger()
    group = ledger.evaluate_group([(4, 7), (7, 7), (0, 0)])

    zero_remainder = group.by_displayed_remaining(0)
    assert {evaluation.input.key for evaluation in zero_remainder} == {
        (4, 7),
        (7, 7),
        (0, 0),
    }

    confirmed_zero = ledger.confirmed_for_remaining(0)
    assert {conclusion.input.key for conclusion in confirmed_zero} == {(7, 7), (0, 0)}
    assert ledger.get_confirmed((4, 7)) is None
    assert ledger.get_confirmed((7, 7)) is not None
    assert ledger.get_confirmed((0, 0)) is not None


def test_rejected_widened_candidate_does_not_overwrite_old_conclusion() -> None:
    ledger = QuotaLedger()
    original = ledger.evaluate(QuotaInput(7, 7, "original-learning-page"))
    old_conclusion = ledger.get_confirmed(QuotaInput(7, 7))

    assert old_conclusion is not None
    assert old_conclusion.evaluation_id == original.evaluation_id
    assert old_conclusion.premise.expression == "7 <= 7"

    widened = CandidateClaim(
        name="all-zero-remainder-recovery",
        scope=CandidateScope.ZERO_DISPLAYED_REMAINING,
        statement="All zero-remainder examples restore capacity.",
        required_premise="displayed_remaining == 0",
    )
    review = ledger.review_candidate(widened, [(4, 7), (7, 7)])

    assert review.accepted is False
    assert [item.key for item in review.counterexamples] == [(4, 7)]
    assert ledger.get_confirmed(QuotaInput(7, 7)) is old_conclusion
    assert ledger.get_confirmed(QuotaInput(4, 7)) is None
    assert len(ledger.confirmed_conclusions) == 1
    assert len(ledger.reviews) == 1

    page = render_learning_page(
        [original, ledger.evaluations[1]],
        confirmed=ledger.confirmed_conclusions,
        reviews=ledger.reviews,
    )
    assert "额度恢复复核学习页" in page
    assert "容量 4、请求 7" in page
    assert "候选未通过" in page
    assert old_conclusion.conclusion_id in page


def test_records_roundtrip_and_200_request_limits(tmp_path: Path) -> None:
    report = run_benchmark(count=200, output_dir=tmp_path)

    assert report.request_count == 200
    assert report.passed is True
    assert report.elapsed_seconds < 12.0
    assert report.records_bytes <= 16 * 1024 * 1024
    assert report.artifact_bytes <= 16 * 1024 * 1024
    assert report.canonical_collision_distinguished is True
    assert report.readable is True
    assert report.verification_passed is True

    records_path = tmp_path / "quota-recovery-records.jsonl"
    records = read_jsonl(records_path)
    assert len(records) == 200
    assert all(record["schema_version"] == SCHEMA_VERSION for record in records)
    assert all("kernel_state" in record and "result_digest" in record for record in records)

    page_path = tmp_path / "quota-recovery-learning-page.html"
    page_text = page_path.read_text(encoding="utf-8")
    assert "额度恢复复核学习页" in page_text
    assert "4" in page_text and "7" in page_text

    report_path = tmp_path / "benchmark-report.json"
    persisted_report = json.loads(report_path.read_text(encoding="utf-8"))
    assert persisted_report["passed"] is True
    assert persisted_report["request_count"] == 200


def test_in_memory_benchmark_reports_small_artifact_size() -> None:
    report = run_benchmark(count=200, output_dir=None)

    assert report.passed is True
    assert report.elapsed_seconds < 12.0
    assert report.artifact_bytes < 2 * 1024 * 1024
    assert len(report.zero_remainder_inputs) >= 2
