from __future__ import annotations

import asyncio
import logging
import pickle
import signal
from datetime import timedelta

import pytest

import dask
from dask.distributed import Client

from distributed import Semaphore, fire_and_forget
from distributed.core import ConnectionPool
from distributed.metrics import time
from distributed.utils_test import (
    BrokenComm,
    captured_logger,
    cluster,
    gen_cluster,
)


@gen_cluster(client=True)
async def test_semaphore_trivial(c, s, a, b):
    semaphore = await Semaphore(max_leases=2, name="resource_we_want_to_limit")

    result = await semaphore.acquire()  # allowed_leases: 2 - 1 -> 1
    assert result is True

    second = await semaphore.acquire()  # allowed_leases: 1 - 1 -> 0
    assert second is True
    start = time()
    result = await semaphore.acquire(timeout=0.025)  # allowed_leases: 0 -> False
    stop = time()
    assert stop - start < 0.2
    assert result is False


@gen_cluster(client=True)
async def test_serializable(c, s, a, b):
    sem = await Semaphore(max_leases=2, name="x")
    res = await sem.acquire()
    assert len(s.extensions["semaphores"].leases["x"]) == 1
    assert res
    sem2 = pickle.loads(pickle.dumps(sem))
    assert sem2.name == sem.name
    # assert sem2.client.scheduler.address == sem.client.scheduler.address

    # actual leases didn't change
    assert len(s.extensions["semaphores"].leases["x"]) == 1

    res = await sem2.acquire()
    assert res
    assert len(s.extensions["semaphores"].leases["x"]) == 2

    # Ensure that both objects access the same semaphore
    res = await sem.acquire(timeout=0.025)

    assert not res
    res = await sem2.acquire(timeout=0.025)

    assert not res


@gen_cluster(client=True)
async def test_release_simple(c, s, a, b):
    def f(x, semaphore):
        with semaphore:
            assert semaphore.name == "x"
            return x + 1

    sem = await Semaphore(max_leases=2, name="x")

    assert s.extensions["semaphores"]._semaphore_exists("x")
    futures = c.map(f, list(range(10)), semaphore=sem)
    await c.gather(futures)


@gen_cluster(client=True)
async def test_acquires_with_timeout(c, s, a, b):
    sem = await Semaphore(1, "x")
    assert await sem.acquire(timeout="25ms")
    assert not await sem.acquire(timeout=0.025)
    assert await sem.release() is True
    assert await sem.acquire(timeout=timedelta(seconds=0.025))
    assert await sem.release() is True


def test_timeout_sync(client):
    s = Semaphore(name="x")
    # Using the context manager already acquires a lease, so the line below won't be able to acquire another one
    with s:
        assert s.acquire(timeout=0.025) is False


@gen_cluster(
    client=True,
    config={
        "distributed.scheduler.locks.lease-validation-interval": "100ms",
        "distributed.scheduler.locks.lease-timeout": "100ms",
    },
)
async def test_release_semaphore_after_timeout(c, s, a, b):
    sem = await Semaphore(name="x", max_leases=2)
    await sem.acquire()  # leases: 2 - 1 = 1

    semB = await Semaphore(name="x", max_leases=2)
    assert await semB.acquire()  # leases: 1 - 1 = 0
    assert not (await sem.acquire(timeout=0.01))
    assert not (await semB.acquire(timeout=0.01))

    # B goes out of scope / cannot refresh anymore. For instance, because its
    # worker died

    semB.refresh_callback.stop()
    del semB
    assert await sem.acquire(timeout=1)
    assert not (await sem.acquire(timeout=0.1))


@gen_cluster(client=True)
async def test_async_ctx(c, s, a, b):
    sem = await Semaphore(name="x")
    async with sem:
        assert not await sem.acquire(timeout=0.025)
    assert await sem.acquire()


