import asyncio
import typing

import pytest

import tenacity
from tenacity import RetryCallState, Retrying


def _is_pending(value: typing.Any) -> bool:
    return value == "pending"


def _retry_on_os_error_or_pending(retry_state: RetryCallState) -> bool:
    return tenacity.retry_if_exception_type(OSError)(
        retry_state
    ) or tenacity.retry_if_result(_is_pending)(retry_state)


def _run(
    *,
    sequence: typing.Iterable[typing.Any],
    retrying: Retrying,
    seen: list[typing.Any],
) -> typing.Any:
    values = iter(sequence)

    def task() -> typing.Any:
        value = next(values)
        seen.append(type(value).__name__ if isinstance(value, BaseException) else value)
        if isinstance(value, BaseException):
            raise value
        return value

    return retrying(task)


def test_exception_and_result_categories_keep_separate_budgets() -> None:
    shared_stop = tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 2),
        ("pending", tenacity.retry_if_result(_is_pending), 3),
        fallback=("fallback", tenacity.retry_always, 5),
    )
    decisions: list[tuple[int, str]] = []
    after_attempts: list[int] = []

    def exhausted(retry_state: RetryCallState) -> str:
        assert retry_state.outcome is not None
        exception = retry_state.outcome.exception()
        decisions.append((retry_state.attempt_number, type(exception).__name__))
        return "exhausted"

    first_seen: list[typing.Any] = []
    first = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=shared_stop,
        after=lambda retry_state: after_attempts.append(retry_state.attempt_number),
        retry_error_callback=exhausted,
    )
    assert (
        _run(
            sequence=[OSError("one"), "pending", OSError("two"), "ok"],
            retrying=first,
            seen=first_seen,
        )
        == "exhausted"
    )
    assert first_seen == ["OSError", "pending", "OSError"]
    assert after_attempts == [1, 2, 3]
    assert decisions == [(3, "OSError")]
    assert first.statistics["attempt_number"] == 3
    assert first.statistics["exhausted_category"] == "os_error"
    assert first.statistics["category_counts"] == {
        "os_error": 2,
        "pending": 1,
    }
    assert first.statistics["category_assignments"] == [
        {"attempt_number": 1, "category": "os_error"},
        {"attempt_number": 2, "category": "pending"},
        {"attempt_number": 3, "category": "os_error"},
    ]
    assert first.category_report["categories"]["os_error"] == {
        "count": 2,
        "limit": 2,
        "remaining": 0,
        "exhausted": True,
    }

    second_seen: list[typing.Any] = []
    second = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=shared_stop,
    )
    assert (
        _run(
            sequence=["pending", "pending", "ok"],
            retrying=second,
            seen=second_seen,
        )
        == "ok"
    )
    assert second_seen == ["pending", "pending", "ok"]
    assert second.statistics["category_counts"] == {"pending": 2}
    assert second.statistics["exhausted_category"] is None
    assert second.category_report["last_category"] == "pending"
    assert second.category_report["categories"]["pending"]["exhausted"] is False


def test_reusing_strategy_and_retrying_starts_fresh_counts() -> None:
    shared_stop = tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 2),
        ("pending", tenacity.retry_if_result(_is_pending), 3),
    )
    retrying = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=shared_stop,
        retry_error_callback=lambda retry_state: retry_state.attempt_number,
    )

    seen: list[typing.Any] = []
    assert (
        _run(
            sequence=[OSError("one"), OSError("two"), "ok"],
            retrying=retrying,
            seen=seen,
        )
        == 2
    )
    assert retrying.statistics["category_counts"] == {"os_error": 2}

    seen = []
    assert (
        _run(
            sequence=["pending", "pending", "ok"],
            retrying=retrying,
            seen=seen,
        )
        == "ok"
    )
    assert seen == ["pending", "pending", "ok"]
    assert retrying.statistics["category_counts"] == {"pending": 2}
    assert retrying.statistics["exhausted_category"] is None


def test_fallback_without_predicate_owns_unmatched_outcomes() -> None:
    stop = tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 2),
        fallback=("other", 5),
    )
    retrying = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=stop,
        retry_error_callback=lambda retry_state: retry_state.attempt_number,
    )
    seen: list[typing.Any] = []
    assert (
        _run(
            sequence=[OSError("one"), "pending", OSError("two"), "ok"],
            retrying=retrying,
            seen=seen,
        )
        == 3
    )
    assert seen == ["OSError", "pending", "OSError"]
    assert retrying.statistics["category_counts"] == {
        "os_error": 2,
        "other": 1,
    }
    assert retrying.statistics["exhausted_category"] == "os_error"


def test_global_stop_can_exhaust_first() -> None:
    seen: list[typing.Any] = []
    stop = tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 10)
    ) | tenacity.stop_after_attempt(2)
    retrying = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=stop,
        retry_error_callback=lambda retry_state: retry_state.attempt_number,
    )
    assert (
        _run(
            sequence=[OSError("one"), OSError("two"), "ok"],
            retrying=retrying,
            seen=seen,
        )
        == 2
    )
    assert seen == ["OSError", "OSError"]
    assert retrying.statistics["attempt_number"] == 2
    assert retrying.statistics["category_counts"] == {"os_error": 2}
    assert retrying.statistics["exhausted_category"] is None
    assert retrying.statistics["stop_reason"] == "stop_condition"


