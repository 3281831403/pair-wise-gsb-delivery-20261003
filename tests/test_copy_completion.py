from __future__ import unicode_literals

import threading
import unittest

from fs._bulk import CopyItemError, CopyStage
from fs.copy import copy_dir
from fs.errors import BulkCopyFailed
from fs.memoryfs import MemoryFS


def _basename(path):
    # type: (str) -> str
    return path.rstrip("/").rsplit("/", 1)[-1]


class _GateRead(object):
    """File handle whose first read blocks until ``gate`` is set."""

    def __init__(self, real, entered=None, gate=None, closed=None):
        self._real = real
        self._entered = entered
        self._gate = gate
        self._closed = closed
        self._first_read = True

    def read(self, size=-1):
        if self._first_read:
            self._first_read = False
            if self._entered is not None:
                self._entered.set()
            if self._gate is not None and not self._gate.wait(15):
                raise RuntimeError("timed out waiting for gate")
        return self._real.read(size)

    def close(self):
        try:
            return self._real.close()
        finally:
            if self._closed is not None:
                self._closed.set()


class ControlledSrc(MemoryFS):
    """MemoryFS that can stall reads of named files."""

    def __init__(self, gates=None, entered=None, close_events=None, controlled=()):
        super(ControlledSrc, self).__init__()
        self._gates = gates or {}
        self._entered = entered or {}
        self._close_events = close_events or {}
        self._controlled = set(controlled)

    def openbin(self, path, mode="r", **options):
        real = super(ControlledSrc, self).openbin(path, mode, **options)
        name = _basename(path)
        if mode == "r" and name in self._controlled:
            return _GateRead(
                real,
                entered=self._entered.get(name),
                gate=self._gates.get(name),
                closed=self._close_events.get(name),
            )
        return real


class FailingDst(MemoryFS):
    """MemoryFS where writes to named files raise a copy error."""

    def __init__(self, fail_names=("b",), failed_event=None):
        super(FailingDst, self).__init__()
        self._fail_names = set(fail_names)
        self._failed_event = failed_event

    def openbin(self, path, mode="r", **options):
        real = super(FailingDst, self).openbin(path, mode, **options)
        name = _basename(path)
        if mode == "w" and name in self._fail_names:
            outer = self

            class _FailureWrite(object):
                def write(self, data):
                    if outer._failed_event is not None:
                        outer._failed_event.set()
                    raise IOError("{} could not be copied".format(name))

                def close(self):
                    return real.close()

            return _FailureWrite()
        return real


def _run_async(**kwargs):
    box = {}

    def target():
        try:
            box["report"] = copy_dir(**kwargs)
        except BaseException as error:  # noqa: BLE001 - captured for assertions
            box["error"] = error

    thread = threading.Thread(target=target)
    thread.daemon = True
    thread.start()
    return thread, box