def test_worker_dies(loop):
    with cluster(
        config={
            "distributed.scheduler.locks.lease-timeout": "50ms",
            "distributed.scheduler.locks.lease-validation-interval": "10ms",
        }
    ) as (scheduler, workers):
        with Client(scheduler["address"], loop=loop) as client:
            sem = Semaphore(name="x", max_leases=1)

            def f(x, sem, kill_address):
                with sem:
                    from distributed.worker import get_worker

                    worker = get_worker()
                    if worker.address == kill_address:
                        import os

                        os.kill(os.getpid(), signal.SIGTERM)
                    return x

            futures = client.map(
                f, range(10), sem=sem, kill_address=workers[0]["address"]
            )
            results = client.gather(futures)

            assert sorted(results) == list(range(10))


@gen_cluster(client=True)
async def test_access_semaphore_by_name(c, s, a, b):
    def f(x, release=True):
        sem = Semaphore(name="x")
        if not sem.acquire(timeout=0.1):
            return False
        if release:
            assert sem.release() is True

        return True

    sem = await Semaphore(name="x")
    futures = c.map(f, list(range(10)))
    assert all(await c.gather(futures))

    # Clean-up the state, otherwise we would get the same result when calling `f` with the same arguments
    del futures

    assert len(s.extensions["semaphores"].leases["x"]) == 0
    assert await sem.acquire()
    assert len(s.extensions["semaphores"].leases["x"]) == 1
    futures = c.map(f, list(range(10)))
    assert not any(await c.gather(futures))
    assert await sem.release() is True

    del futures

    futures = c.map(f, list(range(10)), release=False)
    result = await c.gather(futures)
    assert result.count(True) == 1
    assert result.count(False) == 9


@gen_cluster(client=True, nthreads=[("", 1)])
async def test_close_async(c, s, a):
    sem = await Semaphore(name="test")

    assert await sem.acquire()
    with pytest.warns(
        RuntimeWarning,
        match="Closing semaphore test but there remain unreleased leases .*",
    ):
        await sem.close()
    with pytest.raises(RuntimeError, match="not known"):
        await sem.acquire()

    sem2 = await Semaphore(name="t2", max_leases=1)
    assert await sem2.acquire()

    def f(sem_):
        sem_.acquire(timeout="0.5s")

    semaphore_object = s.extensions["semaphores"]
    fire_and_forget(c.submit(f, sem_=sem2))
    while not semaphore_object.metrics["pending"]["t2"]:  # Wait for the pending lease
        await asyncio.sleep(0.01)
    with pytest.warns(
        RuntimeWarning,
        match=r"Closing semaphore .* but there remain (pending|unreleased) leases",
    ):
        await sem2.close()

    assert not semaphore_object.max_leases
    assert not semaphore_object.leases
    assert not semaphore_object.events
    for metric_dict in semaphore_object.metrics.values():
        assert not metric_dict


@gen_cluster(client=True)
async def test_release_once_too_many(c, s, a, b):
    sem = await Semaphore(name="x")
    assert await sem.acquire()
    assert await sem.release() is True

    with pytest.raises(RuntimeError, match="Released too often"):
        sem.release()

    assert await sem.acquire()
    assert await sem.release() is True


@gen_cluster(client=True)
async def test_release_once_too_many_resilience(c, s, a, b):
    def f(x, sem):
        sem.acquire()
        assert sem.release() is True
        with pytest.raises(RuntimeError, match="Released too often"):
            sem.release()
        return x

    sem = await Semaphore(max_leases=3, name="x")

    inpt = list(range(20))
    futures = c.map(f, inpt, sem=sem)
    assert sorted(await c.gather(futures)) == inpt

    assert not s.extensions["semaphores"].leases["x"]
    await sem.acquire()
    assert len(s.extensions["semaphores"].leases["x"]) == 1


class FlakyConnectionPool(ConnectionPool):
    def __init__(self, *args, failing_connections=0, **kwargs):
        self.cnn_count = 0
        self.failing_connections = failing_connections
        self._flaky_active = False
        super().__init__(*args, **kwargs)

    def activate(self):
        self._flaky_active = True

    def deactivate(self):
        self._flaky_active = False

    async def connect(self, *args, **kwargs):
        if self.cnn_count >= self.failing_connections or not self._flaky_active:
            return await super().connect(*args, **kwargs)
        else:
            self.cnn_count += 1
            return BrokenComm()

    def reuse(self, addr, comm):
        pass