def test_overlapping_categories_use_declared_order() -> None:
    shared = tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 2),
        ("fallback", tenacity.retry_always, 1),
    )
    seen: list[typing.Any] = []
    retrying = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=shared,
        retry_error_callback=lambda retry_state: retry_state.attempt_number,
    )
    assert (
        _run(
            sequence=[OSError("one"), OSError("two"), "ok"],
            retrying=retrying,
            seen=seen,
        )
        == 2
    )
    assert seen == ["OSError", "OSError"]
    assert retrying.statistics["category_counts"] == {"os_error": 2}
    assert "fallback" not in retrying.statistics["category_counts"]

    last_match = tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 2),
        ("fallback", tenacity.retry_always, 1),
        match="last",
    )
    seen = []
    retrying = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=last_match,
        retry_error_callback=lambda retry_state: retry_state.attempt_number,
    )
    assert (
        _run(
            sequence=[OSError("one"), OSError("two"), "ok"],
            retrying=retrying,
            seen=seen,
        )
        == 1
    )
    assert seen == ["OSError"]
    assert retrying.statistics["category_counts"] == {"fallback": 1}
    assert retrying.statistics["exhausted_category"] == "fallback"


def test_stop_after_attempt_accepts_category_predicates() -> None:
    stop = tenacity.stop_after_attempt(
        2, retry=tenacity.retry_if_exception_type(OSError), category="os_error"
    ) | tenacity.stop_after_attempt(
        3, retry=tenacity.retry_if_result(_is_pending), category="pending"
    )
    seen: list[typing.Any] = []
    retrying = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=stop,
        retry_error_callback=lambda retry_state: retry_state.attempt_number,
    )
    assert (
        _run(
            sequence=[OSError("one"), "pending", OSError("two"), "ok"],
            retrying=retrying,
            seen=seen,
        )
        == 3
    )
    assert seen == ["OSError", "pending", "OSError"]
    assert retrying.statistics["category_counts"] == {
        "os_error": 2,
        "pending": 1,
    }
    assert retrying.statistics["exhausted_category"] == "os_error"


def test_wait_or_callback_failure_does_not_count_another_attempt() -> None:
    seen: list[int] = []

    def task() -> typing.Any:
        seen.append(1)
        raise OSError("one")

    def broken_wait(retry_state: RetryCallState) -> float:
        raise RuntimeError("wait failed")

    retrying = Retrying(
        retry=tenacity.retry_if_exception_type(OSError),
        stop=tenacity.stop_after_category(
            ("os_error", tenacity.retry_if_exception_type(OSError), 5)
        ),
        wait=broken_wait,
        sleep=lambda seconds: None,
    )
    with pytest.raises(RuntimeError, match="wait failed"):
        retrying(task)
    assert seen == [1]
    assert retrying.statistics["category_counts"] == {"os_error": 1}

    seen = []

    def broken_after(retry_state: RetryCallState) -> None:
        raise RuntimeError("after failed")

    retrying = Retrying(
        retry=tenacity.retry_if_exception_type(OSError),
        stop=tenacity.stop_after_category(
            ("os_error", tenacity.retry_if_exception_type(OSError), 5)
        ),
        after=broken_after,
        sleep=lambda seconds: None,
    )
    with pytest.raises(RuntimeError, match="after failed"):
        retrying(task)
    assert seen == [1]
    assert retrying.statistics["category_counts"] == {"os_error": 1}


def test_callback_failure_preserves_original_stop_decision() -> None:
    seen: list[int] = []
    decisions: list[tuple[int, str]] = []

    def task() -> typing.Any:
        seen.append(1)
        raise OSError("one")

    def broken_callback(retry_state: RetryCallState) -> typing.Any:
        assert retry_state.outcome is not None
        exception = retry_state.outcome.exception()
        decisions.append((retry_state.attempt_number, type(exception).__name__))
        raise RuntimeError("callback failed")

    retrying = Retrying(
        retry=tenacity.retry_if_exception_type(OSError),
        stop=tenacity.stop_after_category(
            ("os_error", tenacity.retry_if_exception_type(OSError), 2)
        ),
        retry_error_callback=broken_callback,
        sleep=lambda seconds: None,
    )
    with pytest.raises(RuntimeError, match="callback failed"):
        retrying(task)
    assert seen == [1, 1]
    assert decisions == [(2, "OSError")]
    assert retrying.statistics["category_counts"] == {"os_error": 2}
    assert retrying.statistics["exhausted_category"] == "os_error"


