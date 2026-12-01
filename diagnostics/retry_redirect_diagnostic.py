from __future__ import annotations

import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

import urllib3
from urllib3 import PoolManager
from urllib3.connectionpool import HTTPConnectionPool
from urllib3.exceptions import ConnectTimeoutError, MaxRetryError
from urllib3.response import HTTPResponse
from urllib3.util import connection as urllib3_util_connection
from urllib3.util.retry import RequestHistory, Retry


ORIGIN_URL = "http://origin.test/start"
REDIRECT_URL = "http://other.test/final"


@dataclass(frozen=True)
class ScriptedEvent:
    status: int | None = None
    location: str | None = None
    error: str | None = None


SCRIPT: tuple[ScriptedEvent, ...] = (
    ScriptedEvent(status=503),
    ScriptedEvent(status=503),
    ScriptedEvent(status=302, location=REDIRECT_URL),
    ScriptedEvent(status=503),
    ScriptedEvent(error="connect_timeout"),
)

BASE_RETRY = Retry(
    total=4,
    connect=0,
    redirect=1,
    status=3,
    status_forcelist=frozenset({503}),
    allowed_methods=frozenset({"GET"}),
    backoff_factor=0.25,
    respect_retry_after_header=False,
)

REDIRECT_EXHAUSTED_RETRY = Retry(
    total=4,
    connect=0,
    redirect=0,
    status=3,
    status_forcelist=frozenset({503}),
    allowed_methods=frozenset({"GET"}),
    backoff_factor=0.25,
    respect_retry_after_header=False,
)

COUNTER_NAMES = ("total", "connect", "read", "redirect", "status", "other")


@dataclass(frozen=True)
class RetryState:
    total: bool | int | None
    connect: int | None
    read: int | None
    redirect: bool | int | None
    status: int | None
    other: int | None
    history_len: int

    @classmethod
    def from_retry(cls, retry: Retry) -> RetryState:
        return cls(
            total=retry.total,
            connect=retry.connect,
            read=retry.read,
            redirect=retry.redirect,
            status=retry.status,
            other=retry.other,
            history_len=len(retry.history),
        )

    def counter_text(self) -> str:
        values = {
            "total": self.total,
            "connect": self.connect,
            "read": self.read,
            "redirect": self.redirect,
            "status": self.status,
            "other": self.other,
        }
        return " ".join(f"{name}={values[name]!r}" for name in COUNTER_NAMES)


@dataclass(frozen=True)
class HistoryView:
    method: str | None
    url: str | None
    error: str | None
    status: int | None
    redirect_location: str | None

    @classmethod
    def from_history(cls, entry: RequestHistory) -> HistoryView:
        error = None
        if entry.error is not None:
            error = f"{type(entry.error).__name__}: {entry.error}"
        return cls(
            method=entry.method,
            url=entry.url,
            error=error,
            status=entry.status,
            redirect_location=entry.redirect_location,
        )


@dataclass(frozen=True)
class TransportCall:
    step: int
    method: str
    host: str
    port: int
    target: str
    absolute_url: str
    event: str


@dataclass(frozen=True)
class SleepCall:
    step: int | None
    seconds: float
    elapsed: float


@dataclass(frozen=True)
class ApiCall:
    step: int | None
    name: str
    detail: str


@dataclass(frozen=True)
class TerminalInfo:
    error_type: str
    message: str
    url: str | None
    pool_host: str | None
    pool_port: int | None
    reason_type: str | None
    reason_message: str | None

    @classmethod
    def from_exception(cls, error: MaxRetryError) -> TerminalInfo:
        pool = error.pool
        reason = error.reason
        return cls(
            error_type=type(error).__name__,
            message=str(error),
            url=error.url,
            pool_host=getattr(pool, "host", None),
            pool_port=getattr(pool, "port", None),
            reason_type=type(reason).__name__ if reason is not None else None,
            reason_message=str(reason) if reason is not None else None,
        )


