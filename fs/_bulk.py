"""

Implements a thread pool for parallel copying of files.

"""

from __future__ import unicode_literals

import typing

import threading
from six.moves.queue import Queue

from .copy import copy_file_internal, copy_modified_time
from .errors import BulkCopyFailed
from .tools import copy_file_data

if typing.TYPE_CHECKING:
    from typing import Callable, IO, List, Optional, Text, Tuple, Type

    from types import TracebackType

    from .base import FS


class CopyStage(object):
    """Stages of a single file copy that can fail.

    The ``stage`` attribute of a :class:`CopyItem` or
    :class:`CopyItemError` is one of these constants, so a caller can
    tell exactly where a failed item stopped without parsing an
    exception message.
    """

    OPEN_SOURCE = "open_source"
    OPEN_DESTINATION = "open_destination"
    COPY = "copy"
    CLOSE = "close"
    PRESERVE_TIME = "preserve_time"


class CopyStatus(object):
    """Lifecycle status of a :class:`CopyItem`."""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class CopyItemError(Exception):
    """A structured description of one failed copy item.

    Instances are collected on :attr:`fs.errors.BulkCopyFailed.errors`
    and on the :class:`CopyReport`.  They carry the scan sequence, both
    paths, the failing stage and the original exception, so callers
    never have to infer how many items completed from an error string.
    """

    def __init__(
        self,
        message,  # type: Text
        sequence=None,  # type: Optional[int]
        src_fs=None,  # type: Optional[FS]
        src_path=None,  # type: Optional[Text]
        dst_fs=None,  # type: Optional[FS]
        dst_path=None,  # type: Optional[Text]
        stage=None,  # type: Optional[Text]
        original=None,  # type: Optional[BaseException]
    ):
        # type: (...) -> None
        super(CopyItemError, self).__init__(message)
        self.sequence = sequence
        self.src_fs = src_fs
        self.src_path = src_path
        self.dst_fs = dst_fs
        self.dst_path = dst_path
        self.stage = stage
        self.original_error = original

    @property
    def path(self):
        # type: () -> Optional[Text]
        """The destination path when known, otherwise the source path."""
        return self.dst_path if self.dst_path is not None else self.src_path

    def __str__(self):
        # type: () -> Text
        details = []
        if self.sequence is not None:
            details.append("sequence={}".format(self.sequence))
        if self.stage is not None:
            details.append("stage={}".format(self.stage))
        if self.path is not None:
            details.append("path={!r}".format(self.path))
        message = super(CopyItemError, self).__str__()
        if details:
            return "{} [{}]".format(message, ", ".join(details))
        return message


class CopyItem(object):
    """State of one scheduled copy, indexed by its scan position.

    Items are created in the order the walker discovers files, so
    :attr:`sequence` is the original scan order even when worker threads
    finish the copies out of order.
    """

    def __init__(self, sequence, src_fs, src_path, dst_fs, dst_path):
        # type: (int, FS, Text, FS, Text) -> None
        self.sequence = sequence
        self.src_fs = src_fs
        self.src_path = src_path
        self.dst_fs = dst_fs
        self.dst_path = dst_path
        self.status = CopyStatus.PENDING
        self.stage = None  # type: Optional[Text]
        self.error = None  # type: Optional[BaseException]
        self.failure = None  # type: Optional[CopyItemError]
        self.callback_error = None  # type: Optional[BaseException]
        self.preserve_error = None  # type: Optional[BaseException]
        self.notified = False
        self.completion_order = None  # type: Optional[int]

    @property
    def path(self):
        # type: () -> Text
        """The destination path of the item."""
        return self.dst_path

    def __repr__(self):
        # type: () -> Text
        return (
            "CopyItem(sequence={!r}, src_path={!r}, dst_path={!r}, "
            "status={!r})".format(
                self.sequence, self.src_path, self.dst_path, self.status
            )
        )


