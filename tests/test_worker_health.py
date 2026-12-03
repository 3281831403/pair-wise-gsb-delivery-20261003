"""
Acceptance tests for per-worker health snapshots.

These tests deliberately avoid redis: a single in-memory double of the
:class:`arq.health.HealthStorage` protocol scripts writes, failures and worker
departures in an explicit, deterministic order.
"""
import asyncio
from typing import Optional

from arq.health import WorkerSnapshot, now_ms
from arq.worker import Worker


class FailingWriteError(RuntimeError):
    pass


class InMemoryHealthStorage:
    """
    In-memory stand-in for ``RedisHealthStorage`` shared by every worker on a queue.

    ``fail_writes`` makes the next ``write_snapshot`` calls raise before the value is
    stored, modelling a storage outage; :meth:`block_next_write` blocks a write until the
    test releases it, modelling the slow/blocked write whose result only arrives after
    the worker leaves.
    """

    def __init__(self, health_check_key: str = 'arq:queue:health-check', queue_name: str = 'arq:queue') -> None:
        self.health_check_key = health_check_key
        self.queue_name = queue_name
        self.registry_key = health_check_key + ':workers'
        self.snapshots: dict[str, WorkerSnapshot] = {}
        # registry members are retained even after a snapshot expires/is removed so a
        # restarted worker can still observe earlier generations of the same name
        self.historical_registry: dict[str, int] = {}
        self.legacy: Optional[bytes] = None
        self.fail_writes = 0
        self._gate: Optional[asyncio.Event] = None

    def worker_health_key(self, worker_name: str, generation: int) -> str:
        return f'{self.health_check_key}:{worker_name}:{generation}'

    @staticmethod
    def _member(worker_name: str, generation: int) -> str:
        return f'{worker_name}:{generation}'

    def block_next_write(self) -> asyncio.Event:
        self._gate = asyncio.Event()
        return self._gate

    async def write_snapshot(self, snapshot: WorkerSnapshot, ttl_ms: int) -> None:
        if self._gate is not None:
            gate, self._gate = self._gate, None
            await gate.wait()
        if self.fail_writes:
            self.fail_writes -= 1
            raise FailingWriteError('storage is unavailable')
        key = self.worker_health_key(snapshot.worker_name, snapshot.generation)
        self.snapshots[key] = snapshot
        member = self._member(snapshot.worker_name, snapshot.generation)
        self.historical_registry[member] = snapshot.updated_ms

    async def read_snapshot(self, worker_name: str, generation: int) -> Optional[WorkerSnapshot]:
        return self.snapshots.get(self.worker_health_key(worker_name, generation))

    async def remove_snapshot(self, worker_name: str, generation: int) -> None:
        self.snapshots.pop(self.worker_health_key(worker_name, generation), None)
        # intentionally keep the member in historical_registry: a departed generation
        # still counts when a restarted worker picks its next generation number

    async def queue_snapshots(self) -> list[WorkerSnapshot]:
        return sorted(
            self.snapshots.values(),
            key=lambda snapshot: (snapshot.worker_name, snapshot.generation),
        )

    def historical_generations(self, worker_name: str) -> list[int]:
        prefix = worker_name + ':'
        return [
            int(member.split(':', 1)[1])
            for member in self.historical_registry
            if member.startswith(prefix)
        ]

    async def latest_generation(self, worker_name: str) -> int:
        return max(self.historical_generations(worker_name), default=0)


class FakeRedis:
    """Minimal redis double covering only the calls made by ``record_health``/``close``."""

    def __init__(self, storage: InMemoryHealthStorage) -> None:
        self.storage = storage
        self.queued = 0

    async def zcard(self, queue_name: str) -> int:
        return self.queued

    async def psetex(self, key: str, ttl_ms: int, value: bytes) -> None:
        self.storage.legacy = value

    async def delete(self, *keys: str) -> None:
        for key in keys:
            if key == self.storage.health_check_key:
                self.storage.legacy = None

    async def close(self, close_connection_pool: bool = True) -> None:
        return None