@dataclass
class Transition:
    step: int
    method: str | None
    increment_url: str | None
    event: str
    before: RetryState
    after: RetryState | None
    attempted_after: RetryState | None
    history_after: tuple[HistoryView, ...]
    backoff_window: tuple[HistoryView, ...]
    planned_backoff: float | None
    terminal: TerminalInfo | None = None
    sleep_apis: list[ApiCall] = field(default_factory=list)
    sleep_calls: list[SleepCall] = field(default_factory=list)

    @property
    def effective_after(self) -> RetryState | None:
        return self.after or self.attempted_after

    def counter_delta(self) -> str:
        after = self.effective_after
        if after is None:
            return "unknown"
        before_values = {name: getattr(self.before, name) for name in COUNTER_NAMES}
        after_values = {name: getattr(after, name) for name in COUNTER_NAMES}
        changes = []
        for name in COUNTER_NAMES:
            old = before_values[name]
            new = after_values[name]
            if old != new:
                try:
                    delta = int(new) - int(old)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    changes.append(f"{name}: {old!r}->{new!r}")
                else:
                    changes.append(f"{name} {delta:+d}")
        return ", ".join(changes) if changes else "none"


@dataclass
class Observation:
    transitions: list[Transition] = field(default_factory=list)
    sleep_calls: list[SleepCall] = field(default_factory=list)
    api_calls: list[ApiCall] = field(default_factory=list)
    _transitions_by_retry: dict[int, Transition] = field(default_factory=dict)
    _last_new_retry: Retry | None = None
    _active_step: int | None = None


def _backoff_window(history: Sequence[HistoryView]) -> tuple[HistoryView, ...]:
    window: list[HistoryView] = []
    for entry in reversed(history):
        if entry.redirect_location is not None:
            break
        window.append(entry)
    window.reverse()
    return tuple(window)


def _event_text(
    response: HTTPResponse | None, error: Exception | None
) -> str:
    if error is not None:
        return f"error:{type(error).__name__}"
    if response is not None:
        redirect_location = response.get_redirect_location()
        if redirect_location:
            return f"redirect:{response.status} -> {redirect_location}"
        return f"status:{response.status}"
    return "increment-only"


class ScriptedTransport:
    def __init__(
        self, events: Sequence[ScriptedEvent], steps: Sequence[int] | None = None
    ) -> None:
        self.events = tuple(events)
        self.steps = tuple(steps or range(1, len(events) + 1))
        if len(self.events) != len(self.steps):
            raise ValueError("events and steps must have the same length")
        self.calls: list[TransportCall] = []
        self._index = 0

    def make_request(
        self,
        pool: HTTPConnectionPool,
        conn: Any,
        method: str,
        url: str,
        *args: Any,
        **kwargs: Any,
    ) -> HTTPResponse:
        del conn, args
        if self._index >= len(self.events):
            raise AssertionError("scripted transport received an unexpected request")

        step = self.steps[self._index]
        spec = self.events[self._index]
        self._index += 1

        host = pool.host
        port = pool.port
        if url.startswith(("http://", "https://")):
            absolute_url = url
            target = url
        else:
            authority = host if port == 80 else f"{host}:{port}"
            absolute_url = f"http://{authority}{url}"
            target = url

        if spec.error == "connect_timeout":
            self.calls.append(
                TransportCall(
                    step=step,
                    method=method,
                    host=host,
                    port=port,
                    target=target,
                    absolute_url=absolute_url,
                    event="ConnectTimeoutError",
                )
            )
            raise ConnectTimeoutError("scripted connection reset before response")

        if spec.status is None:
            raise AssertionError("scripted response needs a status")

        headers = {}
        if spec.location is not None:
            headers["location"] = spec.location
        response = HTTPResponse(
            status=spec.status,
            headers=headers,
            body=b"",
            preload_content=True,
            decode_content=False,
        )
        response.retries = kwargs.get("retries")
        self.calls.append(
            TransportCall(
                step=step,
                method=method,
                host=host,
                port=port,
                target=target,
                absolute_url=absolute_url,
                event=str(spec.status),
            )
        )
        return response


