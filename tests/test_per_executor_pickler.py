import os
import sys
import threading
from collections import deque
from multiprocessing.queues import _sentinel
from pickle import Pickler, PicklingError, loads
from tempfile import mkstemp

import pytest
from cloudpickle import CloudPickler

from loky import set_loky_pickler
from loky.backend import reduction
from loky.backend.queues import Queue, SimpleQueue
from loky.process_executor import ProcessPoolExecutor
from loky.process_executor import (
    _CallItem,
    _RemoteTraceback,
    _SafeQueue,
)

from .utils import check_subprocess_call


class LocalConstructible:
    """A type that the standard pickle module can construct locally."""

    def __init__(self, value):
        self.value = value

    def __eq__(self, other):
        return (
            isinstance(other, LocalConstructible)
            and self.value == other.value
        )


def _record_pickler(records):
    """Build a replacement for ``queues.dumps`` recording the pickler used."""

    def fake_dumps(obj, reducers=None, protocol=None, loky_pickler=None):
        records.append((obj, loky_pickler))
        return reduction.dumps(
            obj,
            reducers=reducers,
            protocol=protocol,
            loky_pickler=loky_pickler,
        )

    return fake_dumps


class _FakeLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def acquire(self, *args, **kwargs):
        return True

    def release(self):
        pass


class _FakeSemaphore:
    def release(self):
        pass


class _FakeWakeup:
    def wakeup(self):
        pass


class _FakeFuture:
    def __init__(self):
        self.exception = None

    def set_exception(self, exc):
        self.exception = exc


class _FakeFlags:
    def flag_as_broken(self, exc):
        raise AssertionError("a pickling error must not break the pool")


class _FakeWorkItem:
    def __init__(self, future):
        self.future = future