class CopyReport(object):
    """Snapshot of every item in a copy batch.

    Items are kept in scan (declaration) order.  Use :attr:`items`,
    :attr:`succeeded` and :attr:`failed` for that order, or
    :meth:`completion_order` for the order in which the copies actually
    finished.
    """

    def __init__(self, items, callback_errors=None):
        # type: (List[CopyItem], Optional[List[BaseException]]) -> None
        self._items = list(items)
        self._callback_errors = list(callback_errors or [])

    def __iter__(self):
        # type: () -> typing.Iterator[CopyItem]
        return iter(self._items)

    def __len__(self):
        # type: () -> int
        return len(self._items)

    def __getitem__(self, index):
        # type: (int) -> CopyItem
        return self._items[index]

    @property
    def items(self):
        # type: () -> Tuple[CopyItem, ...]
        """All items in scan order."""
        return tuple(self._items)

    def get(self, sequence):
        # type: (int) -> Optional[CopyItem]
        """Return the item with the given scan sequence, if present."""
        for item in self._items:
            if item.sequence == sequence:
                return item
        return None

    @property
    def succeeded(self):
        # type: () -> List[CopyItem]
        """Items whose file content copy succeeded, in scan order."""
        return [
            item for item in self._items if item.status == CopyStatus.SUCCEEDED
        ]

    @property
    def failed(self):
        # type: () -> List[CopyItem]
        """Items whose file copy failed, in scan order."""
        return [item for item in self._items if item.status == CopyStatus.FAILED]

    @property
    def callback_errors(self):
        # type: () -> List[BaseException]
        """Exceptions raised by ``on_copy``, in dispatch order."""
        return list(self._callback_errors)

    def completion_order(self):
        # type: () -> List[CopyItem]
        """Finished items ordered by when their copy completed."""
        finished = [
            item for item in self._items if item.completion_order is not None
        ]
        return sorted(finished, key=lambda item: item.completion_order or 0)

    @property
    def success_count(self):
        # type: () -> int
        return len(self.succeeded)

    @property
    def failure_count(self):
        # type: () -> int
        return len(self.failed)

    @property
    def callback_error_count(self):
        # type: () -> int
        return len(self._callback_errors)

    def __repr__(self):
        # type: () -> Text
        return (
            "CopyReport(total={}, succeeded={}, failed={}, "
            "callback_errors={})".format(
                len(self._items),
                self.success_count,
                self.failure_count,
                self.callback_error_count,
            )
        )


class _Worker(threading.Thread):
    """Worker thread that pulls tasks from a queue."""

    def __init__(self, copier):
        # type (Copier) -> None
        self.copier = copier
        super(_Worker, self).__init__()
        self.daemon = True

    def run(self):
        # type () -> None
        queue = self.copier.queue
        while True:
            task = queue.get(block=True)
            try:
                if task is None:
                    break  # Sentinel to exit thread
                task()
            except Exception as error:
                self.copier.add_error(error)
            finally:
                queue.task_done()


class _Task(object):
    """Base class for a task."""

    def __call__(self):
        # type: () -> None
        """Task implementation."""


class _CopyTask(_Task):
    """A callable that copies from one file to another.

    The file handles are opened by :meth:`Copier.copy` on the calling
    thread (filesystem locks are held there); the worker only transfers
    data, closes the handles and reports the outcome on the item.
    """

    def __init__(self, copier, item, src_file, dst_file):
        # type: (Copier, CopyItem, IO[bytes], IO[bytes]) -> None
        self.copier = copier
        self.item = item
        self.src_file = src_file
        self.dst_file = dst_file

    def __call__(self):
        # type: () -> None
        copy_error = None
        try:
            copy_file_data(self.src_file, self.dst_file, chunk_size=1024 * 1024)
        except Exception as error:  # noqa: BLE001 - reported on the item
            copy_error = error

        close_error = None
        try:
            self.src_file.close()
        except Exception as error:  # noqa: BLE001
            close_error = error
        try:
            self.dst_file.close()
        except Exception as error:  # noqa: BLE001
            if close_error is None:
                close_error = error

        if copy_error is not None:
            self.copier.record_item_failure(
                self.item, copy_error, CopyStage.COPY
            )
        elif close_error is not None:
            self.copier.record_item_failure(
                self.item, close_error, CopyStage.CLOSE
            )
        else:
            self.copier.record_item_success(self.item)


