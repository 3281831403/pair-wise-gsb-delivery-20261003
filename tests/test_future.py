from __future__ import annotations

import asyncio
import queue
import sys
import threading
import traceback
import types
from typing import TYPE_CHECKING, Any

import pytest

from pykka import Future, Timeout, get_all

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from pytest_mock import MockerFixture

    from tests.types import Runtime


def run_async(coroutine: Any) -> Any:
    loop = asyncio.new_event_loop()
    f = asyncio.ensure_future(coroutine, loop=loop)
    return loop.run_until_complete(f)


def test_base_future_get_is_not_implemented() -> None:
    future: Future[Any] = Future()

    with pytest.raises(NotImplementedError):
        future.get()


def test_base_future_set_is_not_implemented() -> None:
    future: Future[Any] = Future()

    with pytest.raises(NotImplementedError):
        future.set(None)


def test_base_future_set_exception_is_not_implemented() -> None:
    future: Future[Any] = Future()

    with pytest.raises(NotImplementedError):
        future.set_exception(None)


def test_set_multiple_times_fails(
    future: Future[int],
) -> None:
    future.set(0)

    with pytest.raises(Exception):  # noqa: B017, PT011
        future.set(0)


def test_get_all_blocks_until_all_futures_are_available(
    futures: list[Future[int]],
) -> None:
    futures[0].set(0)
    futures[1].set(1)
    futures[2].set(2)

    result = get_all(futures)

    assert result == [0, 1, 2]


def test_get_all_raises_timeout_if_not_all_futures_are_available(
    futures: list[Future[int]],
) -> None:
    futures[0].set(0)
    futures[1].set(1)
    # futures[2] has not been set

    with pytest.raises(Timeout):
        get_all(futures, timeout=0)


def test_get_all_can_be_called_multiple_times(
    futures: list[Future[int]],
) -> None:
    futures[0].set(0)
    futures[1].set(1)
    futures[2].set(2)

    result1 = get_all(futures)
    result2 = get_all(futures)

    assert result1 == result2


def test_future_in_future_works(runtime: Runtime) -> None:
    inner_future = runtime.future_class()
    inner_future.set("foo")

    outer_future = runtime.future_class()
    outer_future.set(inner_future)

    assert outer_future.get().get() == "foo"


def test_get_raises_exception_with_full_traceback(runtime: Runtime) -> None:
    exc_class_get = None
    exc_class_set = None
    exc_instance_get = None
    exc_instance_set = None
    exc_traceback_get = None
    exc_traceback_set = None
    future = runtime.future_class()

    try:
        raise NameError("foo")  # noqa: TRY301
    except NameError:
        exc_class_set, exc_instance_set, exc_traceback_set = sys.exc_info()
        future.set_exception()

    # We could move to another thread at this point

    try:
        future.get()
    except NameError:
        exc_class_get, exc_instance_get, exc_traceback_get = sys.exc_info()

    assert exc_class_set == exc_class_get
    assert exc_instance_set == exc_instance_get

    exc_traceback_list_set = list(reversed(traceback.extract_tb(exc_traceback_set)))
    exc_traceback_list_get = list(reversed(traceback.extract_tb(exc_traceback_get)))

    # All frames from the first traceback should be included in the
    # traceback from the future.get() reraise
    assert len(exc_traceback_list_set) < len(exc_traceback_list_get)
    for i, frame in enumerate(exc_traceback_list_set):
        assert frame == exc_traceback_list_get[i]


def test_future_supports_await_syntax(
    future: Future[int],
) -> None:
    async def get_value() -> int:
        return await future

    future.set(1)
    assert run_async(get_value()) == 1


def test_future_supports_yield_from_syntax(
    future: Future[int],
) -> None:
    @types.coroutine
    def get_value() -> Generator[None, None, int]:
        val = yield from future
        return val

    future.set(1)
    assert run_async(get_value()) == 1


def test_get_hook_is_only_called_once_even_if_result_is_none(
    future: Future[int],
    mocker: MockerFixture,
) -> None:
    hook_func = mocker.Mock(return_value=None)
    future.set_get_hook(hook_func)

    assert future.get(timeout=0) is None
    assert future.get(timeout=0) is None
    assert hook_func.call_count == 1


def test_set_is_not_allowed_on_future_with_get_hook(
    future: Future[int],
    mocker: MockerFixture,
) -> None:
    hook_func = mocker.Mock(return_value=123)
    future.set_get_hook(hook_func)

    with pytest.raises(queue.Full):
        future.set(456)

    assert future.get(timeout=0) == 123
    assert hook_func.call_count == 1