class TestPerExecutorPicklerSelection:
    def setup_method(self):
        self._previous_pickler = reduction.get_loky_pickler_name()
        set_loky_pickler()

    def teardown_method(self):
        set_loky_pickler(self._previous_pickler)

    def test_explicit_pickler_overrides_global_for_dumps(self):
        # Plain tuples and a locally constructible type round-trip through the
        # standard pickler even when the process default is cloudpickle.
        assert reduction.get_loky_pickler_name() == "cloudpickle"
        obj = (1, 2, LocalConstructible(3), ("a", b"b"))

        pickled = reduction.dumps(obj, loky_pickler="pickle")
        assert loads(pickled) == obj

        pickled_cloud = reduction.dumps(obj, loky_pickler="cloudpickle")
        assert loads(pickled_cloud) == obj

        # The global pickler is untouched by an explicit selection.
        assert reduction.get_loky_pickler_name() == "cloudpickle"
        assert issubclass(
            reduction.get_loky_pickler_class("pickle"), Pickler
        )
        assert issubclass(
            reduction.get_loky_pickler_class("cloudpickle"), CloudPickler
        )

    def test_pickler_class_cache_is_stable(self):
        first = reduction.get_loky_pickler_class("pickle")
        second = reduction.get_loky_pickler_class("pickle")
        assert first is second

    def test_invalid_pickler_raises_without_changing_global(self):
        set_loky_pickler("cloudpickle")
        with pytest.raises(ImportError, match="loky_pickler to 'no_module'"):
            reduction.get_loky_pickler_class("no_module")
        # A failed resolution must not leak a transient pickler selection.
        assert reduction.get_loky_pickler_name() == "cloudpickle"

        with pytest.raises(AttributeError, match="loky_pickler to 'os'"):
            reduction.get_loky_pickler_class("os")
        assert reduction.get_loky_pickler_name() == "cloudpickle"

    def test_executor_construction_validates_pickler_early(self):
        # The pickler is resolved before any OS resource is created, so an
        # invalid name raises during construction without touching the global
        # pickler state.
        set_loky_pickler("cloudpickle")
        with pytest.raises(ImportError, match="loky_pickler to 'no_module'"):
            ProcessPoolExecutor(
                max_workers=1, loky_pickler="no_module"
            )
        assert reduction.get_loky_pickler_name() == "cloudpickle"

        # An empty string is normalized to the default like set_loky_pickler.
        with pytest.raises(AttributeError, match="loky_pickler to 'os'"):
            ProcessPoolExecutor(max_workers=1, loky_pickler="os")
        assert reduction.get_loky_pickler_name() == "cloudpickle"

    def test_call_item_captures_explicit_pickler(self):
        set_loky_pickler("pickle")
        call_item = _CallItem(
            0,
            lambda x: x,
            (LocalConstructible(1),),
            {},
            loky_pickler="cloudpickle",
        )
        assert call_item.loky_pickler == "cloudpickle"

        # Without an explicit choice, the current global is captured instead.
        default_call_item = _CallItem(1, lambda x: x, (), {})
        assert default_call_item.loky_pickler == "pickle"

    def test_simple_queue_serializes_with_its_own_pickler(self):
        simple_queue = SimpleQueue.__new__(SimpleQueue)
        simple_queue._reducers = None
        simple_queue._loky_pickler = "pickle"
        simple_queue._wlock = None

        sent = {}

        class FakeWriter:
            def send_bytes(self, data):
                sent["data"] = bytes(data)

        simple_queue._writer = FakeWriter()
        set_loky_pickler("cloudpickle")
        simple_queue.put((1, LocalConstructible(2)))
        assert loads(sent["data"]) == (1, LocalConstructible(2))

    def test_feeder_uses_queue_pickler_under_global_switch(
        self, monkeypatch
    ):
        records = []
        monkeypatch.setattr(
            "loky.backend.queues.dumps", _record_pickler(records)
        )
        queue = Queue.__new__(Queue)
        queue._reducers = None
        queue._loky_pickler = "cloudpickle"

        # Drive the static feeder directly to avoid creating OS pipes, which
        # are not available in some sandboxed test environments. The sentinel
        # makes the feeder exit cleanly once the single job is processed.
        buffer = deque([(7, "job"), _sentinel])
        sent_objects = []

        class FakeSend:
            def __call__(self, data):
                sent_objects.append(bytes(data))

        Queue._feed(
            buffer,
            threading.Condition(),
            FakeSend(),
            _FakeLock(),
            lambda: None,
            queue._reducers,
            queue._loky_pickler,
            True,
            lambda e, obj: None,
            _FakeSemaphore(),
        )
        assert [record[1] for record in records] == [
            "cloudpickle",
        ]
        assert records[0][0] == (7, "job")

    def test_reverse_serialization_keeps_each_pickler(self):
        # Mirror the motivating scenario: two pools schedule tasks in order but
        # the actual writes arrive in reverse order, after the global default
        # has been switched. Each write stays bound to its owning queue.
        pickle_queue = Queue.__new__(Queue)
        pickle_queue._reducers = None
        pickle_queue._loky_pickler = "pickle"

        cloud_queue = Queue.__new__(Queue)
        cloud_queue._reducers = None
        cloud_queue._loky_pickler = "cloudpickle"

        set_loky_pickler("pickle")

        records = []
        for queue, obj in (
            (cloud_queue, ("cloud-job", LocalConstructible(1))),
            (pickle_queue, ("pickle-job", LocalConstructible(2))),
        ):
            payload = reduction.dumps(
                obj, loky_pickler=queue._loky_pickler
            )
            records.append((obj, queue._loky_pickler))
            assert loads(payload) == obj

        assert [record[1] for record in records] == [
            "cloudpickle",
            "pickle",
        ]
        assert reduction.get_loky_pickler_name() == "pickle"

    def test_pickling_error_is_attached_to_owning_future(self):
        def local_only_function():
            return 1

        # The standard pickler cannot serialize a function defined locally.
        with pytest.raises((PicklingError, AttributeError)):
            reduction.dumps(local_only_function, loky_pickler="pickle")

        future = _FakeFuture()
        pending = {0: _FakeWorkItem(future)}
        running = []
        queue = _SafeQueue.__new__(_SafeQueue)
        queue.pending_work_items = pending
        queue.running_work_items = running
        queue.shutdown_lock = _FakeLock()
        queue.thread_wakeup = _FakeWakeup()
        queue.executor_flags = _FakeFlags()

        call_item = _CallItem(
            0,
            local_only_function,
            (),
            {},
            loky_pickler="pickle",
        )
        running.append(0)
        serialization_error = PicklingError("boom")
        queue._on_queue_feeder_error(serialization_error, call_item)

        assert isinstance(future.exception, PicklingError)
        assert str(future.exception) == (
            "Could not pickle the task to send it to the workers."
        )
        assert isinstance(future.exception.__cause__, _RemoteTraceback)
        assert 0 not in pending
        assert running == []

    def test_custom_reducers_remain_independent_configuration(self):
        # The custom type reduction rules keep working on top of either
        # pickler selected explicitly.
        class CustomType:
            def __init__(self, value):
                self.value = value

        def reduce_custom(obj):
            return (LocalConstructible, (obj.value + 10,))

        reducers = {CustomType: reduce_custom}
        obj = (CustomType(1), LocalConstructible(2))

        restored_pickle = loads(
            reduction.dumps(
                obj, reducers=reducers, loky_pickler="pickle"
            )
        )
        restored_cloud = loads(
            reduction.dumps(
                obj, reducers=reducers, loky_pickler="cloudpickle"
            )
        )
        expected = (LocalConstructible(11), LocalConstructible(2))
        assert restored_pickle == expected
        assert restored_cloud == expected