class Copier(object):
    """Copy files in worker threads, tracking every item."""

    def __init__(self, num_workers=4, preserve_time=False, on_copy=None):
        # type: (int, bool, Optional[Callable[..., object]]) -> None
        if num_workers < 0:
            raise ValueError("num_workers must be >= 0")
        self.num_workers = num_workers
        self.preserve_time = preserve_time
        self.on_copy = on_copy
        self.all_tasks = []  # type: List[Tuple[FS, Text, FS, Text]]
        self.items = []  # type: List[CopyItem]
        self.queue = None  # type: Optional[Queue[_Task]]
        self.completions = Queue()  # type: Queue[CopyItem]
        self.workers = []  # type: List[_Worker]
        self.errors = []  # type: List[Exception]
        self.callback_errors = []  # type: List[Exception]
        self.running = False
        self._lock = threading.RLock()
        self._completion_count = 0

    def start(self):
        """Start the workers."""
        if self.num_workers:
            self.queue = Queue(maxsize=self.num_workers)
            self.workers = [_Worker(self) for _ in range(self.num_workers)]
            for worker in self.workers:
                worker.start()
        self.running = True

    def stop(self):
        """Stop the workers (will block until they are finished)."""
        if self.running and self.num_workers:
            # Pump every completion on the calling thread.  Each
            # notification is dispatched only after its file has landed;
            # workers keep processing the remaining items meanwhile.
            self._drain_completions()

            # Notify the workers that all tasks have arrived
            # and wait for them to finish.
            for _worker in self.workers:
                self.queue.put(None)
            for worker in self.workers:
                worker.join()

            # If the "last modified" time is to be preserved, do it now.
            if self.preserve_time:
                self._preserve_modified_times()

            # Free up references held by workers
            del self.workers[:]
            self.queue.join()
        self.running = False

    def add_error(self, error):
        """Add an exception raised by a task."""
        with self._lock:
            self.errors.append(error)

    def record_item_success(self, item):
        # type: (CopyItem) -> None
        """Mark an item as successfully copied and publish completion."""
        with self._lock:
            item.status = CopyStatus.SUCCEEDED
            self._assign_completion_order(item)
        self.completions.put(item)

    def record_item_failure(self, item, error, stage):
        # type: (CopyItem, Exception, Text) -> None
        """Record a copy-stage failure and publish the completion."""
        self._record_stage_failure(item, error, stage)
        self.completions.put(item)

    def _record_stage_failure(self, item, error, stage):
        # type: (CopyItem, Exception, Text) -> CopyItemError
        """Attach a structured stage error to an item and the batch."""
        with self._lock:
            item.status = CopyStatus.FAILED
            item.stage = stage
            item.error = error
            self._assign_completion_order(item)
            failure = CopyItemError(
                "copy failed at stage '{}' for {!r}".format(
                    stage, item.dst_path or item.src_path
                ),
                sequence=item.sequence,
                src_fs=item.src_fs,
                src_path=item.src_path,
                dst_fs=item.dst_fs,
                dst_path=item.dst_path,
                stage=stage,
                original=error,
            )
            item.failure = failure
            self.errors.append(failure)
        return failure

    def record_post_copy_error(self, item, error, stage):
        # type: (CopyItem, Exception, Text) -> CopyItemError
        """Record a failure in a post-copy step (e.g. preserving mtime).

        The file content has already landed and its success notification
        was delivered, so the item keeps its successful status; the
        post-copy error is still aggregated into the batch errors.
        """
        with self._lock:
            failure = CopyItemError(
                "post-copy step '{}' failed for {!r}".format(
                    stage, item.dst_path or item.src_path
                ),
                sequence=item.sequence,
                src_fs=item.src_fs,
                src_path=item.src_path,
                dst_fs=item.dst_fs,
                dst_path=item.dst_path,
                stage=stage,
                original=error,
            )
            item.preserve_error = error
            self.errors.append(failure)
        return failure

    def _preserve_modified_times(self):
        # type: () -> None
        for item in self.items:
            if item.status != CopyStatus.SUCCEEDED:
                continue
            try:
                copy_modified_time(
                    item.src_fs,
                    item.src_path,
                    item.dst_fs,
                    item.dst_path,
                )
            except Exception as error:  # noqa: BLE001 - recorded per item
                self.record_post_copy_error(
                    item, error, CopyStage.PRESERVE_TIME
                )

    def _assign_completion_order(self, item):
        # type: (CopyItem) -> None
        if item.completion_order is None:
            self._completion_count += 1
            item.completion_order = self._completion_count

    def _drain_completions(self):
        # type: () -> None
        """Dispatch notifications for every registered item."""
        for _ in range(len(self.items)):
            item = self.completions.get()
            self._dispatch_callback(item)

    def _dispatch_callback(self, item):
        # type: (CopyItem) -> None
        """Invoke ``on_copy`` for one successful item, isolating errors."""
        if (
            item.status == CopyStatus.SUCCEEDED
            and self.on_copy is not None
            and not item.notified
        ):
            try:
                self.on_copy(
                    item.src_fs, item.src_path, item.dst_fs, item.dst_path
                )
            except Exception as callback_error:  # noqa: BLE001
                with self._lock:
                    item.callback_error = callback_error
                    self.callback_errors.append(callback_error)
            finally:
                item.notified = True

    def build_report(self):
        # type: () -> CopyReport
        """Build a :class:`CopyReport` snapshot of the batch state."""
        with self._lock:
            items = list(self.items)
            callback_errors = list(self.callback_errors)
        return CopyReport(items, callback_errors)

    @property
    def report(self):
        # type: () -> CopyReport
        """Current :class:`CopyReport` for this copier."""
        return self.build_report()

    def __enter__(self):
        self.start()
        return self

    def __exit__(
        self,
        exc_type,  # type: Optional[Type[BaseException]]
        exc_value,  # type: Optional[BaseException]
        traceback,  # type: Optional[TracebackType]
    ):
        self.stop()
        if traceback is None and self.errors:
            raise BulkCopyFailed(
                list(self.errors), report=self.build_report()
            )

    def copy(self, src_fs, src_path, dst_fs, dst_path, preserve_time=False):
        # type: (FS, Text, FS, Text, bool) -> Optional[CopyItem]
        """Copy a file from one filesystem to another.

        The returned :class:`CopyItem` tracks the item.  In
        single-threaded mode (no worker queue) the copy runs immediately
        and the item is finished before this method returns, so callers
        keep invoking ``on_copy`` right after the copy returns.  In
        threaded mode the item is registered in scan order, both handles
        are opened on the calling thread and the data transfer is queued
        to a worker; the item reaches its terminal state when the task
        ends.
        """
        if self.queue is None:
            # This should be the most performant for a single-thread
            return self._copy_inline(src_fs, src_path, dst_fs, dst_path)
        else:
            return self._copy_queued(src_fs, src_path, dst_fs, dst_path)

    def _copy_inline(self, src_fs, src_path, dst_fs, dst_path):
        # type: (FS, Text, FS, Text) -> CopyItem
        with self._lock:
            item = CopyItem(
                sequence=len(self.items),
                src_fs=src_fs,
                src_path=src_path,
                dst_fs=dst_fs,
                dst_path=dst_path,
            )
            self.items.append(item)
        # Raises straight to the caller in single-threaded mode, matching
        # the historical behaviour (no BulkCopyFailed wrapping).
        copy_file_internal(
            src_fs, src_path, dst_fs, dst_path, preserve_time=self.preserve_time
        )
        with self._lock:
            item.status = CopyStatus.SUCCEEDED
            self._assign_completion_order(item)
        return item

    def _copy_queued(self, src_fs, src_path, dst_fs, dst_path):
        # type: (FS, Text, FS, Text) -> CopyItem
        with self._lock:
            item = CopyItem(
                sequence=len(self.items),
                src_fs=src_fs,
                src_path=src_path,
                dst_fs=dst_fs,
                dst_path=dst_path,
            )
            self.items.append(item)

        self.all_tasks.append((src_fs, src_path, dst_fs, dst_path))

        try:
            src_file = src_fs.openbin(src_path, "r")
        except Exception as error:  # noqa: BLE001 - structured per item
            self.record_item_failure(item, error, CopyStage.OPEN_SOURCE)
            return item

        try:
            dst_file = dst_fs.openbin(dst_path, "w")
        except Exception as error:
            try:
                src_file.close()
            except Exception:  # noqa: BLE001
                pass
            self.record_item_failure(item, error, CopyStage.OPEN_DESTINATION)
            return item

        task = _CopyTask(self, item, src_file, dst_file)
        self.queue.put(task)
        return item
