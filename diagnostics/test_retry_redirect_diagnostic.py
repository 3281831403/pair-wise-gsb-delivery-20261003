from __future__ import annotations

import pytest

from diagnostics.retry_redirect_diagnostic import (
    BASE_RETRY,
    ORIGIN_URL,
    REDIRECT_URL,
    RetryState,
    _round_signature,
    _transition_core_signature,
    run_diagnostic,
)


@pytest.fixture(scope="module")
def report():
    return run_diagnostic(repetitions=2)


def _sleep_names(transition) -> list[str]:
    return [call.name for call in transition.sleep_apis]


def test_full_round_records_the_scripted_causality(report) -> None:
    full = report.full_rounds[0]

    assert [
        (call.method, call.absolute_url, call.event) for call in full.transport_calls
    ] == [
        ("GET", ORIGIN_URL, "503"),
        ("GET", ORIGIN_URL, "503"),
        ("GET", ORIGIN_URL, "302"),
        ("GET", REDIRECT_URL, "503"),
        ("GET", REDIRECT_URL, "ConnectTimeoutError"),
    ]

    assert [transition.before.total for transition in full.transitions] == [
        4,
        3,
        2,
        1,
        0,
    ]
    assert [transition.effective_after.total for transition in full.transitions] == [
        3,
        2,
        1,
        0,
        -1,
    ]
    assert [transition.counter_delta() for transition in full.transitions] == [
        "total -1, status -1",
        "total -1, status -1",
        "total -1, redirect -1",
        "total -1, status -1",
        "total -1, connect -1",
    ]
    assert [len(transition.backoff_window) for transition in full.transitions] == [
        1,
        2,
        0,
        1,
        2,
    ]
    assert [transition.planned_backoff for transition in full.transitions] == [
        0,
        0.5,
        0,
        0,
        0.5,
    ]
    assert [call.seconds for call in full.transitions[1].sleep_calls] == [0.5]
    assert all(
        not transition.sleep_calls
        for index, transition in enumerate(full.transitions)
        if index != 1
    )

    assert _sleep_names(full.transitions[0]) == [
        "Retry.sleep",
        "Retry._sleep_backoff",
    ]
    assert _sleep_names(full.transitions[2]) == ["Retry.sleep_for_retry"]
    assert _sleep_names(full.transitions[3]) == [
        "Retry.sleep",
        "Retry._sleep_backoff",
    ]
    assert _sleep_names(full.transitions[4]) == []

    assert full.transitions[2].history_after[-1].url == ORIGIN_URL
    assert full.transitions[3].history_after[-1].url == "/final"
    assert full.transitions[3].backoff_window[0].url == "/final"


def test_direct_increment_reference_and_handoff_match(report) -> None:
    reference = report.references[0]
    full = report.full_rounds[0]
    handoff = report.handoff_rounds[0]

    assert len(reference.transitions) == 2
    assert [
        _transition_core_signature(transition)
        for transition in reference.transitions
    ] == [
        _transition_core_signature(transition) for transition in full.transitions[:2]
    ]
    assert all(not transition.sleep_calls for transition in reference.transitions)

    assert handoff.seed_retry is reference.seed_retry
    assert handoff.seed_retry_before == handoff.seed_retry_after
    assert [
        _transition_core_signature(transition) for transition in handoff.transitions
    ] == [
        _transition_core_signature(transition) for transition in full.transitions[2:]
    ]


def test_terminal_error_is_bound_to_final_request(report) -> None:
    full = report.full_rounds[0]
    final_request = full.transport_calls[-1]
    final_transition = full.transitions[-1]

    assert final_request.absolute_url == REDIRECT_URL
    assert final_transition.before == RetryState(
        total=0,
        connect=0,
        read=None,
        redirect=0,
        status=0,
        other=None,
        history_len=4,
    )
    assert final_transition.attempted_after == RetryState(
        total=-1,
        connect=-1,
        read=None,
        redirect=0,
        status=0,
        other=None,
        history_len=5,
    )
    assert final_transition.terminal is not None
    assert final_transition.terminal.url == final_request.target
    assert final_transition.terminal.pool_host == final_request.host
    assert final_transition.terminal.reason_type == "ConnectTimeoutError"
    assert final_transition.planned_backoff == 0.5
    assert final_transition.sleep_calls == []


def test_caller_owned_retry_objects_are_not_mutated(report) -> None:
    full = report.full_rounds[0]
    reference = report.references[0]
    handoff = report.handoff_rounds[0]
    control = report.redirect_controls[0]

    assert full.retry_before == full.retry_after
    assert full.retry_after.history_len == 0
    assert reference.retry_before == reference.retry_after
    assert handoff.seed_retry_before == handoff.seed_retry_after
    assert control.retry_before == control.retry_after
    assert BASE_RETRY.history == ()


def test_redirect_exhaustion_control_stops_at_302(report) -> None:
    control = report.redirect_controls[0]

    assert [
        (call.method, call.absolute_url, call.event)
        for call in control.transport_calls
    ] == [
        ("GET", ORIGIN_URL, "503"),
        ("GET", ORIGIN_URL, "503"),
        ("GET", ORIGIN_URL, "302"),
    ]
    assert all(call.absolute_url != REDIRECT_URL for call in control.transport_calls)
    assert control.transitions[-1].counter_delta() == "total -1, redirect -1"
    assert control.transitions[-1].effective_after.redirect == -1
    assert control.transitions[-1].terminal is not None
    assert control.transitions[-1].terminal.reason_type == "ResponseError"
    assert control.transitions[-1].terminal.reason_message == "too many redirects"
    assert control.transitions[-1].sleep_apis == []
    assert control.transitions[-1].sleep_calls == []


def test_repeated_runs_are_consistent(report) -> None:
    assert len(report.full_rounds) == 2
    assert len(report.references) == 2
    assert len(report.handoff_rounds) == 2
    assert len(report.redirect_controls) == 2

    assert _round_signature(report.full_rounds[0]) == _round_signature(
        report.full_rounds[1]
    )
    assert _round_signature(report.handoff_rounds[0]) == _round_signature(
        report.handoff_rounds[1]
    )
    assert _round_signature(report.redirect_controls[0]) == _round_signature(
        report.redirect_controls[1]
    )
