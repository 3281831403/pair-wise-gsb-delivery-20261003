import logging
import threading
import time

import pytest

import janus


def _wait_for(predicate, timeout=2.0):
    """Spin until predicate() is true or the timeout elapses."""
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            raise AssertionError("condition was not met in time")
        time.sleep(0.001)


class TestShutdownReceipt:
    def test_immediate_discards_only_buffered_items(self):
        # A/B/C: A is taken by one consumer, B is taken right at the shutdown
        # boundary by another, only C stays buffered.
        queue = janus.Queue()
        sync_q = queue.sync_q
        for name in ("A", "B", "C"):
            sync_q.put(name)

        a_claimed = threading.Event()
        release_consumers = threading.Event()
        processed = {}

        def consumer_a():
            item = sync_q.get()
            a_claimed.set()
            release_consumers.wait(2)
            sync_q.task_done()
            processed["A"] = item

        def consumer_b():
            a_claimed.wait(2)
            item = sync_q.get()
            release_consumers.wait(2)
            sync_q.task_done()
            processed["B"] = item

        thread_a = threading.Thread(target=consumer_a)
        thread_b = threading.Thread(target=consumer_b)
        thread_a.start()
        a_claimed.wait(2)
        thread_b.start()

        # qsize alone cannot tell how many items are being processed:
        # only C is buffered while A and B are both in flight.
        _wait_for(lambda: sync_q.qsize() == 1)
        assert queue.unacknowledged_items() == ("A", "B")

        receipt = sync_q.shutdown(immediate=True)

        assert isinstance(receipt, janus.ShutdownResult)
        assert receipt.immediate is True
        assert receipt.discarded == ("C",)
        assert receipt.in_flight == ("A", "B")
        assert receipt.unacknowledged == ("A", "B")
        # the receipt is frozen, accounting cannot mutate it later
        with pytest.raises(AttributeError):
            receipt.discarded = ()  # type: ignore[misc]

        release_consumers.set()
        thread_a.join(2)
        thread_b.join(2)
        assert processed == {"A": "A", "B": "B"}

    def test_join_waits_for_in_flight_consumers(self):
        queue = janus.Queue()
        sync_q = queue.sync_q
        sync_q.put("A")
        sync_q.put("B")
        sync_q.put("C")

        sync_q.get()  # A in flight, unacknowledged
        item_b = sync_q.get()  # B in flight, unacknowledged

        receipt = sync_q.shutdown(immediate=True)
        assert receipt.discarded == ("C",)

        joined = threading.Event()
        join_thread = threading.Thread(
            target=lambda: (sync_q.join(), joined.set())
        )
        join_thread.start()
        # shutdown must not have marked A/B done: join stays blocked
        assert not joined.wait(0.2)
        assert sync_q.unfinished_tasks == 2

        sync_q.task_done()  # A
        assert not joined.wait(0.2)
        sync_q.task_done()  # B
        assert joined.wait(2)
        join_thread.join(2)
        assert item_b == "B"
        assert sync_q.unfinished_tasks == 0

    def test_graceful_shutdown_discards_nothing(self):
        queue = janus.Queue()
        sync_q = queue.sync_q
        sync_q.put("x")
        receipt = sync_q.shutdown()
        assert receipt.immediate is False
        assert receipt.discarded == ()
        assert receipt.in_flight == ()
        # buffered items remain readable under a graceful shutdown
        assert sync_q.get() == "x"
        sync_q.task_done()

    def test_retry_and_concurrent_shutdown_share_one_receipt(self):
        queue = janus.Queue()
        sync_q = queue.sync_q
        for value in range(5):
            sync_q.put(value)

        first = queue.shutdown(immediate=True)
        # retrying with a different mode must not produce a second result
        second = sync_q.shutdown(immediate=False)
        assert second is first
        assert queue.shutdown_result() is first

        receipts = []
        receipts_lock = threading.Lock()

        def shutdown_worker():
            result = sync_q.shutdown(immediate=True)
            with receipts_lock:
                receipts.append(result)

        threads = [threading.Thread(target=shutdown_worker) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)

        assert len(receipts) == 6
        assert all(result is first for result in receipts)
        assert first.discarded == tuple(range(5))

    def test_shutdown_logs_unacknowledged_without_failing_them(self, caplog):
        queue = janus.Queue()
        sync_q = queue.sync_q
        sync_q.put(1)
        sync_q.put(2)
        sync_q.get()  # one item claimed but never confirmed

        with caplog.at_level(logging.WARNING, logger="janus"):
            receipt = sync_q.shutdown(immediate=True)

        assert receipt.discarded == (2,)
        assert receipt.unacknowledged == (1,)
        warnings = [
            record
            for record in caplog.records
            if record.levelno == logging.WARNING
        ]
        assert any("unacknowledged" in record.getMessage() for record in warnings)
        # the unacknowledged item is still outstanding, not failed by shutdown
        assert sync_q.unfinished_tasks == 1
        sync_q.task_done()
        assert sync_q.unfinished_tasks == 0

    def test_qsize_cannot_infer_in_flight_count(self):
        queue = janus.Queue()
        sync_q = queue.sync_q
        sync_q.put("A")
        sync_q.put("B")
        sync_q.get()
        sync_q.get()
        # buffer is empty but two items are still being processed
        assert sync_q.qsize() == 0
        assert queue.unacknowledged_items() == ("A", "B")
        receipt = queue.shutdown(immediate=True)
        assert receipt.discarded == ()
        assert receipt.in_flight == ("A", "B")

    def test_live_tracking_retires_items_on_task_done(self):
        queue = janus.Queue()
        sync_q = queue.sync_q
        sync_q.put("a")
        sync_q.put("b")
        assert queue.unacknowledged_items() == ()
        sync_q.get()
        assert queue.unacknowledged_items() == ("a",)
        sync_q.get()
        assert queue.unacknowledged_items() == ("a", "b")
        sync_q.task_done()
        assert queue.unacknowledged_items() == ("b",)
        sync_q.task_done()
        assert queue.unacknowledged_items() == ()

    def test_shutdown_result_none_before_shutdown(self):
        queue = janus.Queue()
        assert queue.shutdown_result() is None
        queue.shutdown()
        assert queue.shutdown_result() is not None

    @pytest.mark.parametrize(
        "queue_cls,items,expected",
        [
            (janus.Queue, [1, 2, 3], (1, 2, 3)),
            (janus.LifoQueue, [1, 2, 3], (3, 2, 1)),
            (janus.PriorityQueue, [3, 1, 2], (1, 2, 3)),
        ],
    )
    def test_discard_order_per_queue_variant(
        self, queue_cls, items, expected
    ):
        queue = queue_cls()
        sync_q = queue.sync_q
        for item in items:
            sync_q.put(item)
        receipt = sync_q.shutdown(immediate=True)
        assert receipt.discarded == expected
        assert receipt.in_flight == ()

    def test_unhashable_items_are_tracked(self):
        queue = janus.Queue()
        sync_q = queue.sync_q
        sync_q.put({"key": "value"})
        item = sync_q.get()
        receipt = sync_q.shutdown(immediate=True)
        assert receipt.in_flight == ({"key": "value"},)
        assert receipt.discarded == ()
        sync_q.task_done()
        assert item == {"key": "value"}
        assert sync_q.unfinished_tasks == 0

    def test_late_task_done_after_shutdown_does_not_raise(self):
        queue = janus.Queue()
        sync_q = queue.sync_q
        sync_q.put("A")
        sync_q.get()
        receipt = sync_q.shutdown(immediate=True)
        assert receipt.unacknowledged == ("A",)
        # consumer finishes after the receipt was already frozen
        sync_q.task_done()
        assert sync_q.unfinished_tasks == 0
        assert queue.shutdown_result() is receipt