def test_async_retrying_uses_the_same_category_report() -> None:
    async def run() -> tuple[typing.Any, list[str], dict[str, typing.Any]]:
        seen: list[str] = []
        values = iter([OSError("one"), "pending", OSError("two"), "ok"])

        async def task() -> typing.Any:
            value = next(values)
            seen.append(
                type(value).__name__ if isinstance(value, BaseException) else str(value)
            )
            if isinstance(value, BaseException):
                raise value
            return value

        retrying = tenacity.AsyncRetrying(
            retry=_retry_on_os_error_or_pending,
            stop=tenacity.stop_after_category(
                ("os_error", tenacity.retry_if_exception_type(OSError), 2),
                ("pending", tenacity.retry_if_result(_is_pending), 3),
            ),
            retry_error_callback=lambda retry_state: retry_state.attempt_number,
        )
        result = await retrying(task)
        return result, seen, retrying.statistics

    result, seen, statistics = asyncio.run(run())
    assert result == 3
    assert seen == ["OSError", "pending", "OSError"]
    assert statistics["attempt_number"] == 3
    assert statistics["category_counts"] == {"os_error": 2, "pending": 1}
    assert statistics["exhausted_category"] == "os_error"


def test_interleaved_calls_keep_independent_category_counts() -> None:
    shared_stop = tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 2),
        ("pending", tenacity.retry_if_result(_is_pending), 3),
    )
    decisions: list[tuple[int, str]] = []

    def exhausted(retry_state: RetryCallState) -> None:
        assert retry_state.outcome is not None
        decisions.append(
            (retry_state.attempt_number, type(retry_state.outcome.exception()).__name__)
        )

    first = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=shared_stop,
        retry_error_callback=exhausted,
    )
    second = Retrying(retry=_retry_on_os_error_or_pending, stop=shared_stop)
    first_values = iter([OSError("one"), "pending", OSError("two"), "ok"])
    second_values = iter(["pending", "pending", "ok"])
    first_seen: list[typing.Any] = []
    second_seen: list[typing.Any] = []

    def step(
        iterator: typing.Iterator[typing.Any],
        values: typing.Iterator[typing.Any],
        seen: list[typing.Any],
    ) -> tuple[bool, typing.Any]:
        try:
            manager = next(iterator)
        except StopIteration as stop:
            return False, stop.value
        value = next(values)
        seen.append(type(value).__name__ if isinstance(value, BaseException) else value)
        if isinstance(value, BaseException):
            with manager:
                raise value
            return True, None
        with manager:
            pass
        manager.retry_state.set_result(value)
        return True, value

    first_iterator = iter(first)
    second_iterator = iter(second)
    assert step(first_iterator, first_values, first_seen) == (True, None)
    assert step(second_iterator, second_values, second_seen) == (True, "pending")
    assert step(first_iterator, first_values, first_seen) == (True, "pending")
    assert step(second_iterator, second_values, second_seen) == (True, "pending")
    assert step(first_iterator, first_values, first_seen) == (True, None)
    assert step(first_iterator, first_values, first_seen) == (False, None)
    completed, result = step(second_iterator, second_values, second_seen)
    assert (completed, result) == (True, "ok")

    assert first_seen == ["OSError", "pending", "OSError"]
    assert decisions == [(3, "OSError")]
    assert second_seen == ["pending", "pending", "ok"]
    assert first.statistics["category_counts"] == {"os_error": 2, "pending": 1}
    assert first.statistics["exhausted_category"] == "os_error"
    assert second.statistics["category_counts"] == {"pending": 2}
    assert second.statistics["exhausted_category"] is None


def test_global_stop_is_still_observed_when_declared_first() -> None:
    stop = tenacity.stop_after_attempt(2) | tenacity.stop_after_category(
        ("os_error", tenacity.retry_if_exception_type(OSError), 10)
    )
    retrying = Retrying(
        retry=_retry_on_os_error_or_pending,
        stop=stop,
        retry_error_callback=lambda retry_state: retry_state.attempt_number,
    )
    seen: list[typing.Any] = []
    assert (
        _run(
            sequence=[OSError("one"), OSError("two"), "ok"],
            retrying=retrying,
            seen=seen,
        )
        == 2
    )
    assert seen == ["OSError", "OSError"]
    assert retrying.statistics["category_counts"] == {"os_error": 2}
    assert retrying.statistics["exhausted_category"] is None
    assert retrying.statistics["stop_reason"] == "stop_condition"


def test_before_sleep_failure_does_not_add_a_category_count() -> None:
    seen: list[int] = []

    def task() -> typing.Any:
        seen.append(1)
        raise OSError("one")

    def broken_before_sleep(retry_state: RetryCallState) -> None:
        raise RuntimeError("before_sleep failed")

    retrying = Retrying(
        retry=tenacity.retry_if_exception_type(OSError),
        stop=tenacity.stop_after_category(
            ("os_error", tenacity.retry_if_exception_type(OSError), 5)
        ),
        before_sleep=broken_before_sleep,
        sleep=lambda seconds: None,
    )
    with pytest.raises(RuntimeError, match="before_sleep failed"):
        retrying(task)
    assert seen == [1]
    assert retrying.statistics["category_counts"] == {"os_error": 1}