def test_set_exception_is_not_allowed_on_future_with_get_hook(
    future: Future[int],
    mocker: MockerFixture,
) -> None:
    hook_func = mocker.Mock(return_value=123)
    future.set_get_hook(hook_func)

    try:
        raise RuntimeError("failure")  # noqa: TRY301
    except RuntimeError:
        with pytest.raises(queue.Full):
            future.set_exception()

    assert future.get(timeout=0) == 123
    assert hook_func.call_count == 1


def test_set_hook_is_not_allowed_on_future_with_result(
    future: Future[int],
) -> None:
    future.set(123)

    with pytest.raises(queue.Full):
        future.set_get_hook(lambda timeout: 456)

    assert future.get(timeout=0) == 123


def test_filter_excludes_items_not_matching_predicate(
    future: Future[Iterable[int]],
) -> None:
    filtered = future.filter(lambda x: x > 10)
    future.set([1, 3, 5, 7, 9, 11, 13, 15, 17, 19])

    assert filtered.get(timeout=0) == [11, 13, 15, 17, 19]


def test_filter_on_noniterable(
    future: Future[int],
) -> None:
    filtered = future.filter(lambda x: x > 10)  # type: ignore  # noqa: PGH003
    future.set(1)

    with pytest.raises(TypeError):
        filtered.get(timeout=0)  # pyright: ignore[reportUnknownMemberType]


def test_filter_preserves_the_timeout_kwarg(
    future: Future[Iterable[int]],
) -> None:
    filtered = future.filter(lambda x: x > 10)

    with pytest.raises(Timeout):
        filtered.get(timeout=0)


def test_filter_reuses_result_if_called_multiple_times(
    future: Future[Iterable[int]],
    mocker: MockerFixture,
) -> None:
    raise_on_reuse_func = mocker.Mock(side_effect=[False, True, Exception])

    filtered = future.filter(raise_on_reuse_func)
    future.set([1, 2])

    assert filtered.get(timeout=0) == [2]
    assert filtered.get(timeout=0) == [2]  # First result is reused
    assert filtered.get(timeout=0) == [2]  # First result is reused


def test_join_combines_multiple_futures_into_one(
    futures: list[Future[int]],
) -> None:
    joined = futures[0].join(futures[1], futures[2])
    futures[0].set(0)
    futures[1].set(1)
    futures[2].set(2)

    assert joined.get(timeout=0) == [0, 1, 2]


def test_join_preserves_timeout_kwarg(
    futures: list[Future[int]],
) -> None:
    joined = futures[0].join(futures[1], futures[2])
    futures[0].set(0)
    futures[1].set(1)
    # futures[2] has not been set

    with pytest.raises(Timeout):
        joined.get(timeout=0)


def test_map_returns_future_which_passes_result_through_func(
    future: Future[int],
) -> None:
    mapped = future.map(lambda x: x + 10)
    future.set(30)

    assert mapped.get(timeout=0) == 40


def test_map_works_on_dict(
    future: Future[dict[str, str]],
) -> None:
    # Regression test for issue #64

    mapped = future.map(lambda x: x["foo"])
    future.set({"foo": "bar"})

    assert mapped.get(timeout=0) == "bar"


def test_map_does_not_map_each_value_in_futures_iterable_result(
    future: Future[Iterable[int]],
) -> None:
    # Behavior changed in Pykka 2.0:
    # This used to map each value in the future's result through the func,
    # yielding [20, 30, 40].

    mapped = future.map(lambda x: x + 10)  # type: ignore  # noqa: PGH003
    future.set([10, 20, 30])

    with pytest.raises(TypeError):
        mapped.get(timeout=0)


def test_map_preserves_timeout_kwarg(
    future: Future[int],
) -> None:
    mapped = future.map(lambda x: x + 10)

    with pytest.raises(Timeout):
        mapped.get(timeout=0)


def test_map_reuses_result_if_called_multiple_times(
    future: Future[int],
    mocker: MockerFixture,
) -> None:
    raise_on_reuse_func = mocker.Mock(side_effect=[10, Exception])

    mapped = future.map(raise_on_reuse_func)
    future.set(30)

    assert mapped.get(timeout=0) == 10
    assert mapped.get(timeout=0) == 10  # First result is reused


def test_map_is_not_run_until_its_result_is_needed(
    runtime: Runtime,
    mocker: MockerFixture,
) -> None:
    source = runtime.future_class()
    mapping = mocker.Mock(return_value=10)

    mapped = source.map(mapping)
    source.set(30)

    assert mapping.call_count == 0  # Still lazy after the source is set

    assert mapped.get(timeout=0) == 10
    assert mapping.call_count == 1

    assert mapped.get(timeout=0) == 10
    assert mapping.call_count == 1