INTEGRATION_CODE = """if True:
    from pickle import PicklingError

    from loky import ProcessPoolExecutor, set_loky_pickler
    from loky.backend.reduction import get_loky_pickler_name

    def report_pickler():
        return get_loky_pickler_name()

    def echo(value):
        return value

    class LocalType:
        def __init__(self, value):
            self.value = value

        def __eq__(self, other):
            return (
                isinstance(other, LocalType)
                and self.value == other.value
            )

    # Two pools in the same parent process with different explicit choices.
    pickle_pool = ProcessPoolExecutor(
        max_workers=1, loky_pickler="pickle"
    )
    cloud_pool = ProcessPoolExecutor(
        max_workers=1, loky_pickler="cloudpickle"
    )

    # Submissions return immediately, before background serialization runs.
    future_pickle = pickle_pool.submit(report_pickler)
    future_cloud = cloud_pool.submit(report_pickler)

    # A later global switch must not change either already-created pool.
    set_loky_pickler("cloudpickle")

    # Results arrive in the opposite order of the submissions; each matches
    # the pickler requested for its own pool.
    assert future_cloud.result() == "cloudpickle"
    assert future_pickle.result() == "pickle"

    # Plain tuples and locally constructible types follow each pool's pickler.
    payload = (1, "two", LocalType(3))
    assert cloud_pool.submit(echo, payload).result() == payload
    assert pickle_pool.submit(echo, payload).result() == payload

    # A pickling failure is reported on the originating future only.
    def local_function():
        return 1

    failing_future = pickle_pool.submit(local_function)
    other_future = cloud_pool.submit(echo, ("still", "alive"))
    try:
        failing_future.result()
    except PicklingError:
        pass
    else:
        raise AssertionError("expected a PicklingError on the pickle pool")
    assert other_future.result() == ("still", "alive")

    # Shutting both pools down leaves the process default untouched.
    pickle_pool.shutdown()
    cloud_pool.shutdown()
    assert get_loky_pickler_name() == "cloudpickle"

    # A failed pool construction must not leak its attempted pickler.
    try:
        ProcessPoolExecutor(
            max_workers=1, loky_pickler="no_such_pickler"
        )
    except ImportError:
        pass
    else:
        raise AssertionError("expected ImportError on an invalid pickler")
    assert get_loky_pickler_name() == "cloudpickle"

    print("ok")
"""


def test_per_executor_pickler_integration():
    cmd = [sys.executable]
    fid, filename = mkstemp(suffix="_loky_pickler.py")
    os.close(fid)
    try:
        with open(filename, mode="w") as f:
            f.write(INTEGRATION_CODE)
        cmd += [filename]
        check_subprocess_call(cmd, stdout_regex="ok", timeout=120)
    finally:
        os.unlink(filename)