class TestCopyCompletion(unittest.TestCase):
    def test_deciding_case_a_notified_b_fails(self):
        src = MemoryFS()
        src.writebytes("a", b"a")
        src.writebytes("b", b"b")
        dst = FailingDst(fail_names=("b",))
        events = []

        with self.assertRaises(BulkCopyFailed) as context:
            copy_dir(
                src,
                "/",
                dst,
                "/",
                workers=1,
                on_copy=lambda _s, _p, _d, dp: events.append(_basename(dp)),
            )

        self.assertEqual(events, ["a"])
        self.assertEqual(
            sorted(
                name
                for name in dst.listdir("/")
                if dst.getsize(name)
            ),
            ["a"],
        )
        error = context.exception
        self.assertEqual(len(error.errors), 1)
        item_error = error.errors[0]
        self.assertIsInstance(item_error, CopyItemError)
        self.assertEqual(item_error.dst_path, "/b")
        self.assertEqual(item_error.src_path, "/b")
        self.assertEqual(item_error.stage, CopyStage.COPY)
        self.assertEqual(item_error.sequence, 1)
        self.assertIsInstance(item_error.original_error, IOError)
        report = error.report
        self.assertEqual([item.sequence for item in report.succeeded], [0])
        self.assertEqual([item.dst_path for item in report.failed], ["/b"])

    def test_slow_first_item_notified_once_after_completion(self):
        src = ControlledSrc(
            gates={"a": threading.Event()},
            entered={"a": threading.Event()},
            close_events={"a": threading.Event()},
            controlled=("a",),
        )
        src.writebytes("a", b"alpha")
        src.writebytes("b", b"beta")
        b_failed = threading.Event()
        dst = FailingDst(fail_names=("b",), failed_event=b_failed)
        events = []

        thread, box = _run_async(
            src_fs=src,
            src_path="/",
            dst_fs=dst,
            dst_path="/",
            workers=2,
            on_copy=lambda _s, _p, _d, dp: events.append(_basename(dp)),
        )

        self.assertTrue(src._entered["a"].wait(10))
        self.assertTrue(b_failed.wait(10))
        self.assertEqual(events, [])

        src._gates["a"].set()
        thread.join(15)
        self.assertFalse(thread.is_alive())

        self.assertIn("error", box)
        self.assertIsInstance(box["error"], BulkCopyFailed)
        self.assertEqual(events, ["a"])
        self.assertEqual(dst.readbytes("a"), b"alpha")
        self.assertEqual(box["error"].report.failure_count, 1)
        failed = box["error"].report.failed[0]
        self.assertEqual(failed.dst_path, "/b")
        self.assertEqual(failed.stage, CopyStage.COPY)

    def test_reverse_completion_order_recomputes_scan_order(self):
        names = ("a", "b", "c")
        gates = {name: threading.Event() for name in names}
        entered = {name: threading.Event() for name in names}
        closed = {name: threading.Event() for name in names}
        src = ControlledSrc(
            gates=gates, entered=entered, close_events=closed, controlled=names
        )
        for name in names:
            src.writebytes(name, name.encode("ascii") * 3)
        dst = MemoryFS()
        callback_order = []

        thread, box = _run_async(
            src_fs=src,
            src_path="/",
            dst_fs=dst,
            dst_path="/",
            workers=3,
            on_copy=lambda _s, _p, _d, dp: callback_order.append(
                _basename(dp)
            ),
        )

        for name in names:
            self.assertTrue(entered[name].wait(10), name)

        gates["c"].set()
        self.assertTrue(closed["c"].wait(10))
        gates["b"].set()
        self.assertTrue(closed["b"].wait(10))
        gates["a"].set()
        self.assertTrue(closed["a"].wait(10))

        thread.join(15)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", box, box.get("error"))

        report = box["report"]
        self.assertEqual(callback_order, ["c", "b", "a"])
        self.assertEqual(
            [_basename(item.src_path) for item in report.items],
            ["a", "b", "c"],
        )
        self.assertEqual([item.sequence for item in report.items], [0, 1, 2])
        self.assertEqual(
            [_basename(item.src_path) for item in report.succeeded],
            ["a", "b", "c"],
        )
        self.assertEqual(
            [_basename(item.src_path) for item in report.completion_order()],
            ["c", "b", "a"],
        )
        for name in names:
            self.assertEqual(dst.readbytes(name), name.encode("ascii") * 3)

    def test_callback_failure_does_not_stop_other_copies(self):
        src = MemoryFS()
        for name in ("ok1", "badcb", "ok3"):
            src.writebytes(name, b"data-" + name.encode("ascii"))
        dst = MemoryFS()
        calls = []

        def on_copy(_src_fs, src_path, _dst_fs, _dst_path):
            name = _basename(_dst_path)
            calls.append(name)
            if name == "badcb":
                raise RuntimeError("callback bookkeeping failed")

        report = copy_dir(
            src, "/", dst, "/", workers=2, on_copy=on_copy
        )

        self.assertEqual(sorted(calls), ["badcb", "ok1", "ok3"])
        self.assertEqual(len(calls), 3)
        for name in ("ok1", "badcb", "ok3"):
            self.assertEqual(dst.readbytes(name), b"data-" + name.encode("ascii"))
        self.assertEqual(report.success_count, 3)
        self.assertEqual(report.failure_count, 0)
        self.assertEqual(report.callback_error_count, 1)
        bad_item = next(
            item for item in report.items if item.dst_path == "/badcb"
        )
        self.assertIsInstance(bad_item.callback_error, RuntimeError)
        good_item = next(
            item for item in report.items if item.dst_path == "/ok1"
        )
        self.assertIsNone(good_item.callback_error)

    def test_callback_and_copy_failures_are_recorded_separately(self):
        src = MemoryFS()
        src.writebytes("a", b"a")
        src.writebytes("b", b"b")
        src.writebytes("c", b"c")
        dst = FailingDst(fail_names=("b",))

        def on_copy(_src_fs, _src_path, _dst_fs, dst_path):
            if _basename(dst_path) == "a":
                raise RuntimeError("callback failed on a")

        with self.assertRaises(BulkCopyFailed) as context:
            copy_dir(src, "/", dst, "/", workers=2, on_copy=on_copy)

        report = context.exception.report
        self.assertEqual(report.failure_count, 1)
        self.assertEqual(_basename(report.failed[0].dst_path), "b")
        self.assertEqual(report.callback_error_count, 1)
        callback_item = next(
            item for item in report.items if item.callback_error is not None
        )
        self.assertEqual(_basename(callback_item.dst_path), "a")
        self.assertEqual(dst.readbytes("a"), b"a")
        self.assertEqual(dst.readbytes("c"), b"c")

    def test_single_thread_callback_runs_after_file_landed(self):
        src = MemoryFS()
        src.writebytes("a", b"alpha")
        src.writebytes("b", b"beta")
        dst = MemoryFS()
        seen = []
        expected = {"/a": b"alpha", "/b": b"beta"}

        def on_copy(_src_fs, src_path, dst_fs, dst_path):
            self.assertEqual(dst_fs.readbytes(dst_path), expected[dst_path])
            seen.append(_basename(dst_path))

        report = copy_dir(
            src, "/", dst, "/", workers=0, on_copy=on_copy
        )

        self.assertEqual(seen, ["a", "b"])
        self.assertEqual(
            [_basename(item.dst_path) for item in report.items],
            ["a", "b"],
        )
        self.assertEqual(report.success_count, 2)

    def test_single_thread_callback_error_propagates_immediately(self):
        src = MemoryFS()
        src.writebytes("a", b"a")
        src.writebytes("b", b"b")
        dst = MemoryFS()
        calls = []

        def on_copy(_src_fs, _src_path, _dst_fs, dst_path):
            calls.append(_basename(dst_path))
            raise RuntimeError("stop the scan list update")

        with self.assertRaises(RuntimeError):
            copy_dir(src, "/", dst, "/", workers=0, on_copy=on_copy)

        self.assertEqual(calls, ["a"])
        self.assertTrue(dst.isfile("a"))
        self.assertFalse(dst.isfile("b"))


if __name__ == "__main__":
    unittest.main()
