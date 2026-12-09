"""Replay the observation-order certificates through Lean and leanclient."""

import pytest

from leanclient.observation_certificates import (
    VerificationBudget,
    find_lean_executable,
    verify_certificates,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def lean_executable() -> str:
    executable = find_lean_executable()
    if executable is None:
        pytest.skip("Lean 4 toolchain is not available on PATH or in the known tool root")
    return executable


def test_lean_kernel_replays_final_agreement_and_trace_counterexample(
    lean_executable: str,
) -> None:
    report = verify_certificates(
        lean_bin=lean_executable,
        budget=VerificationBudget(lean_timeout_seconds=20, lean_memory_mb=512),
    )

    assert report["ok"] is True
    kernel = report["kernel"]
    assert kernel["exit_code"] == 0
    assert kernel["timed_out"] is False

    scenario = report["scenario"]
    assert scenario["left_trace"] == [[3, 0], [3, 7]]
    assert scenario["right_trace"] == [[0, 7], [3, 7]]
    assert scenario["final_states"] == [[3, 7], [3, 7]]

    confirmed = report["confirmed_conclusions"]
    assert confirmed["final_state_agreement"] is True
    assert confirmed["complete_observation_agreement"] is False
    assert confirmed["final_only_scoped_agreement"] is True
    assert confirmed["first_and_final_scoped_agreement"] is False
    assert confirmed["traces_replayed_from_lean_output"] is True
    assert confirmed["missing_theorem_names"] == []

    checks = {check["key"]: check for check in report["checks"]}
    assert checks["final_state_exchange"]["kernel_certified"] is True
    assert checks["complete_trace_counterexample"]["kernel_certified"] is True
    assert checks["final_point_scoped_equivalence"]["kernel_certified"] is True
    assert checks["first_and_final_scope_distinction"]["kernel_certified"] is True


def test_leanclient_window_shows_clean_diagnostics_and_separate_goals(
    lean_executable: str,
) -> None:
    report = verify_certificates(
        lean_bin=lean_executable,
        budget=VerificationBudget(
            lean_timeout_seconds=20,
            lean_memory_mb=512,
            lsp_diagnostic_timeout_seconds=10,
            lsp_request_limit=8,
            max_open_files=1,
        ),
        with_lsp=True,
    )

    lsp = report["lsp_window"]
    assert lsp is not None
    assert lsp["ok"] is True, lsp.get("error") or lsp["diagnostic_messages"]
    assert lsp["diagnostics_success"] is True
    assert lsp["error_count"] == 0
    assert lsp["rpc_requests_observed"] <= lsp["request_limit"]
    assert lsp["max_open_files"] == 1

    goals = {goal["theorem"]: goal for goal in lsp["goals"]}
    final_goal = goals["final_point_view_agrees"]["response"]
    distinction_goal = goals["first_and_final_views_differ"]["response"]
    assert isinstance(final_goal, dict)
    assert isinstance(distinction_goal, dict)
    assert "projectAt canonicalLeftTrace finalPoint" in final_goal.get("rendered", "")
    assert "projectAt canonicalLeftTrace firstAndFinalPoints" in distinction_goal.get(
        "rendered", ""
    )
    assert "≠" in distinction_goal.get("rendered", "")