def test_map_timeout_due_to_unready_source_can_be_retried(
    runtime: Runtime,
) -> None:
    source = runtime.future_class()
    mapped = source.map(lambda value: value + 10)

    with pytest.raises(Timeout):
        mapped.get(timeout=0)

    source.set(7)

    assert mapped.get(timeout=0) == 17


def test_map_failure_due_to_unready_source_is_not_cached(
    runtime: Runtime,
    mocker: MockerFixture,
) -> None:
    source = runtime.future_class()
    mapping = mocker.Mock(return_value=17)
    mapped = source.map(mapping)

    with pytest.raises(Timeout):
        mapped.get(timeout=0)
    with pytest.raises(Timeout):
        mapped.get(timeout=0)

    assert mapping.call_count == 0

    source.set(7)

    assert mapped.get(timeout=0) == 17
    assert mapping.call_count == 1


def test_map_runs_once_for_concurrent_readers_and_fails_them_all(
    runtime: Runtime,
) -> None:
    source = runtime.future_class()
    map_started = runtime.event_class()
    release_map = runtime.event_class()
    mapped_values: list[int] = []

    def mapping(value: int) -> int:
        mapped_values.append(value)
        map_started.set()
        assert release_map.wait(5)
        raise ValueError("mapping failed")

    mapped = source.map(mapping)

    # The source is not ready yet, so the derivation times out without
    # running the mapping function.
    with pytest.raises(Timeout):
        mapped.get(timeout=0)
    assert mapped_values == []

    source.set(7)

    first_result: list[Exception] = []
    short_result: list[Exception] = []
    long_result: list[Exception] = []

    def read(timeout: float | None, result: list[Exception]) -> None:
        try:
            mapped.get(timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            result.append(exc)

    first = threading.Thread(target=read, args=(10, first_result))
    first.start()
    assert map_started.wait(5)

    short = threading.Thread(target=read, args=(0.05, short_result))
    short.start()
    short.join(5)
    assert not short.is_alive()
    # The short reader timed out waiting for the first reader, without
    # running the mapping function a second time.
    assert len(short_result) == 1
    assert type(short_result[0]) is Timeout
    assert str(short_result[0]) == "0.05 seconds"
    assert mapped_values == [7]

    long = threading.Thread(target=read, args=(10, long_result))
    long.start()

    release_map.set()

    first.join(5)
    long.join(5)
    assert not first.is_alive()
    assert not long.is_alive()

    # The first reader ran the mapping and got the mapping failure, and the
    # reader that waited for it got the very same failure.
    assert len(first_result) == 1
    assert isinstance(first_result[0], ValueError)
    assert str(first_result[0]) == "mapping failed"
    assert long_result == first_result

    # Later reads see the same terminal failure, without running the mapping
    # function again.
    for _ in range(3):
        with pytest.raises(ValueError, match="mapping failed") as exc_info:
            mapped.get(timeout=0)
        assert exc_info.value is first_result[0]

    assert mapped_values == [7]


def test_map_raising_timeout_is_a_terminal_failure(
    runtime: Runtime,
) -> None:
    source = runtime.future_class()
    mapped_values: list[int] = []

    def mapping(value: int) -> int:
        mapped_values.append(value)
        raise Timeout("mapping failed")

    mapped = source.map(mapping)
    source.set(1)

    with pytest.raises(Timeout) as exc_info:
        mapped.get(timeout=0)

    error = exc_info.value
    # A business exception from the mapping function is not mistaken for a
    # retryable wait timeout, even when it is of the same type.
    assert type(error) is Timeout
    assert str(error) == "mapping failed"

    for _ in range(3):
        with pytest.raises(Timeout) as exc_info:
            mapped.get(timeout=0)
        assert exc_info.value is error

    assert mapped_values == [1]


def test_map_runs_once_for_concurrent_readers_and_succeeds_them_all(
    runtime: Runtime,
) -> None:
    source = runtime.future_class()
    map_started = runtime.event_class()
    release_map = runtime.event_class()
    mapped_values: list[int] = []
    results: list[int] = []

    def mapping(value: int) -> int:
        mapped_values.append(value)
        map_started.set()
        assert release_map.wait(5)
        return value + 1

    mapped = source.map(mapping)
    source.set(7)

    def read() -> None:
        results.append(mapped.get(timeout=10))

    readers = [threading.Thread(target=read) for _ in range(3)]
    readers[0].start()
    assert map_started.wait(5)
    for reader in readers[1:]:
        reader.start()

    release_map.set()

    for reader in readers:
        reader.join(5)
        assert not reader.is_alive()

    assert results == [8, 8, 8]
    assert mapped_values == [7]  # The mapping function ran only once


def test_map_chain_is_lazy_and_caches_each_step(
    runtime: Runtime,
) -> None:
    source = runtime.future_class()
    calls: list[str] = []

    def double(value: int) -> int:
        calls.append("double")
        return value * 2

    def format_value(value: int) -> str:
        calls.append("format")
        return f"<{value}>"

    chained = source.map(double).map(format_value)
    sibling = source.map(double)

    assert calls == []

    source.set(5)

    assert calls == []  # Still lazy after the source is set

    assert chained.get(timeout=0) == "<10>"
    assert calls == ["double", "format"]

    assert sibling.get(timeout=0) == 10
    assert calls == ["double", "format", "double"]

    assert chained.get(timeout=0) == "<10>"
    assert sibling.get(timeout=0) == 10
    assert calls == ["double", "format", "double"]  # Results are reused


def test_map_derivations_from_same_source_are_independent(
    runtime: Runtime,
    mocker: MockerFixture,
) -> None:
    source = runtime.future_class()
    first_func = mocker.Mock(return_value=1)
    second_func = mocker.Mock(return_value=2)

    first = source.map(first_func)
    second = source.map(second_func)
    source.set(0)

    assert first is not second

    assert first.get(timeout=0) == 1
    assert first_func.call_count == 1
    assert second_func.call_count == 0  # Unread derivation was not run

    assert second.get(timeout=0) == 2
    assert first_func.call_count == 1
    assert second_func.call_count == 1

    assert first.get(timeout=0) == 1
    assert second.get(timeout=0) == 2
    assert first_func.call_count == 1
    assert second_func.call_count == 1


def test_map_does_not_block_other_reads_of_source(
    runtime: Runtime,
) -> None:
    source = runtime.future_class()
    map_started = runtime.event_class()
    release_map = runtime.event_class()
    source_read: list[int] = []

    def mapping(value: int) -> int:
        map_started.set()
        assert release_map.wait(5)
        return value + 1

    mapped = source.map(mapping)
    source.set(1)  # Set before the derivation runs

    def read_mapped() -> None:
        assert mapped.get(timeout=10) == 2

    reader = threading.Thread(target=read_mapped)
    reader.start()
    assert map_started.wait(5)

    # While the mapping function is blocked, other threads can still read the
    # source future.
    source_reader = threading.Thread(
        target=lambda: source_read.append(source.get(timeout=5))
    )
    source_reader.start()
    source_reader.join(5)
    assert not source_reader.is_alive()
    assert source_read == [1]

    release_map.set()
    reader.join(5)
    assert not reader.is_alive()


def test_map_failure_does_not_affect_other_derivations(
    runtime: Runtime,
) -> None:
    source = runtime.future_class()
    succeeding = source.map(lambda value: value + 1)
    failing = source.map(lambda value: value / 0)
    source.set(1)

    with pytest.raises(ZeroDivisionError):
        failing.get(timeout=0)

    assert succeeding.get(timeout=0) == 2

    with pytest.raises(ZeroDivisionError):
        failing.get(timeout=0)
    assert succeeding.get(timeout=0) == 2


def test_reduce_applies_function_cumulatively_from_the_left(
    future: Future[Iterable[int]],
) -> None:
    reduced: Future[int] = future.reduce(lambda x, y: x + y)
    future.set([1, 2, 3, 4])

    assert reduced.get(timeout=0) == 10


def test_reduce_accepts_an_initial_value(
    future: Future[Iterable[int]],
) -> None:
    reduced = future.reduce(lambda x, y: x + y, 5)
    future.set([1, 2, 3, 4])

    assert reduced.get(timeout=0) == 15


def test_reduce_on_noniterable(
    future: Future[int],
) -> None:
    reduced = future.reduce(lambda x, y: x + y)  # type: ignore  # noqa: PGH003
    future.set(1)

    with pytest.raises(TypeError):
        reduced.get(timeout=0)  # pyright: ignore[reportUnknownMemberType]


def test_reduce_preserves_the_timeout_kwarg(
    future: Future[Iterable[int]],
) -> None:
    reduced: Future[int] = future.reduce(lambda x, y: x + y)

    with pytest.raises(Timeout):
        reduced.get(timeout=0)


def test_reduce_reuses_result_if_called_multiple_times(
    future: Future[Iterable[int]],
    mocker: MockerFixture,
) -> None:
    raise_on_reuse_func = mocker.Mock(side_effect=[3, 6, Exception])

    reduced = future.reduce(raise_on_reuse_func)
    future.set([1, 2, 3])

    assert reduced.get(timeout=0) == 6
    assert reduced.get(timeout=0) == 6  # First result is reused
    assert reduced.get(timeout=0) == 6  # First result is reused
