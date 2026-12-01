# Copyright 2016–2021 Julien Danjou
# Copyright 2016 Joshua Harlow
# Copyright 2013-2014 Ray Holder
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
import abc
import inspect
import typing

from tenacity import retry_base
from tenacity._utils import override
from tenacity.retry import retry_all as sync_retry_all, retry_any as sync_retry_any

if typing.TYPE_CHECKING:
    from tenacity import RetryCallState


class async_retry_base(retry_base):
    """Abstract base class for async retry strategies."""

    @abc.abstractmethod
    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        pass

    @override
    def __and__(  # type: ignore[override]
        self, other: "RetryBaseT"
    ) -> "retry_all":
        return retry_all(self, other)

    @override
    def __rand__(  # type: ignore[misc,override]
        self, other: "RetryBaseT"
    ) -> "retry_all":
        return retry_all(other, self)

    @override
    def __or__(  # type: ignore[override]
        self, other: "RetryBaseT"
    ) -> "retry_any":
        return retry_any(self, other)

    @override
    def __ror__(  # type: ignore[misc,override]
        self, other: "RetryBaseT"
    ) -> "retry_any":
        return retry_any(other, self)


RetryBaseT = (
    retry_base
    | async_retry_base
    | typing.Callable[["RetryCallState"], bool | typing.Awaitable[bool]]
)


class retry_if_exception(async_retry_base):
    """Retry strategy that retries if an exception verifies a predicate."""

    def __init__(
        self,
        predicate: typing.Callable[[BaseException], typing.Awaitable[bool] | bool],
    ) -> None:
        self.predicate = predicate

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        if retry_state.outcome is None:
            raise RuntimeError("__call__() called before outcome was set")

        if retry_state.outcome.failed:
            exception = retry_state.outcome.exception()
            if exception is None:
                raise RuntimeError("outcome failed but the exception is None")
            result = self.predicate(exception)
            if inspect.isawaitable(result):
                return await result
            return result
        return False


class retry_if_result(async_retry_base):
    """Retries if the result verifies a predicate."""

    def __init__(
        self,
        predicate: typing.Callable[[typing.Any], typing.Awaitable[bool] | bool],
    ) -> None:
        self.predicate = predicate

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        if retry_state.outcome is None:
            raise RuntimeError("__call__() called before outcome was set")

        if not retry_state.outcome.failed:
            result = self.predicate(retry_state.outcome.result())
            if inspect.isawaitable(result):
                return await result
            return result
        return False


class retry_any(async_retry_base):
    """Retries if any of the retries condition is valid."""

    def __init__(self, *retries: "RetryBaseT") -> None:
        self.retries = retries

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        return await _run_retry_rule(self, retry_state)

    @override
    def __ror__(  # type: ignore[misc,override]
        self, other: "RetryBaseT"
    ) -> "retry_any":
        if isinstance(other, retry_any):
            return retry_any(*other.retries, *self.retries)
        return retry_any(other, *self.retries)


class retry_all(async_retry_base):
    """Retries if all the retries condition are valid."""

    def __init__(self, *retries: "RetryBaseT") -> None:
        self.retries = retries

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        return await _run_retry_rule(self, retry_state)

    @override
    def __rand__(  # type: ignore[misc,override]
        self, other: "RetryBaseT"
    ) -> "retry_all":
        if isinstance(other, retry_all):
            return retry_all(*other.retries, *self.retries)
        return retry_all(other, *self.retries)


async def _run_retry_rule(
    rule: "RetryBaseT",
    retry_state: "RetryCallState",
) -> bool:
    """Evaluate a retry rule asynchronously, preserving short-circuiting.

    Both sync and async composites are traversed here. This is what allows an
    ``AsyncRetrying`` to accept a composite built from the synchronous module
    even when some of its children are asynchronous.
    """
    if isinstance(rule, (sync_retry_any, retry_any)):
        for child in rule.retries:
            if await _run_retry_rule(child, retry_state):
                return True
        return False

    if isinstance(rule, (sync_retry_all, retry_all)):
        for child in rule.retries:
            if not await _run_retry_rule(child, retry_state):
                return False
        return True

    result: typing.Any = rule(retry_state)
    if inspect.isawaitable(result):
        result = await result
    return bool(result)