class TestAsyncShutdownReceipt:
    @pytest.mark.asyncio
    async def test_async_immediate_receipt_and_join(self):
        queue = janus.Queue()
        async_q = queue.async_q
        for name in ("A", "B", "C"):
            await async_q.put(name)

        item_a = await async_q.get()
        item_b = await async_q.get()
        assert queue.unacknowledged_items() == ("A", "B")

        receipt = async_q.shutdown(immediate=True)
        assert receipt.discarded == ("C",)
        assert receipt.in_flight == ("A", "B")

        join_task = asyncio.create_task(async_q.join())
        await asyncio.sleep(0.05)
        assert not join_task.done()
        async_q.task_done()
        async_q.task_done()
        await asyncio.wait_for(join_task, timeout=1)
        assert item_a == "A" and item_b == "B"

        await queue.wait_closed()

    @pytest.mark.asyncio
    async def test_async_get_nowait_tracked_and_receipt_idempotent(self):
        queue = janus.Queue()
        async_q = queue.async_q
        async_q.put_nowait("X")
        item = async_q.get_nowait()
        first = async_q.shutdown(immediate=True)
        second = queue.shutdown(immediate=True)
        assert first is second
        assert first.in_flight == ("X",)
        assert first.discarded == ()
        async_q.task_done()
        assert item == "X"

        await queue.wait_closed()