@gen_cluster(client=True)
async def test_retry_acquire(c, s, a, b):
    with dask.config.set({"distributed.comm.retry.count": 1}):
        pool = await FlakyConnectionPool(failing_connections=1)
        try:
            semaphore = await Semaphore(
                max_leases=2,
                name="resource_we_want_to_limit",
                scheduler_rpc=pool(s.address),
            )
            pool.activate()

            result = await semaphore.acquire()
            assert result is True

            second = await semaphore.acquire()
            assert second is True
            start = time()
            result = await semaphore.acquire(timeout=0.025)
            stop = time()
            assert stop - start < 0.2
            assert result is False
        finally:
            await pool.close()


@gen_cluster(
    client=True,
    config={
        "distributed.scheduler.locks.lease-timeout": "100ms",
        "distributed.scheduler.locks.lease-validation-interval": "100ms",
    },
)
async def test_late_refresh_does_not_resurrect_timed_out_lease(
    c, s, a, b, monkeypatch
):
    """
    A late heartbeat must never bring a timed-out lease back to life.

    If a task holds the GIL for longer than the lease-timeout, its refresh goes
    stale and the scheduler reclaims the lease. When the refresh finally arrives
    it must be rejected instead of re-registering the dead lease, otherwise the
    semaphore would be overbooked. The client learns from the response that its
    lease has ended and drops it locally.
    """
    import distributed.semaphore as semaphore_module

    clock = {"now": 0.0}
    monkeypatch.setattr(semaphore_module, "time", lambda: clock["now"])

    extension = s.extensions["semaphores"]
    # Drive lease validation manually through the fake clock instead of relying
    # on the wall-clock based periodic callback firing during an await.
    lease_cb = s.periodic_callbacks["semaphore-lease-timeout"]
    lease_cb.stop()
    monkeypatch.setattr(lease_cb, "start", lambda: None)
    name = "x"
    sem = await Semaphore(name=name, max_leases=1)

    assert await sem.acquire()
    lease_id = sem._leases[0]
    assert extension.leases[name] == {lease_id: 0.0}

    # The refresh gets stuck / delayed beyond the lease timeout. Advancing the
    # clock and running the validation reclaims the lease.
    clock["now"] = 0.2
    extension._check_lease_timeout()
    assert lease_id not in extension.leases[name]

    # The late heartbeat for the dead lease is rejected and does not re-create it
    with captured_logger("distributed.semaphore", level=logging.CRITICAL) as caplog:
        refreshed = extension.refresh_leases(name=name, lease_ids=[lease_id])
    assert refreshed == []
    assert lease_id not in extension.leases[name]
    assert "Refreshing an unknown lease ID" in caplog.getvalue()


