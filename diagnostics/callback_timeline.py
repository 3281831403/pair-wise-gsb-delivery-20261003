"""Run the public Tenacity retryer and record callback timeline evidence.

This diagnostic never replaces Tenacity's retry loop.  It instruments the
public callbacks/strategies and the injected sleep call, runs deterministic
scenarios with a controlled monotonic clock, and writes both raw JSONL events
and a Markdown/JSON report under ``diagnostics/output``.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

CLOCK_START = 1000.0
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "output"

if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import tenacity  # noqa: E402
from tenacity import (  # noqa: E402
    Retrying,
    RetryCallState,
    retry_if_exception_type,
    retry_if_result,
    stop_after_attempt,
    wait_fixed,
)


SCENARIO_SUCCESS = "success_after_one_failure"
SCENARIO_EXHAUSTED = "both_fail_then_error_callback"
SCENARIO_ACTIVE_RESULT = "iterator_entry_active_result"
SCENARIO_NESTED = "nested_retryers"
SCENARIO_SHARED = "same_instance_two_independent_calls"


class DiagnosticError(Exception):
    """Exception used by the three primary scenarios."""


class NestedInnerError(Exception):
    """Exception raised by the nested inner retryer's terminal callback."""


class SharedInstanceError(Exception):
    """Exception used by the reused retry-instance comparison."""


class ControlledClock:
    """Deterministic clock used through ``tenacity.time.monotonic``."""

    def __init__(self, start: float = CLOCK_START) -> None:
        self.value = start

    def monotonic(self) -> float:
        return self.value

    def advance(self, seconds: float) -> float:
        self.value += float(seconds)
        return self.value


def exception_view(exc: BaseException | None) -> dict[str, str] | None:
    if exc is None:
        return None
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "repr": repr(exc),
    }


def json_safe(value: Any, depth: int = 0) -> Any:
    if depth > 5:
        return f"<{type(value).__name__}>"
    if isinstance(value, BaseException):
        return exception_view(value)
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if isinstance(value, dict):
        return {str(key): json_safe(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item, depth + 1) for item in value]
    return repr(value)


