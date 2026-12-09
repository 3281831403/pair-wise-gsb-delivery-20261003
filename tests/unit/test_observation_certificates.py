"""Fast tests for the layered observation-order certificate model."""

import pytest

from leanclient.observation_certificates import (
    COMPLETE_TRACE,
    DEFAULT_LEAN_FILE,
    FINAL_POINT_SCOPE,
    FIRST_AND_FINAL_SCOPE,
    VerificationBudget,
    _collect_document_symbol_names,
    build_checks,
    build_ledger,
    canonical_left_trace,
    canonical_right_trace,
)

pytestmark = pytest.mark.unit


def test_canonical_scenario_has_required_3_7_boundary():
    left = canonical_left_trace()
    right = canonical_right_trace()

    assert left == ((3, 0), (3, 7))
    assert right == ((0, 7), (3, 7))
    assert left[-1] == right[-1] == (3, 7)
    assert left[0] != right[0]


def test_scope_projection_matches_observation_boundary():
    left = canonical_left_trace()
    right = canonical_right_trace()

    assert FINAL_POINT_SCOPE.view(left) == ((3, 7),)
    assert FINAL_POINT_SCOPE.view(right) == ((3, 7),)
    assert FIRST_AND_FINAL_SCOPE.view(left) == ((3, 0), (3, 7))
    assert FIRST_AND_FINAL_SCOPE.view(right) == ((0, 7), (3, 7))


def test_checks_separate_final_scoped_and_complete_claims():
    checks = {check.key: check for check in build_checks()}

    assert checks["final_state_exchange"].equivalent is True
    assert checks["final_state_exchange"].level == "final_state"

    assert checks["complete_trace_counterexample"].equivalent is False
    assert checks["complete_trace_counterexample"].level == "counterexample"

    assert checks["final_point_scoped_equivalence"].equivalent is True
    assert checks["final_point_scoped_equivalence"].level == "scoped_observation"

    assert checks["first_and_final_scope_distinction"].equivalent is False
    assert checks["first_and_final_scope_distinction"].level == COMPLETE_TRACE

    assert checks["first_point_scope_distinction"].left_evidence == ((3, 0),)
    assert checks["first_point_scope_distinction"].right_evidence == ((0, 7),)

    assert checks["silent_first_policy_equivalence"].equivalent is True
    assert checks["silent_first_policy_equivalence"].unresolved

    assert checks["silent_both_policy_vacuous"].equivalent is True
    assert checks["silent_both_policy_vacuous"].informative is False

    assert not any(
        check.level == COMPLETE_TRACE and check.equivalent
        for check in checks.values()
    )


def test_ledger_keeps_refuted_trace_claim_visible_and_not_carried_forward():
    ledger = build_ledger()
    assert [step.order for step in ledger] == list(range(1, len(ledger) + 1))

    final_step = ledger[0]
    counterexample_step = ledger[1]
    final_scope_step = ledger[2]
    expanded_first_step = ledger[3]

    assert final_step.certificate == "final_state_exchange"
    assert final_step.carried_forward is True

    assert counterexample_step.outcome == "kernel_certified_counterexample"
    assert counterexample_step.certificate == "canonical_traces_are_not_exchangeable"
    assert counterexample_step.carried_forward is False
    assert counterexample_step.visible_gap

    assert final_scope_step.outcome == "kernel_certified_scoped_equivalence"
    assert final_scope_step.carried_forward is True
    assert "scope [1]" in final_scope_step.visible_gap

    assert expanded_first_step.outcome == "kernel_certified_distinction"
    assert expanded_first_step.carried_forward is False


def test_verification_budget_is_bounded():
    budget = VerificationBudget()

    assert budget.lean_timeout_seconds <= 30
    assert budget.lean_memory_mb <= 1024
    assert budget.lsp_diagnostic_timeout_seconds <= 15
    assert budget.lsp_request_limit <= 8
    assert budget.max_open_files == 1


def test_certificate_source_declares_every_mapped_theorem():
    source = DEFAULT_LEAN_FILE.read_text(encoding="utf-8")
    for check in build_checks():
        for theorem_name in check.lean_theorems:
            assert f"theorem {theorem_name}" in source, theorem_name


def test_document_symbol_collector_handles_nested_namespace():
    symbols = [
        {
            "name": "ObservationOrder",
            "kind": 2,
            "children": [
                {"name": "final_state_exchange", "kind": 20},
                {
                    "name": "Nested",
                    "children": [{"name": "observation_order_ladder", "kind": 20}],
                },
            ],
        }
    ]

    assert _collect_document_symbol_names(symbols) == [
        "ObservationOrder",
        "final_state_exchange",
        "Nested",
        "observation_order_ladder",
    ]