@gen_cluster(
    client=True,
    config={
        "distributed.scheduler.locks.lease-timeout": "100ms",
        "distributed.scheduler.locks.lease-validation-interval": "100ms",
    },
)
async def test_late_heartbeat_cannot_take_over_new_holder(c, s, a, b, monkeypatch):
    """
    The round of a lease must be verifiable so that a late heartbeat cannot be
    mistaken for the current holder.

    Scenario:
      * The first holder's heartbeat is locked down locally.
      * The clock is advanced until the scheduler reclaims the permit and another
        borrower acquires it.
      * The first holder then sends its late heartbeat followed by a normal, new
        refresh.
    Only the actual borrower keeps the slot; no extra slot is created and the
    first holder learns that its old lease has ended.
    """
    import distributed.semaphore as semaphore_module

    clock = {"now": 0.0}
    monkeypatch.setattr(semaphore_module, "time", lambda: clock["now"])

    extension = s.extensions["semaphores"]
    # Drive lease validation manually through the fake clock instead of relying
    # on the wall-clock based periodic callback firing during an await.
    lease_cb = s.periodic_callbacks["semaphore-lease-timeout"]
    lease_cb.stop()
    monkeypatch.setattr(lease_cb, "start", lambda: None)
    name = "x"
    first = await Semaphore(name=name, max_leases=1)
    second = await Semaphore(name=name, max_leases=1)

    # First holder acquires the single permit. Its heartbeat is frozen locally.
    assert await first.acquire()
    first_lease = first._leases[0]
    first.refresh_callback.stop()
    assert set(extension.leases[name]) == {first_lease}

    # Advance the clock past the lease timeout and let the scheduler reclaim it.
    clock["now"] = 0.2
    extension._check_lease_timeout()
    assert first_lease not in extension.leases[name]
    assert extension.get_value(name) == 0

    # A new, healthy borrower now takes over the permit (a fresh round / lease).
    assert await second.acquire()
    second_lease = second._leases[0]
    assert second_lease != first_lease
    assert set(extension.leases[name]) == {second_lease}

    # The first holder's late heartbeat for the *old* round is rejected. It must
    # neither displace the new holder nor add an additional slot.
    with captured_logger("distributed.semaphore", level=logging.CRITICAL) as caplog:
        refreshed = extension.refresh_leases(name=name, lease_ids=[first_lease])
    assert refreshed == []
    assert "Refreshing an unknown lease ID" in caplog.getvalue()
    assert set(extension.leases[name]) == {second_lease}
    assert extension.get_value(name) == 1

    # Going through the client path informs the first holder that its old lease
    # has ended and prunes it locally.
    assert list(first._leases) == [first_lease]
    await first._refresh_leases()
    assert first_lease not in first._leases

    # The actual borrower's normal, new refresh keeps working and keeps the
    # single slot intact.
    await second._refresh_leases()
    assert set(extension.leases[name]) == {second_lease}
    assert extension.get_value(name) == 1

    # No new acquisition is possible while the actual holder keeps the permit.
    third = await Semaphore(name=name, max_leases=1)
    assert not await third.acquire(timeout=0)
    assert extension.get_value(name) == 1


@gen_cluster(client=True)
async def test_timeout_zero(c, s, a, b):
    # Depending on the internals a timeout zero cannot work, e.g. when the
    # initial try already includes a wait. Since some test cases use this, it is
    # worth testing against.

    sem = await Semaphore()

    assert await sem.acquire(timeout=0)
    assert not await sem.acquire(timeout=0)
    assert await sem.release() is True


@gen_cluster(client=True)
async def test_getvalue(c, s, a, b):
    sem = await Semaphore()

    assert await sem.get_value() == 0
    await sem.acquire()
    assert await sem.get_value() == 1
    assert await sem.release() is True
    assert await sem.get_value() == 0


@gen_cluster(client=True)
async def test_metrics(c, s, a, b):
    from collections import defaultdict

    sem = await Semaphore(name="test", max_leases=5)

    before_acquiring = time()

    assert await sem.acquire()
    assert await sem.acquire()

    expected_average_pending_lease_time = (time() - before_acquiring) / 2
    epsilon = max(0.1, 0.5 * expected_average_pending_lease_time)

    sem_ext = s.extensions["semaphores"]

    actual = sem_ext.metrics.copy()
    assert (
        expected_average_pending_lease_time - epsilon
        <= actual.pop("average_pending_lease_time")["test"]
        <= expected_average_pending_lease_time + epsilon
    )
    expected = {
        "acquire_total": defaultdict(int, {"test": 2}),
        "release_total": defaultdict(int),
        "pending": defaultdict(int, {"test": 0}),
    }
    assert actual == expected


