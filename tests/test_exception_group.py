# Copyright 2026 Julien Danjou
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for the retry_if_exception_group strategy."""

import builtins
import sys
import typing as t

import pytest

from tenacity import (
    RetryCallState,
    RetryError,
    Retrying,
    retry_always,
    retry_if_exception_group,
    retry_if_exception_type,
    stop_after_attempt,
)

pytestmark = pytest.mark.skipif(
    sys.version_info < (3, 11), reason="ExceptionGroup requires Python 3.11+"
)

# Fetched dynamically so this module stays importable and type-checkable on
# Python 3.10, where every test here is skipped anyway.
_ExceptionGroup: t.Any = getattr(builtins, "ExceptionGroup", None)


class TransientError(Exception):
    """Leaf error that the leaf rules consider worth retrying."""


class PermanentError(Exception):
    """Leaf error that must veto any further attempt."""


def make_groups() -> tuple[TransientError, t.Any, t.Any]:
    """Build two look-alike groups sharing one leaf exception instance.

    Both groups carry the same kinds of leaves (transient errors) except
    that the second one hides one extra permanent leaf, and both nested
    branches contain the *same* TransientError instance.
    """
    shared = TransientError("shared leaf")
    retryable = _ExceptionGroup(
        "retryable",
        [
            TransientError("first"),
            _ExceptionGroup("nested", [shared, TransientError("tail")]),
        ],
    )
    vetoed = _ExceptionGroup(
        "vetoed",
        [
            TransientError("first"),
            _ExceptionGroup(
                "nested",
                [shared, PermanentError("veto"), TransientError("unseen")],
            ),
        ],
    )
    return shared, retryable, vetoed


class RecordingLeafRule:
    """Leaf predicate recording every member it is asked about."""

    def __init__(self) -> None:
        self.seen: list[BaseException] = []

    def __call__(self, exc: BaseException) -> bool:
        self.seen.append(exc)
        return isinstance(exc, TransientError)


class ScriptedCall:
    """Plays back a scripted outcome (raise or return) per attempt."""

    def __init__(self, *outcomes: t.Any) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self) -> t.Any:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def make_retrying(
    leaf: t.Any,
    aggregate: t.Literal["all", "any"] = "all",
    **kwargs: t.Any,
) -> Retrying:
    kwargs.setdefault("stop", stop_after_attempt(5))
    kwargs.setdefault("sleep", lambda _seconds: None)
    return Retrying(retry=retry_if_exception_group(leaf, aggregate=aggregate), **kwargs)


def test_retryable_group_retries_once_then_succeeds() -> None:
    shared, retryable, _ = make_groups()
    rule = RecordingLeafRule()
    call = ScriptedCall(retryable, "ok")

    result = make_retrying(rule)(call)

    assert result == "ok"
    assert call.calls == 2  # retried exactly once before succeeding
    nested = retryable.exceptions[1]
    # Every leaf was visited, depth-first: nothing short-circuited because
    # all leaves turned out retryable.
    assert rule.seen == [retryable.exceptions[0], shared, nested.exceptions[1]]
    # The shared instance really is the same object inside the group.
    assert nested.exceptions[0] is shared


def test_retryable_group_with_existing_type_rule() -> None:
    _, retryable, _ = make_groups()
    call = ScriptedCall(retryable, "ok")

    result = make_retrying(retry_if_exception_type(TransientError))(call)

    assert result == "ok"
    assert call.calls == 2


def test_permanent_leaf_vetoes_retry_and_group_propagates() -> None:
    shared, _, vetoed = make_groups()
    rule = RecordingLeafRule()
    call = ScriptedCall(vetoed, "unreachable")

    with pytest.raises(_ExceptionGroup) as exc_info:
        make_retrying(rule)(call)

    assert exc_info.value is vetoed  # the original group object, untouched
    assert call.calls == 1  # the veto stopped any further attempt
    nested = vetoed.exceptions[1]
    # Short-circuit: members after the permanent leaf were never inspected.
    assert rule.seen == [vetoed.exceptions[0], shared, nested.exceptions[1]]
    assert nested.exceptions[2] not in rule.seen
    # Members, nesting and traceback are preserved for the caller.
    assert exc_info.value.exceptions[1] is nested
    assert nested.exceptions[0] is shared
    assert exc_info.value.__traceback__ is not None


def test_permanent_leaf_vetoes_retry_with_existing_type_rule() -> None:
    _, _, vetoed = make_groups()
    call = ScriptedCall(vetoed, "unreachable")

    with pytest.raises(_ExceptionGroup) as exc_info:
        make_retrying(retry_if_exception_type(TransientError))(call)

    assert exc_info.value is vetoed
    assert call.calls == 1


def test_plain_transient_error_is_retried() -> None:
    transient = TransientError("boom")
    rule = RecordingLeafRule()
    call = ScriptedCall(transient, "ok")

    assert make_retrying(rule)(call) == "ok"
    assert call.calls == 2
    assert rule.seen == [transient]


def test_plain_permanent_error_is_not_retried() -> None:
    permanent = PermanentError("boom")
    call = ScriptedCall(permanent, "unreachable")

    with pytest.raises(PermanentError) as exc_info:
        make_retrying(RecordingLeafRule())(call)

    assert exc_info.value is permanent
    assert call.calls == 1


def test_single_member_group_follows_leaf_rule() -> None:
    only = TransientError("only")
    group = _ExceptionGroup("single", [only])
    rule = RecordingLeafRule()
    call = ScriptedCall(group, "ok")

    assert make_retrying(rule)(call) == "ok"
    assert call.calls == 2
    assert rule.seen == [only]

    permanent_group = _ExceptionGroup("single", [PermanentError("only")])
    call = ScriptedCall(permanent_group, "unreachable")
    with pytest.raises(_ExceptionGroup) as exc_info:
        make_retrying(RecordingLeafRule())(call)
    assert exc_info.value is permanent_group
    assert call.calls == 1


def test_aggregate_any_retries_if_one_leaf_is_retryable() -> None:
    mixed = _ExceptionGroup("mixed", [PermanentError("p"), TransientError("t")])
    call = ScriptedCall(mixed, "ok")

    retrying = make_retrying(retry_if_exception_type(TransientError), aggregate="any")

    assert retrying(call) == "ok"
    assert call.calls == 2


def test_exhausted_retries_raise_retry_error_with_group_attached() -> None:
    _, retryable, _ = make_groups()
    events: list[tuple[str, int]] = []

    def after(retry_state: RetryCallState) -> None:
        events.append(("after", retry_state.attempt_number))

    def before_sleep(retry_state: RetryCallState) -> None:
        events.append(("before_sleep", retry_state.attempt_number))

    retrying = make_retrying(
        retry_if_exception_type(TransientError),
        stop=stop_after_attempt(2),
        after=after,
        before_sleep=before_sleep,
    )
    call = ScriptedCall(retryable, retryable, retryable)

    with pytest.raises(RetryError) as exc_info:
        retrying(call)

    assert exc_info.value.last_attempt.exception() is retryable
    assert call.calls == 2
    assert events == [("after", 1), ("before_sleep", 1), ("after", 2)]


def test_exhausted_retries_reraise_original_group() -> None:
    _, retryable, _ = make_groups()
    retrying = make_retrying(
        retry_if_exception_type(TransientError),
        stop=stop_after_attempt(2),
        reraise=True,
    )
    call = ScriptedCall(retryable, retryable, retryable)

    with pytest.raises(_ExceptionGroup) as exc_info:
        retrying(call)

    assert exc_info.value is retryable
    assert call.calls == 2


def test_exhausted_retries_error_callback_gets_group_state() -> None:
    _, retryable, _ = make_groups()
    seen: list[BaseException | None] = []

    def callback(retry_state: RetryCallState) -> str:
        assert retry_state.outcome is not None
        seen.append(retry_state.outcome.exception())
        return "fallback"

    retrying = make_retrying(
        retry_if_exception_type(TransientError),
        stop=stop_after_attempt(2),
        retry_error_callback=callback,
    )
    call = ScriptedCall(retryable, retryable, retryable)

    assert retrying(call) == "fallback"
    assert seen == [retryable]


def test_leaf_rule_error_propagates_immediately() -> None:
    _, retryable, _ = make_groups()

    def broken_rule(exc: BaseException) -> bool:
        raise RuntimeError("leaf rule exploded")

    call = ScriptedCall(retryable, "unreachable")

    with pytest.raises(RuntimeError, match="leaf rule exploded"):
        make_retrying(broken_rule)(call)

    assert call.calls == 1


def test_invalid_configuration() -> None:
    with pytest.raises(ValueError, match="aggregate"):
        retry_if_exception_group(lambda exc: True, aggregate=t.cast(t.Any, "some"))
    with pytest.raises(TypeError, match="leaf"):
        retry_if_exception_group(t.cast(t.Any, object()))
    with pytest.raises(TypeError, match="leaf"):
        retry_if_exception_group(t.cast(t.Any, retry_always))
