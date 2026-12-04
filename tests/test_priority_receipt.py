import asyncio

import pytest

import janus


def test_legacy_priority_objects_keep_existing_contract() -> None:
    q = janus.PriorityQueue()
    q.sync_q.put_nowait((2, "A"))
    q.sync_q.put_nowait((1, "B"))

    assert q.sync_q.get_nowait()[1] == "B"
    q.sync_q.task_done()
    assert q.sync_q.get_nowait()[1] == "A"
    q.sync_q.task_done()

    assert q.sync_q.unfinished_tasks == 0
    q.close()


async def _receipt_scenario_across_both_proxies() -> None:
    q = janus.PriorityQueue()
    a = q.register_nowait(2, "A")
    b = q.sync_q.register_nowait(2, "B")

    result = b.update_priority(0)
    assert result.changed is True
    assert result.operation is janus.PriorityChangeKind.MORE_URGENT
    assert q.sync_q.qsize() == 2
    assert q.sync_q.unfinished_tasks == 2

    assert q.sync_q.get_nowait() == "B"
    q.sync_q.task_done()

    assert await q.async_q.get() == "A"
    q.async_q.task_done()

    assert q.sync_q.unfinished_tasks == 0
    assert q.async_q.unfinished_tasks == 0
    assert b.status is janus.PriorityStatus.CLAIMED
    assert a.status is janus.PriorityStatus.CLAIMED
    assert q.priority_heap_probe()["heap_size"] == 0

    await q.aclose()


def test_equal_values_remain_independent_registrations() -> None:
    q = janus.PriorityQueue()
    first = q.register_nowait(1, "same")
    second = q.register_nowait(1, "same")

    assert first.id != second.id
    assert first is not second

    first.update_priority(0)
    values: list[str] = []
    while not q.sync_q.empty():
        values.append(q.sync_q.get_nowait())
        q.sync_q.task_done()

    assert values == ["same", "same"]
    assert q.sync_q.unfinished_tasks == 0
    assert first.status is janus.PriorityStatus.CLAIMED
    assert second.status is janus.PriorityStatus.CLAIMED
    q.close()


def test_repeated_updates_keep_heap_bounded_and_count_one_item() -> None:
    q = janus.PriorityQueue()
    q.register_nowait(10, "A")
    b = q.register_nowait(10, "B")

    for index in range(500):
        result = b.update_priority(index % 8)
        assert result.same_identity is True

    probe = q.priority_heap_probe()
    assert probe["registrations"] == 2
    assert probe["logical_size"] == 2
    assert probe["priority_updates"] == 500
    assert probe["heap_size"] <= 4
    assert probe["stale_heap_records"] <= 2
    assert probe["bounded"] is True
    assert len(q._heap_queue) == probe["heap_size"]
    assert q.sync_q.unfinished_tasks == 2

    assert [q.sync_q.get_nowait(), q.sync_q.get_nowait()] == ["B", "A"]
    q.sync_q.task_done()
    q.sync_q.task_done()
    assert q.sync_q.unfinished_tasks == 0
    assert q.priority_heap_probe()["heap_size"] == 0
    q.close()


def test_update_after_claim_reports_real_status_without_requeue() -> None:
    q = janus.PriorityQueue()
    receipt = q.register_nowait(1, "work")

    assert q.sync_q.get_nowait() == "work"
    result = receipt.update_priority(0)

    assert result.status is janus.PriorityStatus.CLAIMED
    assert result.changed is False
    assert result.same_identity is True
    assert receipt.priority == 1
    assert q.sync_q.qsize() == 0
    assert q.sync_q.unfinished_tasks == 1

    q.sync_q.task_done()
    assert q.sync_q.unfinished_tasks == 0
    q.close()


def test_ledger_records_backward_tie_and_resubmission_same_identity() -> None:
    q = janus.PriorityQueue()
    receipt = q.register_nowait(5, "B", key="business-B")

    assert receipt.events()[0].operation == "registered"
    assert receipt.update_priority(2).operation is (
        janus.PriorityChangeKind.MORE_URGENT
    )
    assert receipt.update_priority(8).operation is (
        janus.PriorityChangeKind.BACKWARD
    )
    tie_result = receipt.update_priority(8)
    assert tie_result.operation is janus.PriorityChangeKind.TIE
    assert tie_result.changed is False
    assert receipt.revision == 2

    resubmit_result = receipt.resubmit()
    assert resubmit_result.operation is janus.PriorityChangeKind.RESUBMITTED

    repeated = q.sync_q.register_nowait(9, "B", key="business-B")
    assert repeated is receipt

    operations = [event.operation for event in receipt.events()]
    assert "backward" in operations
    assert "tie" in operations
    assert "resubmitted" in operations
    assert all(
        event.registration_id == receipt.id and event.same_identity
        for event in receipt.events()
    )
    assert q.sync_q.qsize() == 1

    assert q.sync_q.get_nowait() == "B"
    q.sync_q.task_done()
    q.close()


async def _async_registration_and_cross_proxy_reads() -> None:
    q = janus.PriorityQueue()
    b = await q.async_q.register(0, "B")
    a = q.sync_q.register_nowait(1, "A")

    assert isinstance(b, janus.PriorityReceipt)
    assert isinstance(a, janus.PriorityReceipt)
    assert await q.async_q.get() == "B"
    q.async_q.task_done()

    assert q.sync_q.get_nowait() == "A"
    q.sync_q.task_done()

    await q.aclose()


async def _background_thread_registration_updates_async_consumer() -> None:
    q = janus.PriorityQueue()
    loop = asyncio.get_running_loop()

    def register_from_thread() -> int:
        b = q.sync_q.register_nowait(5, "B")
        q.sync_q.register_nowait(6, "A")
        b.update_priority(0)
        return b.id

    future = loop.run_in_executor(None, register_from_thread)
    registration_id = await asyncio.wrap_future(future)

    assert await q.async_q.get() == "B"
    q.async_q.task_done()
    assert q.sync_q.get_nowait() == "A"
    q.sync_q.task_done()

    assert q.priority_heap_probe()["registrations"] == 2
    assert registration_id > 0
    await q.aclose()


def test_immediate_shutdown_marks_registration_discarded() -> None:
    q = janus.PriorityQueue()
    receipt = q.register_nowait(1, "work")

    q.shutdown(immediate=True)

    assert receipt.status is janus.PriorityStatus.DISCARDED
    assert q.priority_heap_probe()["heap_size"] == 0
    with pytest.raises(janus.SyncQueueShutDown):
        q.sync_q.get_nowait()


def test_receipt_aliases_point_to_same_credential_class() -> None:
    assert janus.PriorityRegistration is janus.PriorityReceipt
    assert janus.PriorityTicket is janus.PriorityHandle


def test_receipt_scenario_read_from_both_proxies() -> None:
    asyncio.run(_receipt_scenario_across_both_proxies())


def test_async_registration_and_cross_proxy_reads() -> None:
    asyncio.run(_async_registration_and_cross_proxy_reads())


def test_background_thread_registration_updates_async_consumer() -> None:
    asyncio.run(_background_thread_registration_updates_async_consumer())