def test_threadpoolworkers_pick_correct_ioloop(cleanup, loop):
    # gh4057

    # About picking appropriate values for the various timings
    # * Sleep time in `access_limited` impacts test runtime but is arbitrary
    # * `lease-timeout` should be smaller than the sleep time. This is what the
    #   test builds on. assuming the leases cannot be refreshed, e.g. wrong
    #   event loop picked / PeriodicCallback never scheduled, the semaphore
    #   would become oversubscribed and the len(protected_resources) becomes
    #   non zero. This should also trigger a log message about "unknown leases"
    #   and fails the test.
    # * `lease-validation-interval` interval should be the smallest quantity.
    #   How often leases are checked for staleness is hard coded atm and a fifth
    #   of the `lease-timeout`. Accounting for this and some jitter, this should
    #   be sufficiently small to ensure smooth operation.

    with dask.config.set(
        {
            "distributed.scheduler.locks.lease-validation-interval": 0.01,
            "distributed.scheduler.locks.lease-timeout": 0.1,
        }
    ):
        with Client(
            processes=False, dashboard_address=":0", threads_per_worker=4, loop=loop
        ) as client:
            sem = Semaphore(max_leases=1, name="database", loop=None)
            assert sem.loop is loop
            protected_resource = []

            def access_limited(val, sem):
                import time

                with sem:
                    assert len(protected_resource) == 0
                    protected_resource.append(val)
                    # Interact with the DB
                    time.sleep(0.01)
                    protected_resource.remove(val)

            client.gather(client.map(access_limited, range(10), sem=sem))
            assert sem.refresh_callback.io_loop is loop


@gen_cluster(client=True)
async def test_release_retry(c, s, a, b):
    """Verify that we can properly retry a semaphore release operation"""
    with dask.config.set({"distributed.comm.retry.count": 1}):
        pool = await FlakyConnectionPool(failing_connections=1)
        try:
            semaphore = await Semaphore(
                max_leases=2,
                name="resource_we_want_to_limit",
                scheduler_rpc=pool(s.address),
            )
            await semaphore.acquire()
            pool.activate()  # Comm chaos starts
            with captured_logger("distributed.utils_comm") as caplog:
                assert await semaphore.release() is True
            logs = caplog.getvalue().split("\n")
            log = logs[0]
            assert log.startswith("Retrying semaphore release:") and log.endswith(
                "after exception in attempt 0/1: "
            )

            assert await semaphore.acquire() is True
            assert await semaphore.release() is True
        finally:
            await pool.close()


@gen_cluster(
    client=True,
    config={
        "distributed.scheduler.locks.lease-timeout": "100ms",
        "distributed.scheduler.locks.lease-validation-interval": "100ms",
    },
)
async def test_release_failure(c, s, a, b, caplog):
    """Don't raise even if release fails: lease will be cleaned up by the
    lease-validation after a specified interval anyway (see config parameters used).
    """

    with dask.config.set({"distributed.comm.retry.count": 1}):
        pool = await FlakyConnectionPool(failing_connections=5)
        try:
            ext = s.extensions["semaphores"]
            name = "foo"
            semaphore = await Semaphore(
                max_leases=2,
                name=name,
                scheduler_rpc=pool(s.address),
            )
            await semaphore.acquire()
            pool.activate()  # Comm chaos starts
            assert await semaphore.release() is False

            pool.deactivate()  # comm chaos stops
            assert ext.get_value(name) == 1  # lease is still registered
            while not (await semaphore.get_value() == 0):
                await asyncio.sleep(0.01)
        finally:
            await pool.close()


@gen_cluster(nthreads=[])
async def test_unpickle_without_client(s):
    """Ensure that the object properly pickle roundtrips even if no client, worker, etc. is active in the given context.

    This typically happens if the object is being deserialized on the scheduler.
    """
    async with Client(s.address, asynchronous=True) as c:
        sem = await Semaphore()
        pickled = pickle.dumps(sem)

    # We do not want to initialize a client during unpickling
    with pytest.raises(ValueError):
        Client.current()

    s2 = pickle.loads(pickled)

    with pytest.raises(ValueError):
        Client.current()

    assert s2.scheduler is None
    await asyncio.sleep(0)
    assert not s2.refresh_callback.is_running()

    with pytest.raises(RuntimeError, match="not properly initialized"):
        await s2.acquire()

    async with Client(s.address, asynchronous=True):
        s3 = pickle.loads(pickled)
        assert await s3.acquire()