class EventLog:
    """Append-only event stream for one diagnostic process."""

    def __init__(self, clock: ControlledClock) -> None:
        self.clock = clock
        self.events: list[dict[str, Any]] = []
        self._sequence = 0

    def add(
        self,
        scenario: str,
        kind: str,
        action: str,
        *,
        owner: str = "primary",
        callback: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        self._sequence += 1
        event: dict[str, Any] = {
            "seq": self._sequence,
            "scenario": scenario,
            "owner": owner,
            "kind": kind,
            "action": action,
            "callback": callback,
            "clock": round(self.clock.value, 9),
            "virtual_elapsed": round(self.clock.value - CLOCK_START, 9),
        }
        event.update(fields)
        self.events.append(event)
        return event


class Instrumentation:
    """Public-callback/strategy recorder bound to one scenario."""

    def __init__(self, log: EventLog, scenario: str, clock: ControlledClock) -> None:
        self.log = log
        self.scenario = scenario
        self.clock = clock
        self.states: dict[str, RetryCallState] = {}
        self.call_ids: dict[str, str] = {}

    def state_fields(
        self, owner: str, retry_state: RetryCallState
    ) -> dict[str, Any]:
        outcome = retry_state.outcome
        if outcome is None:
            outcome_view: dict[str, Any] | None = None
        elif outcome.failed:
            outcome_view = {
                "status": "exception",
                "attempt_number": outcome.attempt_number,
                "error": exception_view(outcome.exception()),
            }
        else:
            outcome_view = {
                "status": "result",
                "attempt_number": outcome.attempt_number,
                "value": json_safe(outcome.result()),
            }

        next_action = retry_state.next_action
        return {
            "call_id": self.call_ids.get(owner),
            "state_id": id(retry_state),
            "attempt_number": retry_state.attempt_number,
            "statistics_attempt_number": retry_state.retry_object.statistics.get(
                "attempt_number"
            ),
            "outcome": outcome_view,
            "outcome_timestamp": retry_state.outcome_timestamp,
            "seconds_since_start": retry_state.seconds_since_start,
            "idle_for": retry_state.idle_for,
            "upcoming_sleep": retry_state.upcoming_sleep,
            "next_action_sleep": next_action.sleep if next_action else None,
            "state_args": json_safe(retry_state.args),
            "state_kwargs": json_safe(retry_state.kwargs),
        }

    def record_state_event(
        self,
        owner: str,
        kind: str,
        action: str,
        callback_name: str,
        retry_state: RetryCallState,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.states[owner] = retry_state
        fields = self.state_fields(owner, retry_state)
        if extra:
            fields.update(extra)
        self.log.add(
            self.scenario,
            kind,
            action,
            owner=owner,
            callback=callback_name,
            **fields,
        )

    def before(self, owner: str) -> Callable[[RetryCallState], None]:
        def callback(retry_state: RetryCallState) -> None:
            self.record_state_event(owner, "callback", "before", "before", retry_state)

        return callback

    def after(self, owner: str) -> Callable[[RetryCallState], None]:
        def callback(retry_state: RetryCallState) -> None:
            self.record_state_event(owner, "callback", "after", "after", retry_state)

        return callback

    def before_sleep(self, owner: str) -> Callable[[RetryCallState], None]:
        def callback(retry_state: RetryCallState) -> None:
            self.record_state_event(
                owner,
                "callback",
                "before_sleep",
                "before_sleep",
                retry_state,
                {"planned_sleep": retry_state.upcoming_sleep},
            )

        return callback

    def error_callback(
        self, owner: str, label: str, mode: str = "fallback"
    ) -> Callable[[RetryCallState], Any]:
        def callback(retry_state: RetryCallState) -> Any:
            last_outcome = retry_state.outcome
            last_attempt = last_outcome.attempt_number if last_outcome else None
            last_error = (
                exception_view(last_outcome.exception())
                if last_outcome is not None and last_outcome.failed
                else None
            )
            next_action = retry_state.next_action
            if mode == "raise_last":
                self.record_state_event(
                    owner,
                    "callback",
                    "retry_error_callback",
                    "retry_error_callback",
                    retry_state,
                    {
                        "callback_mode": mode,
                        "callback_return": None,
                        "callback_raises": last_error,
                        "planned_sleep": retry_state.upcoming_sleep,
                    },
                )
                if last_outcome is not None and last_outcome.failed:
                    exc = last_outcome.exception()
                    assert exc is not None
                    raise exc
                raise DiagnosticError(
                    "retry_error_callback was configured to raise the last error"
                )

            fallback = {
                "kind": "retry_error_callback_final_value",
                "owner": owner,
                "label": label,
                "callback_attempt_number": retry_state.attempt_number,
                "statistics_attempt_number": retry_state.retry_object.statistics.get(
                    "attempt_number"
                ),
                "last_outcome_attempt_number": last_attempt,
                "last_error": last_error,
                "observed_upcoming_sleep": retry_state.upcoming_sleep,
                "observed_next_action_sleep": next_action.sleep
                if next_action
                else None,
            }
            self.record_state_event(
                owner,
                "callback",
                "retry_error_callback",
                "retry_error_callback",
                retry_state,
                {
                    "callback_mode": mode,
                    "callback_return": json_safe(fallback),
                    "planned_sleep": retry_state.upcoming_sleep,
                },
            )
            return fallback

        return callback

    def sleep(self, owner: str) -> Callable[[float], None]:
        def record_sleep(seconds: float) -> None:
            retry_state = self.states.get(owner)
            clock_before = self.clock.value
            fields = self.state_fields(owner, retry_state) if retry_state else {}
            self.clock.advance(float(seconds))
            self.log.add(
                self.scenario,
                "sleep",
                "sleep",
                owner=owner,
                callback="sleep",
                planned_sleep=float(seconds),
                clock_before=round(clock_before, 9),
                **fields,
            )

        return record_sleep

    def retry_strategy(
        self, owner: str, strategy: Callable[[RetryCallState], bool]
    ) -> Callable[[RetryCallState], bool]:
        def wrapped(retry_state: RetryCallState) -> bool:
            decision = bool(strategy(retry_state))
            self.record_state_event(
                owner,
                "strategy",
                "retry_strategy",
                "retry",
                retry_state,
                {
                    "decision": decision,
                    "strategy": type(strategy).__name__,
                },
            )
            return decision

        return wrapped

    def wait_strategy(
        self, owner: str, strategy: Callable[[RetryCallState], float]
    ) -> Callable[[RetryCallState], float]:
        def wrapped(retry_state: RetryCallState) -> float:
            planned = float(strategy(retry_state))
            self.record_state_event(
                owner,
                "strategy",
                "wait_strategy",
                "wait",
                retry_state,
                {
                    "planned_sleep": planned,
                    "strategy": type(strategy).__name__,
                },
            )
            return planned

        return wrapped

    def stop_strategy(
        self, owner: str, strategy: Callable[[RetryCallState], bool]
    ) -> Callable[[RetryCallState], bool]:
        def wrapped(retry_state: RetryCallState) -> bool:
            decision = bool(strategy(retry_state))
            self.record_state_event(
                owner,
                "strategy",
                "stop_strategy",
                "stop",
                retry_state,
                {
                    "decision": decision,
                    "strategy": type(strategy).__name__,
                },
            )
            return decision

        return wrapped


def linear_wait(retry_state: RetryCallState) -> float:
    """Deterministic plan tied to the completed attempt number."""

    return round(0.1 * retry_state.attempt_number, 2)


def build_retrying(
    instrumentation: Instrumentation,
    owner: str,
    *,
    name: str,
    stop: Callable[[RetryCallState], bool],
    wait: Callable[[RetryCallState], float],
    retry: Callable[[RetryCallState], bool],
    error_mode: str = "fallback",
    error_label: str | None = None,
) -> Retrying:
    return Retrying(
        name=name,
        sleep=instrumentation.sleep(owner),
        stop=instrumentation.stop_strategy(owner, stop),
        wait=instrumentation.wait_strategy(owner, wait),
        retry=instrumentation.retry_strategy(owner, retry),
        before=instrumentation.before(owner),
        after=instrumentation.after(owner),
        before_sleep=instrumentation.before_sleep(owner),
        retry_error_callback=instrumentation.error_callback(
            owner, error_label or name, error_mode
        ),
    )


def recorded_business(
    instrumentation: Instrumentation,
    owner: str,
    action: Callable[..., Any],
    *,
    work_seconds: float = 0.04,
) -> Callable[..., Any]:
    call_count = 0

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        nonlocal call_count
        call_count += 1
        retry_state = instrumentation.states.get(owner)
        fields = (
            instrumentation.state_fields(owner, retry_state)
            if retry_state is not None
            else {}
        )
        instrumentation.log.add(
            instrumentation.scenario,
            "business",
            "business_call_enter",
            owner=owner,
            business_call_number=call_count,
            input=json_safe({"args": args, "kwargs": kwargs}),
            **fields,
        )
        instrumentation.clock.advance(work_seconds)
        try:
            result = action(call_count, *args, **kwargs)
        except Exception as exc:
            instrumentation.log.add(
                instrumentation.scenario,
                "business",
                "business_call_raise",
                owner=owner,
                business_call_number=call_count,
                exception=exception_view(exc),
                **fields,
            )
            raise
        else:
            instrumentation.log.add(
                instrumentation.scenario,
                "business",
                "business_call_return",
                owner=owner,
                business_call_number=call_count,
                value=json_safe(result),
                **fields,
            )
            return result

    return wrapper


@dataclass
class CallRecord:
    owner: str
    call_id: str
    returned: bool
    value: Any
    exception: dict[str, str] | None
    state_id: int | None
    statistics: dict[str, Any]


def run_captured_call(
    instrumentation: Instrumentation,
    owner: str,
    call_id: str,
    retrying: Retrying,
    function: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> CallRecord:
    instrumentation.call_ids[owner] = call_id
    instrumentation.log.add(
        instrumentation.scenario,
        "call",
        "call_enter",
        owner=owner,
        call_id=call_id,
        retrying_id=id(retrying),
        input=json_safe({"args": args, "kwargs": kwargs}),
    )
    try:
        value = retrying(function, *args, **kwargs)
    except Exception as exc:
        retry_state = instrumentation.states.get(owner)
        record = CallRecord(
            owner=owner,
            call_id=call_id,
            returned=False,
            value=None,
            exception=exception_view(exc),
            state_id=id(retry_state) if retry_state is not None else None,
            statistics=dict(retrying.statistics),
        )
        instrumentation.log.add(
            instrumentation.scenario,
            "call",
            "call_exit",
            owner=owner,
            call_id=call_id,
            retrying_id=id(retrying),
            final_outcome="exception",
            final_exception=record.exception,
            state_id=record.state_id,
            statistics_attempt_number=record.statistics.get("attempt_number"),
        )
        return record

    retry_state = instrumentation.states.get(owner)
    record = CallRecord(
        owner=owner,
        call_id=call_id,
        returned=True,
        value=value,
        exception=None,
        state_id=id(retry_state) if retry_state is not None else None,
        statistics=dict(retrying.statistics),
    )
    instrumentation.log.add(
        instrumentation.scenario,
        "call",
        "call_exit",
        owner=owner,
        call_id=call_id,
        retrying_id=id(retrying),
        final_outcome="value",
        final_value=json_safe(value),
        state_id=record.state_id,
        statistics_attempt_number=record.statistics.get("attempt_number"),
    )
    return record


def run_propagating_call(
    instrumentation: Instrumentation,
    owner: str,
    call_id: str,
    retrying: Retrying,
    function: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> Any:
    instrumentation.call_ids[owner] = call_id
    instrumentation.log.add(
        instrumentation.scenario,
        "call",
        "call_enter",
        owner=owner,
        call_id=call_id,
        retrying_id=id(retrying),
        input=json_safe({"args": args, "kwargs": kwargs}),
    )
    try:
        value = retrying(function, *args, **kwargs)
    except Exception as exc:
        retry_state = instrumentation.states.get(owner)
        instrumentation.log.add(
            instrumentation.scenario,
            "call",
            "call_exit",
            owner=owner,
            call_id=call_id,
            retrying_id=id(retrying),
            final_outcome="exception",
            final_exception=exception_view(exc),
            state_id=id(retry_state) if retry_state is not None else None,
            statistics_attempt_number=retrying.statistics.get("attempt_number"),
        )
        raise

    retry_state = instrumentation.states.get(owner)
    instrumentation.log.add(
        instrumentation.scenario,
        "call",
        "call_exit",
        owner=owner,
        call_id=call_id,
        retrying_id=id(retrying),
        final_outcome="value",
        final_value=json_safe(value),
        state_id=id(retry_state) if retry_state is not None else None,
        statistics_attempt_number=retrying.statistics.get("attempt_number"),
    )
    return value


@dataclass
class ScenarioResult:
    key: str
    title: str
    description: str
    outcomes: list[CallRecord]
    retrying: Retrying | None
    final_value: Any
    retryers: dict[str, Retrying]


def run_success_scenario(log: EventLog, clock: ControlledClock) -> ScenarioResult:
    key = SCENARIO_SUCCESS
    instrumentation = Instrumentation(log, key, clock)

    def business(call_number: int, payload: dict[str, Any]) -> dict[str, Any]:
        if call_number == 1:
            raise DiagnosticError("first real business call fails once")
        return {
            "status": "success",
            "business_call": call_number,
            "payload": payload,
        }

    business_function = recorded_business(instrumentation, "primary", business)
    retrying = build_retrying(
        instrumentation,
        "primary",
        name=key,
        stop=stop_after_attempt(3),
        wait=linear_wait,
        retry=retry_if_exception_type(DiagnosticError),
        error_label="success-scenario",
    )
    payload = {"request_id": "success-A", "pattern": "fail-once-then-success"}
    outcome = run_captured_call(
        instrumentation, "primary", "direct-call-A", retrying, business_function, payload
    )
    return ScenarioResult(
        key=key,
        title="场景一：成功前失败一次",
        description=(
            "第一次真实业务调用抛出 DiagnosticError；第一次失败后执行 after、"
            "等待计划、before_sleep 和记录式 sleep；第二次真实调用成功。"
            "成功结果不再进入 after、wait、stop、before_sleep 或错误回调。"
        ),
        outcomes=[outcome],
        retrying=retrying,
        final_value=outcome.value,
        retryers={"primary": retrying},
    )


def run_exhausted_scenario(log: EventLog, clock: ControlledClock) -> ScenarioResult:
    key = SCENARIO_EXHAUSTED
    instrumentation = Instrumentation(log, key, clock)

    def business(call_number: int, payload: dict[str, Any]) -> None:
        raise DiagnosticError(f"exhausted-B real business call {call_number} failed")

    business_function = recorded_business(instrumentation, "primary", business)
    retrying = build_retrying(
        instrumentation,
        "primary",
        name=key,
        stop=stop_after_attempt(2),
        wait=linear_wait,
        retry=retry_if_exception_type(DiagnosticError),
        error_label="exhausted-B",
    )
    payload = {"request_id": "exhausted-B", "max_attempts": 2}
    outcome = run_captured_call(
        instrumentation, "primary", "direct-call-B", retrying, business_function, payload
    )
    return ScenarioResult(
        key=key,
        title="场景二：两次均失败并耗尽",
        description=(
            "两次真实业务调用都失败。第二次失败后仍计算 wait 计划并运行 after；"
            "stop 判定耗尽后不再增加统计准备值，也不运行 before_sleep/sleep，"
            "而是运行 retry_error_callback；该回调的返回值成为公开调用的最终传出值。"
        ),
        outcomes=[outcome],
        retrying=retrying,
        final_value=outcome.value,
        retryers={"primary": retrying},
    )


def run_active_result_scenario(
    log: EventLog, clock: ControlledClock
) -> ScenarioResult:
    key = SCENARIO_ACTIVE_RESULT
    owner = "iterator"
    instrumentation = Instrumentation(log, key, clock)
    retrying = build_retrying(
        instrumentation,
        owner,
        name=key,
        stop=stop_after_attempt(3),
        wait=linear_wait,
        retry=retry_if_result(
            lambda result: isinstance(result, dict) and result.get("value", 0) < 3
        ),
        error_label="active-result-C",
    )
    call_id = "iterator-active-result"
    instrumentation.call_ids[owner] = call_id
    payload = {"request_id": "active-C", "mode": "iterator-block"}
    log.add(
        key,
        "call",
        "call_enter",
        owner=owner,
        call_id=call_id,
        retrying_id=id(retrying),
        input=json_safe({"payload": payload}),
    )

    last_state: RetryCallState | None = None
    final_value: Any = None
    try:
        for attempt in retrying:
            retry_state = attempt.retry_state
            last_state = retry_state
            instrumentation.states[owner] = retry_state
            round_number = retry_state.attempt_number
            log.add(
                key,
                "iteration",
                "attempt_yield",
                owner=owner,
                **instrumentation.state_fields(owner, retry_state),
            )

            with attempt:
                log.add(
                    key,
                    "business",
                    "business_call_enter",
                    owner=owner,
                    business_call_number=round_number,
                    input=json_safe({"round": round_number, "payload": payload}),
                    **instrumentation.state_fields(owner, retry_state),
                )
                clock.advance(0.04)
                candidate = {"source": "entry_active_set", "value": round_number * 10}
                retry_state.set_result(candidate)
                log.add(
                    key,
                    "business",
                    "active_set_result_inside_context",
                    owner=owner,
                    set_value=json_safe(candidate),
                    **instrumentation.state_fields(owner, retry_state),
                )
                clock.advance(0.01)

            after_context_fields = instrumentation.state_fields(owner, retry_state)
            log.add(
                key,
                "iteration",
                "context_exit_observation",
                owner=owner,
                **after_context_fields,
                observed_after_context=after_context_fields["outcome"],
            )

            business_result = {
                "source": "result_set_after_context",
                "value": round_number,
            }
            retry_state.set_result(business_result)
            log.add(
                key,
                "business",
                "manual_set_result_after_context",
                owner=owner,
                set_value=json_safe(business_result),
                **instrumentation.state_fields(owner, retry_state),
            )

        if last_state is not None and last_state.outcome is not None:
            final_value = last_state.outcome.result()
    except Exception as exc:
        record = CallRecord(
            owner=owner,
            call_id=call_id,
            returned=False,
            value=None,
            exception=exception_view(exc),
            state_id=id(last_state) if last_state is not None else None,
            statistics=dict(retrying.statistics),
        )
        log.add(
            key,
            "call",
            "call_exit",
            owner=owner,
            call_id=call_id,
            retrying_id=id(retrying),
            final_outcome="exception",
            final_exception=record.exception,
            state_id=record.state_id,
            statistics_attempt_number=record.statistics.get("attempt_number"),
        )
        return ScenarioResult(
            key=key,
            title="场景三：迭代入口主动设定结果",
            description=(
                "使用公开迭代器入口。业务块在入口写入候选结果；"
                "AttemptManager 正常退出时会写入 None，因此在 with 块后按公开模式"
                "再次 set_result，重试谓词看到的是后者。"
            ),
            outcomes=[record],
            retrying=retrying,
            final_value=None,
            retryers={owner: retrying},
        )

    record = CallRecord(
        owner=owner,
        call_id=call_id,
        returned=True,
        value=final_value,
        exception=None,
        state_id=id(last_state) if last_state is not None else None,
        statistics=dict(retrying.statistics),
    )
    log.add(
        key,
        "call",
        "call_exit",
        owner=owner,
        call_id=call_id,
        retrying_id=id(retrying),
        final_outcome="value",
        final_value=json_safe(final_value),
        state_id=record.state_id,
        statistics_attempt_number=record.statistics.get("attempt_number"),
    )
    return ScenarioResult(
        key=key,
        title="场景三：迭代入口主动设定结果",
        description=(
            "使用公开迭代器入口。业务块在入口写入候选结果；"
            "AttemptManager 正常退出时会写入 None，因此在 with 块后按公开模式"
            "再次 set_result，重试谓词看到的是后者。"
        ),
        outcomes=[record],
        retrying=retrying,
        final_value=final_value,
        retryers={owner: retrying},
    )


def run_nested_scenario(log: EventLog, clock: ControlledClock) -> ScenarioResult:
    key = SCENARIO_NESTED
    instrumentation = Instrumentation(log, key, clock)

    def inner_business(call_number: int, payload: dict[str, Any]) -> dict[str, Any]:
        if call_number in (1, 2):
            raise NestedInnerError(f"inner invocation 1 real call {call_number} fails")
        if call_number == 3:
            raise NestedInnerError(
                "inner invocation 2 first real call fails (global business call 3)"
            )
        return {
            "owner": "inner-business",
            "global_business_call": call_number,
            "payload": payload,
        }

    inner_function = recorded_business(
        instrumentation, "inner", inner_business, work_seconds=0.03
    )
    inner = build_retrying(
        instrumentation,
        "inner",
        name="inner-nested-retryer",
        stop=stop_after_attempt(2),
        wait=linear_wait,
        retry=retry_if_exception_type(NestedInnerError),
        error_mode="raise_last",
        error_label="inner-exhausted-raises-last",
    )

    def outer_business(call_number: int, payload: dict[str, Any]) -> Any:
        return run_propagating_call(
            instrumentation,
            "inner",
            f"inner-invocation-{call_number}",
            inner,
            inner_function,
            payload,
        )

    outer_function = recorded_business(
        instrumentation, "outer", outer_business, work_seconds=0.02
    )
    outer = build_retrying(
        instrumentation,
        "outer",
        name="outer-nested-retryer",
        stop=stop_after_attempt(2),
        wait=linear_wait,
        retry=retry_if_exception_type(NestedInnerError),
        error_label="outer-not-exhausted",
    )
    payload = {"request_id": "nested-1", "depth": 2}
    outcome = run_captured_call(
        instrumentation, "outer", "outer-top-call", outer, outer_function, payload
    )
    return ScenarioResult(
        key=key,
        title="对照 A：两个互相嵌套的重试器",
        description=(
            "外层每次真实动作调用一次内层 Retrying。第一次外层动作中的内层耗尽并由"
            "其错误回调抛出最后异常，外层因此重试；第二次外层动作再次调用同一个内层"
            "实例。内层 4 次业务调用属于两个内层调用，不能计入外层动作；外层真实业务"
            "动作只有 2 次。"
        ),
        outcomes=[outcome],
        retrying=outer,
        final_value=outcome.value,
        retryers={"outer": outer, "inner": inner},
    )


def run_shared_instance_scenario(
    log: EventLog, clock: ControlledClock
) -> ScenarioResult:
    key = SCENARIO_SHARED
    instrumentation = Instrumentation(log, key, clock)
    local_attempts = {"A": 0, "B": 0}

    def shared_business(
        global_call_number: int, payload: dict[str, str]
    ) -> dict[str, Any]:
        call_name = payload["call"]
        local_attempts[call_name] += 1
        local_attempt = local_attempts[call_name]
        if call_name == "A":
            if local_attempt == 1:
                raise SharedInstanceError("same instance call A local attempt 1 fails")
            return {
                "call": "A",
                "local_attempt": local_attempt,
                "global_business_call": global_call_number,
            }
        raise SharedInstanceError(
            f"same instance call B local attempt {local_attempt} fails"
        )

    shared_function = recorded_business(instrumentation, "shared", shared_business)
    shared = build_retrying(
        instrumentation,
        "shared",
        name="same-retrying-instance",
        stop=stop_after_attempt(2),
        wait=wait_fixed(0.1),
        retry=retry_if_exception_type(SharedInstanceError),
        error_label="shared-call-B",
    )
    call_a = run_captured_call(
        instrumentation,
        "shared",
        "shared-call-A",
        shared,
        shared_function,
        {"call": "A"},
    )
    call_b = run_captured_call(
        instrumentation,
        "shared",
        "shared-call-B",
        shared,
        shared_function,
        {"call": "B"},
    )
    return ScenarioResult(
        key=key,
        title="对照 B：同一重试实例的两次独立调用",
        description=(
            "同一个 Retrying 对象顺序执行两次公开调用。每次 __call__ 都新建 "
            "RetryCallState 并由 begin() 清空统计；业务函数的全局调用序号继续增长，"
            "但回调看到的 attempt_number 和统计在第二次调用开始时重新从 1 开始。"
        ),
        outcomes=[call_a, call_b],
        retrying=shared,
        final_value=call_b.value,
        retryers={"shared": shared},
    )


def run_all(log: EventLog, clock: ControlledClock) -> list[ScenarioResult]:
    return [
        run_success_scenario(log, clock),
        run_exhausted_scenario(log, clock),
        run_active_result_scenario(log, clock),
        run_nested_scenario(log, clock),
        run_shared_instance_scenario(log, clock),
    ]


def events_for(log: EventLog, scenario: str) -> list[dict[str, Any]]:
    return [event for event in log.events if event["scenario"] == scenario]


def callback_sequence(
    events: list[dict[str, Any]], owner: str | None = None
) -> list[tuple[Any, ...]]:
    return [
        (
            event["callback"],
            event["attempt_number"],
            event.get("statistics_attempt_number"),
            event.get("planned_sleep"),
        )
        for event in events
        if event.get("kind") == "callback"
        and (owner is None or event.get("owner") == owner)
    ]


def close_enough(actual: Any, expected: float, tolerance: float = 1e-9) -> bool:
    try:
        return abs(float(actual) - expected) <= tolerance
    except (TypeError, ValueError):
        return False


def verify_diagnostics(
    log: EventLog, results: list[ScenarioResult]
) -> list[dict[str, Any]]:
    by_key = {result.key: result for result in results}
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: Any = "") -> None:
        checks.append(
            {"name": name, "passed": bool(passed), "detail": json_safe(detail)}
        )

    tenacity_path = Path(tenacity.__file__).resolve()
    check(
        "使用仓库当前公开 Tenacity 源码",
        tenacity_path.parent == REPOSITORY_ROOT / "tenacity",
        str(tenacity_path),
    )

    success_events = events_for(log, SCENARIO_SUCCESS)
    success_callbacks = callback_sequence(success_events, "primary")
    expected_success_callbacks = [
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
    ]
    check(
        "场景一回调编号与时序符合源码实际顺序",
        success_callbacks == expected_success_callbacks,
        success_callbacks,
    )
    check(
        "场景一发生两次真实业务调用和一次记录 sleep",
        sum(
            event.get("action") == "business_call_enter"
            and event.get("owner") == "primary"
            for event in success_events
        )
        == 2
        and sum(event.get("action") == "sleep" for event in success_events) == 1,
    )
    success_before_sleep = next(
        event for event in success_events if event.get("callback") == "before_sleep"
    )
    success_sleep = next(
        event for event in success_events if event.get("action") == "sleep"
    )
    check(
        "场景一 before_sleep 的状态编号与统计准备值不同",
        success_before_sleep["attempt_number"] == 1
        and success_before_sleep["statistics_attempt_number"] == 2
        and close_enough(success_before_sleep.get("planned_sleep"), 0.1),
        {
            "callback_attempt": success_before_sleep["attempt_number"],
            "statistics_attempt": success_before_sleep["statistics_attempt_number"],
            "planned_sleep": success_before_sleep.get("planned_sleep"),
        },
    )
    check(
        "场景一 sleep 时状态已进入第二次尝试且 outcome 已清空",
        success_sleep["attempt_number"] == 2
        and success_sleep["statistics_attempt_number"] == 2
        and success_sleep.get("outcome") is None
        and close_enough(success_sleep.get("planned_sleep"), 0.1),
        success_sleep,
    )
    success_record = by_key[SCENARIO_SUCCESS].outcomes[0]
    check(
        "场景一调用方收到第二次业务调用的成功值",
        success_record.returned
        and success_record.value["business_call"] == 2
        and by_key[SCENARIO_SUCCESS].retrying.statistics["attempt_number"] == 2,
        {"value": success_record.value, "statistics": success_record.statistics},
    )
    check(
        "场景一没有错误回调，也没有最终成功 attempt 2 的 after",
        not any(
            event.get("callback") == "retry_error_callback"
            for event in success_events
        )
        and not any(
            event.get("callback") == "after" and event["attempt_number"] == 2
            for event in success_events
        ),
    )

    exhausted_events = events_for(log, SCENARIO_EXHAUSTED)
    exhausted_callbacks = callback_sequence(exhausted_events, "primary")
    expected_exhausted_callbacks = [
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
        ("after", 2, 2, None),
        ("retry_error_callback", 2, 2, 0.2),
    ]
    check(
        "场景二耗尽路径保留两次 after 和一次错误回调",
        exhausted_callbacks == expected_exhausted_callbacks,
        exhausted_callbacks,
    )
    wait_plans = [
        event.get("planned_sleep")
        for event in exhausted_events
        if event.get("action") == "wait_strategy"
    ]
    check(
        "场景二最后一次失败仍产生 0.2 计划等待，但没有对应睡前事件或 sleep",
        len(wait_plans) == 2
        and close_enough(wait_plans[0], 0.1)
        and close_enough(wait_plans[1], 0.2)
        and sum(
            event.get("callback") == "before_sleep"
            for event in exhausted_events
        )
        == 1
        and sum(event.get("action") == "sleep" for event in exhausted_events) == 1,
        wait_plans,
    )
    error_event = next(
        event
        for event in exhausted_events
        if event.get("callback") == "retry_error_callback"
    )
    exhausted_record = by_key[SCENARIO_EXHAUSTED].outcomes[0]
    check(
        "场景二错误回调观察到候选等待但 next_action 为空，返回值成为最终传出",
        error_event["attempt_number"] == 2
        and error_event["statistics_attempt_number"] == 2
        and close_enough(error_event.get("upcoming_sleep"), 0.2)
        and error_event.get("next_action_sleep") is None
        and exhausted_record.returned
        and exhausted_record.value["callback_attempt_number"] == 2
        and exhausted_record.value["last_error"]["type"] == "DiagnosticError",
        {
            "error_event": error_event,
            "final_value": exhausted_record.value,
        },
    )

    active_events = events_for(log, SCENARIO_ACTIVE_RESULT)
    active_callbacks = callback_sequence(active_events, "iterator")
    expected_active_callbacks = [
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
        ("after", 2, 2, None),
        ("before_sleep", 2, 3, 0.2),
        ("before", 3, 3, None),
    ]
    check(
        "场景三迭代结果重试序列正确",
        active_callbacks == expected_active_callbacks,
        active_callbacks,
    )
    entry_values = [
        event.get("set_value", {}).get("value")
        for event in active_events
        if event.get("action") == "active_set_result_inside_context"
    ]
    context_values = [
        (event.get("observed_after_context") or {}).get("value")
        for event in active_events
        if event.get("action") == "context_exit_observation"
    ]
    manual_values = [
        event.get("set_value", {}).get("value")
        for event in active_events
        if event.get("action") == "manual_set_result_after_context"
    ]
    check(
        "场景三入口候选结果被上下文退出写入的 None 覆盖，随后显式结果生效",
        entry_values == [10, 20, 30]
        and context_values == [None, None, None]
        and manual_values == [1, 2, 3]
        and by_key[SCENARIO_ACTIVE_RESULT].final_value["value"] == 3,
        {
            "entry_values": entry_values,
            "context_values": context_values,
            "manual_values": manual_values,
        },
    )
    active_sleeps = [
        (event.get("attempt_number"), event.get("planned_sleep"))
        for event in active_events
        if event.get("action") == "sleep"
    ]
    check(
        "场景三两次可控 sleep 的状态编号分别为 2 和 3",
        active_sleeps == [(2, 0.1), (3, 0.2)],
        active_sleeps,
    )

    nested_events = events_for(log, SCENARIO_NESTED)
    outer_callbacks = callback_sequence(nested_events, "outer")
    inner_callbacks = callback_sequence(nested_events, "inner")
    expected_outer = [
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
    ]
    expected_inner = [
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
        ("after", 2, 2, None),
        ("retry_error_callback", 2, 2, 0.2),
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
    ]
    check(
        "嵌套场景外层只记录两次外层动作的回调",
        outer_callbacks == expected_outer,
        outer_callbacks,
    )
    check(
        "嵌套场景同一内层实例的第二次调用重置状态与统计",
        inner_callbacks == expected_inner,
        inner_callbacks,
    )
    check(
        "嵌套计数不串层：外层业务 2 次、内层业务 4 次、外层 sleep 1 次、内层 sleep 2 次",
        sum(
            event.get("action") == "business_call_enter"
            and event.get("owner") == "outer"
            for event in nested_events
        )
        == 2
        and sum(
            event.get("action") == "business_call_enter"
            and event.get("owner") == "inner"
            for event in nested_events
        )
        == 4
        and sum(
            event.get("action") == "sleep" and event.get("owner") == "outer"
            for event in nested_events
        )
        == 1
        and sum(
            event.get("action") == "sleep" and event.get("owner") == "inner"
            for event in nested_events
        )
        == 2,
    )
    inner_state_ids = {
        event.get("state_id")
        for event in nested_events
        if event.get("kind") == "callback" and event.get("owner") == "inner"
    }
    outer_state_ids = {
        event.get("state_id")
        for event in nested_events
        if event.get("kind") == "callback" and event.get("owner") == "outer"
    }
    inner_call_exits = [
        event
        for event in nested_events
        if event.get("kind") == "call" and event.get("owner") == "inner"
        and event.get("action") == "call_exit"
    ]
    nested_record = by_key[SCENARIO_NESTED].outcomes[0]
    check(
        "嵌套状态按调用拥有：内层两次调用两个 state，外层一次调用一个 state",
        len(inner_state_ids) == 2
        and len(outer_state_ids) == 1
        and [event.get("final_outcome") for event in inner_call_exits]
        == ["exception", "value"]
        and nested_record.returned
        and nested_record.value["global_business_call"] == 4,
        {
            "inner_state_ids": sorted(inner_state_ids),
            "outer_state_ids": sorted(outer_state_ids),
            "inner_call_exits": [
                {
                    "call_id": event.get("call_id"),
                    "final_outcome": event.get("final_outcome"),
                    "error": event.get("final_exception"),
                }
                for event in inner_call_exits
            ],
            "outer_final": nested_record.value,
        },
    )

    shared_events = events_for(log, SCENARIO_SHARED)
    shared_callbacks = callback_sequence(shared_events, "shared")
    expected_shared = [
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
        ("before", 1, 1, None),
        ("after", 1, 1, None),
        ("before_sleep", 1, 2, 0.1),
        ("before", 2, 2, None),
        ("after", 2, 2, None),
        ("retry_error_callback", 2, 2, 0.1),
    ]
    check(
        "同一重试实例两次独立调用的编号各自从 1 开始",
        shared_callbacks == expected_shared,
        shared_callbacks,
    )
    shared_call_enters = [
        event
        for event in shared_events
        if event.get("kind") == "call" and event.get("action") == "call_enter"
    ]
    shared_state_ids = {
        event.get("state_id")
        for event in shared_events
        if event.get("kind") == "callback" and event.get("owner") == "shared"
    }
    shared_result = by_key[SCENARIO_SHARED]
    check(
        "同一 Retrying 实例被复用，但两次调用拥有不同 RetryCallState",
        len(shared_call_enters) == 2
        and len({event.get("retrying_id") for event in shared_call_enters}) == 1
        and shared_call_enters[0].get("retrying_id")
        == id(shared_result.retrying)
        and len(shared_state_ids) == 2
        and shared_result.outcomes[0].returned
        and shared_result.outcomes[0].value["call"] == "A"
        and shared_result.outcomes[1].returned
        and shared_result.outcomes[1].value["kind"]
        == "retry_error_callback_final_value",
        {
            "retrying_id": id(shared_result.retrying),
            "call_enter_retrying_ids": [
                event.get("retrying_id") for event in shared_call_enters
            ],
            "state_ids": sorted(shared_state_ids),
        },
    )

    return checks


def md_cell(value: Any, limit: int = 120) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (dict, list, tuple, set)):
        text = json.dumps(value, ensure_ascii=False, default=repr)
    else:
        text = str(value)
    text = text.replace("|", "\\|").replace("\r", " ").replace("\n", "<br>")
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(md_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


def outcome_cell(event: dict[str, Any]) -> str:
    outcome = event.get("outcome")
    if not outcome:
        return "—"
    attempt = outcome.get("attempt_number")
    if outcome.get("status") == "exception":
        error = outcome.get("error") or {}
        return f"异常#{attempt}: {error.get('type')}: {error.get('message')}"
    value = outcome.get("value")
    return f"结果#{attempt}: {json.dumps(value, ensure_ascii=False, default=repr)}"


def event_detail_cell(event: dict[str, Any]) -> str:
    keys = [
        "decision",
        "callback_mode",
        "callback_return",
        "callback_raises",
        "final_value",
        "final_exception",
        "exception",
        "set_value",
        "observed_after_context",
        "business_call_number",
        "call_id",
        "state_id",
        "retrying_id",
    ]
    parts: list[str] = []
    for key in keys:
        if key in event and event[key] is not None:
            parts.append(f"{key}={md_cell(event[key], 80)}")
    return "；".join(parts)


def event_table(events: list[dict[str, Any]]) -> str:
    rows: list[list[Any]] = []
    for event in events:
        planned = event.get("planned_sleep")
        if planned is None:
            planned = event.get("next_action_sleep")
        rows.append(
            [
                event["seq"],
                f"+{event.get('virtual_elapsed', 0):.3f}",
                event["action"],
                event.get("callback") or "",
                event.get("owner", ""),
                event.get("attempt_number", ""),
                event.get("statistics_attempt_number", ""),
                outcome_cell(event),
                planned if planned is not None else "—",
                event_detail_cell(event),
            ]
        )
    return md_table(
        [
            "#",
            "虚拟时钟",
            "真实动作",
            "回调/策略",
            "归属",
            "rs.attempt",
            "stats.attempt",
            "outcome",
            "计划睡眠",
            "关键数据",
        ],
        rows,
    )


def ownership_table(events: list[dict[str, Any]]) -> str:
    owners = sorted({event.get("owner", "") for event in events if event.get("owner")})
    rows: list[list[Any]] = []
    for owner in owners:
        owner_events = [event for event in events if event.get("owner") == owner]
        callback_counts = {
            name: sum(
                event.get("kind") == "callback" and event.get("callback") == name
                for event in owner_events
            )
            for name in ["before", "after", "before_sleep", "retry_error_callback"]
        }
        rows.append(
            [
                owner,
                sorted(
                    {
                        event.get("retrying_id")
                        for event in owner_events
                        if event.get("retrying_id") is not None
                    }
                ),
                len(
                    {
                        event.get("state_id")
                        for event in owner_events
                        if event.get("state_id") is not None
                    }
                ),
                sum(
                    event.get("action") == "business_call_enter"
                    for event in owner_events
                ),
                callback_counts["before"],
                callback_counts["after"],
                callback_counts["before_sleep"],
                callback_counts["retry_error_callback"],
                sum(event.get("action") == "sleep" for event in owner_events),
                sorted(
                    {
                        event.get("call_id")
                        for event in owner_events
                        if event.get("call_id")
                    }
                ),
            ]
        )
    return md_table(
        [
            "owner",
            "retrying_id",
            "state 数",
            "真实业务调用",
            "before",
            "after",
            "before_sleep",
            "error_cb",
            "sleep",
            "call_id",
        ],
        rows,
    )


def final_outcome_text(result: ScenarioResult) -> str:
    if result.key == SCENARIO_ACTIVE_RESULT:
        return f"迭代循环结束后 `retry_state.outcome.result()` = `{md_cell(result.final_value)}`"
    lines: list[str] = []
    for record in result.outcomes:
        if record.returned:
            lines.append(
                f"`{record.call_id}` 正常传出：`{md_cell(record.value, 240)}`"
            )
        else:
            lines.append(
                f"`{record.call_id}` 异常传出：`{md_cell(record.exception, 240)}`"
            )
    return "<br>".join(lines)


def callback_block(events: list[dict[str, Any]], owner: str) -> str:
    sequence = callback_sequence(events, owner)
    text = " → ".join(
        f"{name}(rs={attempt}, stats={stats}, plan={planned})"
        for name, attempt, stats, planned in sequence
    )
    return f"```text\n{text or '（无该 owner 的回调事件）'}\n```"


def render_markdown(
    log: EventLog,
    results: list[ScenarioResult],
    checks: list[dict[str, Any]],
    output_dir: Path,
) -> str:
    passed = sum(1 for check in checks if check["passed"])
    try:
        from importlib.metadata import PackageNotFoundError, version

        tenacity_version = version("tenacity")
    except PackageNotFoundError:
        tenacity_version = "source checkout (metadata unavailable)"

    lines: list[str] = [
        "# Tenacity 回调 attempt_number 口径诊断报告",
        "",
        "## 运行入口与产物",
        "",
        "- 复跑命令：`python diagnostics/callback_timeline.py`",
        "- 模块入口：`python -m diagnostics.callback_timeline`",
        f"- 输出目录：`{output_dir}`",
        "- 原始事件：`events.jsonl`（每行一个真实事件，共 "
        f"{len(log.events)} 条；未为报告补写任何事件）",
        "- 结构化报告：`report.json`",
        f"- Tenacity 版本：`{tenacity_version}`",
        f"- Tenacity 源码：`{Path(tenacity.__file__).resolve()}`",
        f"- Python：`{sys.version.split()[0]}`",
        "- 时钟：替换 `tenacity.time.monotonic` 为可控时钟；记录式 sleep 只推进虚拟时钟，不真实等待。",
        f"- 自动校验：{passed}/{len(checks)} 通过。",
        "",
        "## 核心解释",
        "",
        "1. `before(k)` 发生在第 k 次真实业务调用之前，此时 `RetryCallState.attempt_number=k`，"
        "且 `outcome is None`；调用方传入的原始 `args/kwargs` 一直保存在同一个调用状态中，重试时不会被改写。",
        "2. `after(k)` 只在第 k 次业务结果被 `retry` 判定为需要重试后运行，看到的是刚结束的第 k 次结果；"
        "普通成功结果会直接返回，因此成功的最后一次调用没有 `after`、`before_sleep` 或错误回调。",
        "3. `wait(k)` 给出的是第 k 次结果之后的计划睡眠；它不等于已经发生的 sleep。若 `stop(k)` 判定耗尽，"
        "这个计划仍可能被记录，但不会设置 `next_action`，也不会运行 `before_sleep` 或注入的 sleep。",
        "4. 当决定继续重试时，Tenacity 先执行 `next_action`，把 "
        "`statistics['attempt_number']` 从 k 增加到 k+1；随后才运行 `before_sleep(k)`。"
        "所以同一事件里 `retry_state.attempt_number=k` 而统计值可能是 k+1。",
        "5. `RetryCallState.prepare_for_next_attempt()` 在注入 sleep 前清空 outcome 并把状态编号增到 k+1；"
        "因此 sleep 事件观察到的是“下一次准备状态”，但第 k+1 次真实业务调用尚未发生。",
        "6. 耗尽且配置了 `retry_error_callback` 时，错误回调看到的是最后一次已完成尝试 N；"
        "它的返回值会作为 `Retrying.__call__` 的最终返回值。没有该回调时才会抛出 `RetryError`（或按 `reraise` 抛出原异常）。",
        "7. 每个直接 `Retrying(...)` 调用拥有独立的 `RetryCallState`；同一 `Retrying` 实例两次调用会在 `begin()` "
        "清空统计并重新从 1 计数。嵌套重试器的内部尝试属于内层调用，不能累加为外层真实动作。",
        "",
        "## 统一口径表",
        "",
        md_table(
            ["观察点", "rs.attempt_number", "stats.attempt_number", "outcome", "后续真实动作"],
            [
                ["before(k)", "k", "k", "None", "执行第 k 次业务函数"],
                ["业务函数入口/返回或异常", "k", "k", "返回后由 Retrying 写入", "进入 retry 判定"],
                ["after(k)", "k（刚完成）", "k", "第 k 次真实结果", "计算 wait 和 stop"],
                ["wait(k)", "k", "k", "第 k 次真实结果", "得到 planned_sleep"],
                ["stop 决定继续", "k", "k → k+1", "第 k 次真实结果", "设置 next_action 并运行 before_sleep"],
                ["before_sleep(k)", "k", "k+1", "第 k 次真实结果", "调用记录式 sleep"],
                ["sleep 记录", "k+1（prepare 后）", "k+1", "None", "下一轮 before(k+1)"],
                ["stop 决定耗尽", "N", "N", "第 N 次真实结果", "error_callback 返回值或抛 RetryError"],
                ["非重试成功", "N", "N", "成功值", "直接把 outcome.result() 返回调用方"],
            ],
        ),
        "",
    ]

    for index, result in enumerate(results, start=1):
        scenario_events = events_for(log, result.key)
        lines.extend(
            [
                f"## {index}. {result.title}",
                "",
                result.description,
                "",
                f"**最终传出**：{final_outcome_text(result)}",
                "",
                "**回调编号序列**",
                "",
            ]
        )
        owners = sorted({event.get("owner", "primary") for event in scenario_events})
        for owner in owners:
            owner_callbacks = [
                event
                for event in scenario_events
                if event.get("kind") == "callback" and event.get("owner") == owner
            ]
            if owner_callbacks:
                lines.append(f"owner=`{owner}`：")
                lines.append("")
                lines.append(callback_block(scenario_events, owner))
                lines.append("")
        lines.extend(
            [
                "**所有权计数**",
                "",
                ownership_table(scenario_events),
                "",
                "**完整原始事件时间线**",
                "",
                event_table(scenario_events),
                "",
            ]
        )

    lines.extend(
        [
            "## 自动校验",
            "",
            md_table(
                ["结果", "校验项", "证据"],
                [
                    ["PASS" if check["passed"] else "FAIL", check["name"], check["detail"]]
                    for check in checks
                ],
            ),
            "",
            "## 复跑验证",
            "",
            "```powershell",
            "python diagnostics/callback_timeline.py",
            "python -m diagnostics.callback_timeline --output-dir diagnostics/output",
            "python -m diagnostics --output-dir diagnostics/output",
            "```",
            "",
            "脚本退出码为 0 表示上述不变量全部通过；退出码为 1 表示时间线与预期口径不一致。"
            "`events.jsonl` 可直接用 `Get-Content diagnostics/output/events.jsonl | ConvertFrom-Json` 或 "
            "`python -c \"import json; ...\"` 复查。",
            "",
        ]
    )
    return "\n".join(lines)


def write_report_artifacts(
    output_dir: Path,
    log: EventLog,
    results: list[ScenarioResult],
    checks: list[dict[str, Any]],
    markdown: str,
) -> tuple[Path, Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    events_path = output_dir / "events.jsonl"
    report_md_path = output_dir / "report.md"
    report_json_path = output_dir / "report.json"

    with events_path.open("w", encoding="utf-8", newline="\n") as handle:
        for event in log.events:
            handle.write(json.dumps(event, ensure_ascii=False, default=repr) + "\n")

    report_md_path.write_text(markdown, encoding="utf-8", newline="\n")

    try:
        from importlib.metadata import PackageNotFoundError, version

        tenacity_version = version("tenacity")
    except PackageNotFoundError:
        tenacity_version = "source checkout (metadata unavailable)"

    report_data = {
        "command": "python diagnostics/callback_timeline.py",
        "tenacity_version": tenacity_version,
        "tenacity_file": str(Path(tenacity.__file__).resolve()),
        "python_version": sys.version,
        "clock_start": CLOCK_START,
        "event_count": len(log.events),
        "checks": checks,
        "scenarios": [
            {
                "key": result.key,
                "title": result.title,
                "description": result.description,
                "final_value": json_safe(result.final_value),
                "outcomes": [
                    {
                        "owner": record.owner,
                        "call_id": record.call_id,
                        "returned": record.returned,
                        "value": json_safe(record.value),
                        "exception": record.exception,
                        "state_id": record.state_id,
                        "statistics": json_safe(record.statistics),
                    }
                    for record in result.outcomes
                ],
            }
            for result in results
        ],
        "events": log.events,
    }
    report_json_path.write_text(
        json.dumps(report_data, ensure_ascii=False, indent=2, default=repr),
        encoding="utf-8",
        newline="\n",
    )
    return events_path, report_md_path, report_json_path


def main(output_dir: Path = DEFAULT_OUTPUT_DIR) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    clock = ControlledClock()
    log = EventLog(clock)
    with patch("tenacity.time.monotonic", side_effect=clock.monotonic):
        results = run_all(log, clock)
    checks = verify_diagnostics(log, results)
    markdown = render_markdown(log, results, checks, output_dir)
    events_path, report_md_path, report_json_path = write_report_artifacts(
        output_dir, log, results, checks, markdown
    )
    passed = sum(1 for check in checks if check["passed"])
    print(f"events: {events_path} ({len(log.events)} records)")
    print(f"report: {report_md_path}")
    print(f"json:   {report_json_path}")
    print(f"checks: {passed}/{len(checks)} passed")
    if passed != len(checks):
        for check in checks:
            if not check["passed"]:
                print(f"FAIL: {check['name']} :: {check['detail']}")
        return 1
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record and verify Tenacity callback attempt-number timing."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for events.jsonl, report.md, and report.json.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    raise SystemExit(main(args.output_dir))