def make_worker(
    storage: InMemoryHealthStorage,
    *,
    worker_name: str,
    health_check_interval: float = 0,
) -> Worker:
    async def noop(ctx):  # pragma: no cover - never invoked here
        return None

    worker = Worker([noop], queue_name=storage.queue_name, redis_pool=FakeRedis(storage), burst=True)
    worker.worker_name = worker_name
    worker.health_check_interval = health_check_interval
    worker._health_storage = storage
    return worker


async def test_independent_snapshots_and_queue_view():
    storage = InMemoryHealthStorage()
    w1 = make_worker(storage, worker_name='w1')
    w2 = make_worker(storage, worker_name='w2')

    await w1.record_health()
    await w2.record_health()

    snapshots = await storage.queue_snapshots()
    assert [(s.worker_name, s.generation) for s in snapshots] == [('w1', 1), ('w2', 1)]
    # each snapshot is independently readable and carries its own timestamp/stats
    assert (await storage.read_snapshot('w1', 1)).stats['queued'] == 0
    assert (await storage.read_snapshot('w2', 1)).updated_ms <= now_ms()
    # legacy queue-wide value is still written for old readers
    assert storage.legacy is not None


async def test_failed_write_does_not_count_as_refreshed():
    storage = InMemoryHealthStorage()
    worker = make_worker(storage, worker_name='w1', health_check_interval=0)
    storage.fail_writes = 1
    assert worker._last_health_check == 0
    await worker.record_health()
    assert worker._last_health_check == 0
    assert storage.legacy is None
    # nothing was stored and no generation was left half-registered
    assert await storage.queue_snapshots() == []

    # the next round (storage recovered) refreshes on the original cadence
    await worker.record_health()
    assert worker._last_health_check > 0
    assert (await storage.read_snapshot('w1', worker.generation)) is not None
    assert storage.legacy is not None


async def test_late_write_after_exit_does_not_resurrect_worker():
    storage = InMemoryHealthStorage()
    w1 = make_worker(storage, worker_name='w1')
    w2 = make_worker(storage, worker_name='w2')

    gate = storage.block_next_write()

    async def blocked_health() -> None:
        await w1.record_health()

    blocked_task = asyncio.create_task(blocked_health())
    # let w1 reach the blocked write
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    # w2 reports normally meanwhile and stays the only live participant
    await w2.record_health()
    assert [s.worker_name for s in await storage.queue_snapshots()] == ['w2']

    # w1 leaves while its write is still blocked
    w1._closed = True
    gate.set()
    await blocked_task

    # the late-arriving write was fenced off: queue view keeps w2 only
    assert [s.worker_name for s in await storage.queue_snapshots()] == ['w2']
    assert await storage.read_snapshot('w1', 1) is None
    # the shared legacy queue-wide value still gives old readers a basic reading
    assert storage.legacy is not None


async def test_restart_generation_is_not_deleted_by_previous_cleanup():
    storage = InMemoryHealthStorage()
    first = make_worker(storage, worker_name='w1')
    await first.record_health()
    assert first.generation == 1
    # the first process departs; its snapshot key goes but the registry still records gen 1
    await storage.remove_snapshot(first.worker_name, first.generation)
    assert await storage.queue_snapshots() == []
    assert await storage.latest_generation('w1') == 1

    # same worker name restarts; allocation scans existing snapshots and picks gen 2
    restarted = make_worker(storage, worker_name='w1')
    restarted.generation = await restarted._allocate_generation(storage)
    assert restarted.generation == 2
    await restarted.record_health()

    # cleaning up the old generation leaves the new one untouched
    await storage.remove_snapshot('w1', 1)
    remaining = await storage.queue_snapshots()
    assert [(s.worker_name, s.generation) for s in remaining] == [('w1', 2)]