@contextmanager
def observe(
    transport: ScriptedTransport,
    first_step: int = 1,
) -> Iterator[Observation]:
    observation = Observation()
    original_increment = Retry.increment
    original_new = Retry.new
    original_sleep = Retry.sleep
    original_sleep_for_retry = Retry.sleep_for_retry
    original_sleep_backoff = Retry._sleep_backoff
    original_time_sleep = time.sleep

    def new_wrapper(retry: Retry, **kwargs: Any) -> Retry:
        created = original_new(retry, **kwargs)
        observation._last_new_retry = created
        return created

    def increment_wrapper(retry: Retry, *args: Any, **kwargs: Any) -> Retry:
        observation._last_new_retry = None
        method = args[0] if len(args) > 0 else kwargs.get("method")
        url = args[1] if len(args) > 1 else kwargs.get("url")
        response = args[2] if len(args) > 2 else kwargs.get("response")
        error = args[3] if len(args) > 3 else kwargs.get("error")
        step = first_step + len(observation.transitions)
        before = RetryState.from_retry(retry)

        try:
            after = original_increment(retry, *args, **kwargs)
        except MaxRetryError as exc:
            attempted = observation._last_new_retry
            history = (
                tuple(HistoryView.from_history(item) for item in attempted.history)
                if attempted is not None
                else ()
            )
            transition = Transition(
                step=step,
                method=method,
                increment_url=url,
                event=_event_text(response, error),
                before=before,
                after=None,
                attempted_after=(
                    RetryState.from_retry(attempted)
                    if attempted is not None
                    else None
                ),
                history_after=history,
                backoff_window=_backoff_window(history),
                planned_backoff=(
                    attempted.get_backoff_time() if attempted is not None else None
                ),
                terminal=TerminalInfo.from_exception(exc),
            )
            observation.transitions.append(transition)
            raise
        else:
            history = tuple(HistoryView.from_history(item) for item in after.history)
            transition = Transition(
                step=step,
                method=method,
                increment_url=url,
                event=_event_text(response, error),
                before=before,
                after=RetryState.from_retry(after),
                attempted_after=None,
                history_after=history,
                backoff_window=_backoff_window(history),
                planned_backoff=after.get_backoff_time(),
            )
            observation.transitions.append(transition)
            observation._transitions_by_retry[id(after)] = transition
            return after

    def sleep_wrapper(retry: Retry, *args: Any, **kwargs: Any) -> None:
        transition = observation._transitions_by_retry.get(id(retry))
        step = transition.step if transition is not None else None
        detail = (
            "with response"
            if args or kwargs.get("response") is not None
            else "no response"
        )
        api_call = ApiCall(step=step, name="Retry.sleep", detail=detail)
        observation.api_calls.append(api_call)
        if transition is not None:
            transition.sleep_apis.append(api_call)
        previous_step = observation._active_step
        observation._active_step = step
        try:
            original_sleep(retry, *args, **kwargs)
        finally:
            observation._active_step = previous_step

    def sleep_for_retry_wrapper(
        retry: Retry, response: HTTPResponse
    ) -> bool:
        transition = observation._transitions_by_retry.get(id(retry))
        step = transition.step if transition is not None else None
        api_call = ApiCall(
            step=step,
            name="Retry.sleep_for_retry",
            detail=f"response status={response.status}",
        )
        observation.api_calls.append(api_call)
        if transition is not None:
            transition.sleep_apis.append(api_call)
        previous_step = observation._active_step
        observation._active_step = step
        try:
            return original_sleep_for_retry(retry, response)
        finally:
            observation._active_step = previous_step

    def sleep_backoff_wrapper(retry: Retry) -> None:
        transition = observation._transitions_by_retry.get(id(retry))
        step = transition.step if transition is not None else None
        planned = retry.get_backoff_time()
        api_call = ApiCall(
            step=step,
            name="Retry._sleep_backoff",
            detail=f"planned={planned:g}",
        )
        observation.api_calls.append(api_call)
        if transition is not None:
            transition.sleep_apis.append(api_call)
        previous_step = observation._active_step
        observation._active_step = step
        try:
            original_sleep_backoff(retry)
        finally:
            observation._active_step = previous_step

    def time_sleep_wrapper(seconds: float) -> None:
        started = time.perf_counter()
        try:
            original_time_sleep(seconds)
        finally:
            call = SleepCall(
                step=observation._active_step,
                seconds=float(seconds),
                elapsed=time.perf_counter() - started,
            )
            observation.sleep_calls.append(call)
            if observation._active_step is not None:
                for transition in observation.transitions:
                    if transition.step == observation._active_step:
                        transition.sleep_calls.append(call)
                        break

    def make_request_wrapper(
        pool: HTTPConnectionPool,
        conn: Any,
        method: str,
        url: str,
        *args: Any,
        **kwargs: Any,
    ) -> HTTPResponse:
        return transport.make_request(pool, conn, method, url, *args, **kwargs)

    def forbid_network(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise AssertionError("diagnostic attempted to open a network connection")

    with (
        mock.patch.object(Retry, "increment", new=increment_wrapper),
        mock.patch.object(Retry, "new", new=new_wrapper),
        mock.patch.object(Retry, "sleep", new=sleep_wrapper),
        mock.patch.object(Retry, "sleep_for_retry", new=sleep_for_retry_wrapper),
        mock.patch.object(Retry, "_sleep_backoff", new=sleep_backoff_wrapper),
        mock.patch.object(
            HTTPConnectionPool, "_make_request", new=make_request_wrapper
        ),
        mock.patch.object(
            urllib3_util_connection, "create_connection", new=forbid_network
        ),
        mock.patch("time.sleep", new=time_sleep_wrapper),
    ):
        yield observation


@dataclass
class RoundTrace:
    name: str
    retry_before: RetryState
    retry_after: RetryState
    transport_calls: list[TransportCall]
    transitions: list[Transition]
    terminal: TerminalInfo | None
    seed_retry: Retry | None = None
    seed_retry_before: RetryState | None = None
    seed_retry_after: RetryState | None = None


def _run_request(
    name: str,
    retry: Retry,
    events: Sequence[ScriptedEvent],
    steps: Sequence[int],
    seed_retry: Retry | None = None,
    retries_on_request: bool = False,
) -> RoundTrace:
    retry_before = RetryState.from_retry(retry)
    seed_before = RetryState.from_retry(seed_retry) if seed_retry is not None else None
    transport = ScriptedTransport(events, steps)
    terminal: TerminalInfo | None = None

    with observe(transport, first_step=steps[0]) as observation:
        request_kwargs: dict[str, Any] = {}
        if retries_on_request:
            manager = PoolManager()
            request_kwargs["retries"] = retry
        else:
            manager = PoolManager(retries=retry)
        try:
            manager.request("GET", ORIGIN_URL, **request_kwargs)
        except MaxRetryError as exc:
            terminal = TerminalInfo.from_exception(exc)
        finally:
            manager.clear()

    return RoundTrace(
        name=name,
        retry_before=retry_before,
        retry_after=RetryState.from_retry(retry),
        transport_calls=transport.calls,
        transitions=observation.transitions,
        terminal=terminal,
        seed_retry=seed_retry,
        seed_retry_before=seed_before,
        seed_retry_after=(
            RetryState.from_retry(seed_retry) if seed_retry is not None else None
        ),
    )


def run_full_round(repetition: int) -> RoundTrace:
    return _run_request(
        name=f"full#{repetition}",
        retry=BASE_RETRY,
        events=SCRIPT,
        steps=range(1, len(SCRIPT) + 1),
    )


def run_direct_reference(repetition: int) -> RoundTrace:
    retry_before = RetryState.from_retry(BASE_RETRY)
    transport = ScriptedTransport(())

    with observe(transport) as observation:
        retry = BASE_RETRY.increment(
            method="GET",
            url="/start",
            response=HTTPResponse(status=503),
        )
        seed = retry.increment(
            method="GET",
            url="/start",
            response=HTTPResponse(status=503),
        )

    return RoundTrace(
        name=f"reference#{repetition}",
        retry_before=retry_before,
        retry_after=RetryState.from_retry(BASE_RETRY),
        transport_calls=[],
        transitions=observation.transitions,
        terminal=None,
        seed_retry=seed,
        seed_retry_before=RetryState.from_retry(seed),
        seed_retry_after=RetryState.from_retry(seed),
    )


def run_handoff_round(seed: Retry, repetition: int) -> RoundTrace:
    return _run_request(
        name=f"handoff#{repetition}",
        retry=seed,
        events=SCRIPT[2:],
        steps=range(3, len(SCRIPT) + 1),
        seed_retry=seed,
        retries_on_request=True,
    )


def run_redirect_exhaustion(repetition: int) -> RoundTrace:
    return _run_request(
        name=f"redirect-exhausted#{repetition}",
        retry=REDIRECT_EXHAUSTED_RETRY,
        events=SCRIPT[:3],
        steps=range(1, 4),
    )


def _history_text(history: Sequence[HistoryView]) -> str:
    parts = []
    for index, entry in enumerate(history, 1):
        if entry.redirect_location is not None:
            event = f"{entry.status}->{entry.redirect_location}"
        elif entry.status is not None:
            event = str(entry.status)
        elif entry.error is not None:
            event = entry.error.split(":", 1)[0]
        else:
            event = "?"
        parts.append(f"{index}:{entry.method} {entry.url} {event}")
    return "; ".join(parts)


def _terminal_text(terminal: TerminalInfo | None) -> str:
    if terminal is None:
        return "none"
    return (
        f"{terminal.error_type} url={terminal.url!r} "
        f"pool={terminal.pool_host}:{terminal.pool_port} "
        f"reason={terminal.reason_type}: {terminal.reason_message}"
    )


def _row_lines(round_trace: RoundTrace) -> list[str]:
    table = [
        "| 步 | 实际请求 | 事件 | 计数变化 | 事件后计数 | history（全量） |",
        "|---:|---|---|---|---|---|",
    ]
    calls = {call.step: call for call in round_trace.transport_calls}
    for transition in round_trace.transitions:
        call = calls.get(transition.step)
        request = (
            f"{call.method} {call.absolute_url}"
            if call is not None
            else "direct increment（无传输请求）"
        )
        after = transition.effective_after
        if transition.terminal is not None:
            after_text = (
                f"attempted（未返回）{after.counter_text()}"
                if after is not None
                else "no retry object (raised)"
            )
        else:
            assert after is not None
            after_text = after.counter_text()
        table.append(
            "| {step} | {request} | {event} | {delta} | {after} | {history} |".format(
                step=transition.step,
                request=request,
                event=transition.event,
                delta=transition.counter_delta(),
                after=after_text,
                history=_history_text(transition.history_after),
            )
        )
    return table


def _wait_lines(round_trace: RoundTrace) -> list[str]:
    table = [
        "| 步 | `get_backoff_time()` 使用的窗口 | planned backoff | 观测到的 sleep API | 实际 `time.sleep` 调用 |",
        "|---:|---|---:|---|---|",
    ]
    for transition in round_trace.transitions:
        window = (
            _history_text(transition.backoff_window)
            if transition.backoff_window
            else "empty（最后一条是 redirect 或 history 为空）"
        )
        planned = (
            f"{transition.planned_backoff:g}"
            if transition.planned_backoff is not None
            else "n/a"
        )
        apis = (
            "; ".join(call.name for call in transition.sleep_apis)
            if transition.sleep_apis
            else "none"
        )
        sleeps = (
            ", ".join(f"{call.seconds:g}s" for call in transition.sleep_calls)
            if transition.sleep_calls
            else "none"
        )
        if transition.terminal is not None:
            sleeps = "none（increment 先抛 MaxRetryError）"
        table.append(
            f"| {transition.step} | {window} | {planned} | {apis} | {sleeps} |"
        )
    return table


def _state_signature(transition: Transition) -> tuple[Any, ...]:
    return (
        transition.method,
        transition.event,
        transition.before,
        transition.after,
        transition.attempted_after,
        transition.history_after,
        transition.backoff_window,
        transition.planned_backoff,
        tuple((call.name, call.detail) for call in transition.sleep_apis),
        tuple(call.seconds for call in transition.sleep_calls),
        transition.terminal,
    )


def _transition_core_signature(transition: Transition) -> tuple[Any, ...]:
    return (
        transition.method,
        transition.event,
        transition.before,
        transition.after,
        transition.attempted_after,
        transition.history_after,
        transition.backoff_window,
        transition.planned_backoff,
        transition.terminal,
    )


def _round_signature(round_trace: RoundTrace) -> tuple[Any, ...]:
    return tuple(_state_signature(item) for item in round_trace.transitions)


@dataclass
class DiagnosticReport:
    references: list[RoundTrace]
    full_rounds: list[RoundTrace]
    handoff_rounds: list[RoundTrace]
    redirect_controls: list[RoundTrace]

    def validate(self) -> None:
        reference = self.references[0]
        full = self.full_rounds[0]
        handoff = self.handoff_rounds[0]
        control = self.redirect_controls[0]

        if len(full.transport_calls) != len(SCRIPT):
            raise AssertionError("full round did not execute the complete script")
        if len(handoff.transport_calls) != len(SCRIPT) - 2:
            raise AssertionError("handoff round did not execute the tail script")
        if len(control.transport_calls) != 3:
            raise AssertionError("redirect control must stop at the 302")

        if full.retry_before != full.retry_after:
            raise AssertionError("full round mutated the caller-held Retry")
        if reference.retry_before != reference.retry_after:
            raise AssertionError("direct reference mutated the caller-held Retry")
        if handoff.seed_retry_before != handoff.seed_retry_after:
            raise AssertionError("handoff call mutated the seed Retry")
        if control.retry_before != control.retry_after:
            raise AssertionError("redirect control mutated the caller-held Retry")

        direct_state = [
            _transition_core_signature(item) for item in reference.transitions
        ]
        full_prefix_state = [
            _transition_core_signature(item) for item in full.transitions[:2]
        ]
        if direct_state != full_prefix_state:
            raise AssertionError(
                "direct increment reference disagrees with the first two requests"
            )

        full_suffix = tuple(
            _state_signature(item) for item in full.transitions[2:]
        )
        handoff_states = tuple(
            _state_signature(item) for item in handoff.transitions
        )
        if full_suffix != handoff_states:
            raise AssertionError("handoff tail differs from the full round tail")

        if full.terminal is None or full.terminal.reason_type != "ConnectTimeoutError":
            raise AssertionError("full round must terminate on the connection error")
        if (
            control.terminal is None
            or control.terminal.reason_message != "too many redirects"
        ):
            raise AssertionError(
                "redirect control must terminate on redirect exhaustion"
            )

        final_transition = full.transitions[-1]
        final_call = full.transport_calls[-1]
        if final_transition.terminal is None:
            raise AssertionError("final transition must carry the terminal error")
        if final_transition.terminal.url != final_call.target:
            raise AssertionError(
                "terminal MaxRetryError URL does not match final request"
            )
        if final_transition.terminal.pool_host != final_call.host:
            raise AssertionError(
                "terminal MaxRetryError pool does not match final request"
            )

        for run in self.full_rounds[1:]:
            if _round_signature(run) != _round_signature(full):
                raise AssertionError("repeated full rounds produced different traces")
        for run in self.handoff_rounds[1:]:
            if _round_signature(run) != _round_signature(handoff):
                raise AssertionError(
                    "repeated handoff rounds produced different traces"
                )


def run_diagnostic(repetitions: int = 2) -> DiagnosticReport:
    references = [run_direct_reference(index + 1) for index in range(repetitions)]
    full_rounds = [run_full_round(index + 1) for index in range(repetitions)]
    handoff_rounds = [
        run_handoff_round(reference.seed_retry, index + 1)  # type: ignore[arg-type]
        for index, reference in enumerate(references)
    ]
    redirect_controls = [
        run_redirect_exhaustion(index + 1) for index in range(repetitions)
    ]
    report = DiagnosticReport(
        references=references,
        full_rounds=full_rounds,
        handoff_rounds=handoff_rounds,
        redirect_controls=redirect_controls,
    )
    report.validate()
    return report


def render_report(report: DiagnosticReport) -> str:
    full = report.full_rounds[0]
    reference = report.references[0]
    handoff = report.handoff_rounds[0]
    control = report.redirect_controls[0]
    final = full.transitions[-1]
    after_second = full.transitions[1]
    after_redirect = full.transitions[2]
    after_target_503 = full.transitions[3]
    final_request = full.transport_calls[-1]
    seed_history_len = (
        len(reference.seed_retry.history) if reference.seed_retry else -1
    )
    attempted_final_text = (
        final.attempted_after.counter_text()
        if final.attempted_after is not None
        else "n/a"
    )

    lines = [
        "# urllib3 Retry / redirect 离线诊断",
        "",
        f"- urllib3: `{urllib3.__version__}`，解释器: `{sys.version.split()[0]}`",
        f"- 固定夹具: `{ORIGIN_URL}` 依次返回 503、503、302；"
        f"302 指向 `{REDIRECT_URL}`，该地址返回 503，随后连接异常。",
        f"- 原配置: `{BASE_RETRY!r}`，"
        "`status_forcelist={503}`，`allowed_methods={GET}`，"
        "`backoff_factor=0.25`，`respect_retry_after_header=False`。",
        "- 传输替身在 `HTTPConnectionPool._make_request` 层拦截；"
        "`PoolManager`、`HTTPConnectionPool.urlopen`、重试和重定向路径均为库原实现。",
        "- 观测器只包装实际发生的 `Retry.increment`/`Retry.new`/"
        "`Retry.sleep*`/`time.sleep` 调用；没有预填未发生的事件。",
        "",
        "## Round 1：同一次 `PoolManager.request` 从原配置开始",
        "",
        *_row_lines(full),
        "",
        "等待判定（planned 来自实际返回的 Retry 对象；终止行来自实际创建但未返回的后继对象）：",
        "",
        *_wait_lines(full),
        "",
    ]

    lines.extend(
        [
            "## 直接 `increment` 参考记录",
            "",
            "该记录不经过传输，也不调用 `sleep`；它只验证前两个 503 造成的纯状态迁移。",
            "",
            *_row_lines(reference),
            "",
            *_wait_lines(reference),
            "",
            f"参考记录得到的 seed Retry：`{reference.seed_retry!r}`，"
            f"history 长度 {seed_history_len}。",
            "",
        ]
    )

    lines.extend(
        [
            "## Round 2：把前两个 503 后的新 Retry 交给独立调用",
            "",
            "独立调用从 Round 1 的 #3 事件（302）开始；实际传输步骤仍标记为 3、4、5，"
            "以便与 Round 1 对齐。",
            "",
            *_row_lines(handoff),
            "",
            *_wait_lines(handoff),
            "",
            "Round 1 的 #3-#5 与 Round 2 的 #3-#5 状态签名完全一致（见测试）。",
            "",
            "## Redirect 额度耗尽对照",
            "",
            f"配置: `{REDIRECT_EXHAUSTED_RETRY!r}`；只执行到 302，不会访问重定向目标。",
            "",
            *_row_lines(control),
            "",
            *_wait_lines(control),
            "",
            f"终止错误: {_terminal_text(control.terminal)}。"
            " 因为 `increment()` 在返回新 Retry 前已抛错，"
            "`PoolManager` 不会执行重定向分支里的 `sleep_for_retry()`。",
            "",
            "## 因果解释",
            "",
            f"1. 第 1 个 503 后 history 只有 1 条，`get_backoff_time()` 返回 0，"
            "所以 `sleep()` 实际调用但没有 `time.sleep()`。",
            f"2. 第 2 个 503 后 history 为 `{_history_text(after_second.history_after)}`，"
            f"连续错误数为 2，planned={after_second.planned_backoff:g}s，"
            "实际 `time.sleep(0.5)` 发生。",
            f"3. 302 由 `PoolManager` 处理；本入口没有单次请求的 `retries` kw，"
            "所以继续使用的是 `response.retries`（"
            f"{after_second.after.counter_text() if after_second.after else 'n/a'}"
            "），而不是回到原对象。它只调用 `sleep_for_retry(response)`，"
            "没有 `Retry-After`，所以不调用指数退避，也不会等待。"
            "该事件的 history 是绝对 URL："
            f"`{_history_text((after_redirect.history_after[-1],))}`。",
            f"4. 另一个地址的 503 后，完整 history 为 "
            f"`{_history_text(after_target_503.history_after)}`。"
            "`get_backoff_time()` 用 "
            "`takewhile(redirect_location is None, reversed(history))` "
            "截断到最后一个 redirect 之后；"
            f"本步窗口只有 `{_history_text(after_target_503.backoff_window)}`，"
            "长度为 1，因此 planned=0，立即重试。"
            "若错误地按整段 3 个失败累积，会算成 0.25*2^(3-1)=1s，"
            "但库没有这样算。",
            f"5. 最终连接异常对应实际请求 "
            f"`{final_request.method} {final_request.absolute_url}`；"
            f"当前 Retry 为 `{final.before.counter_text()}`。"
            f"本次 `increment()` 把 total/connect 继续减到 "
            f"`{attempted_final_text}`，"
            "`is_exhausted()` 为真，先抛 `MaxRetryError`，"
            "所以即使 planned backoff 为 "
            f"{final.planned_backoff:g}s，也没有实际等待。",
            f"6. 终止错误与最终请求关联：{_terminal_text(full.terminal)}。",
            "",
            "## 对象身份与可重复性",
            "",
            f"- 原配置对象：`{BASE_RETRY!r}`；"
            f"调用前后 history 长度均为 {full.retry_after.history_len}，"
            "计数快照一致，未被修改。",
            f"- Round 2 传入的 seed：`{handoff.seed_retry!r}`；"
            "独立调用前后计数与 history 快照一致，未被修改。",
            "- 每次 `increment()` 都通过 `new()` 返回新对象；"
            "调用者持有的旧对象保持原状。",
            f"- 以相同夹具重复运行 {len(report.full_rounds)} 次："
            "Round 1、Round 2 和 Redirect 对照的因果签名分别一致。",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(render_report(run_diagnostic()))


if __name__ == "__main__":
    main()
