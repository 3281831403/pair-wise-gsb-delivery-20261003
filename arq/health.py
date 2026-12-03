from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Optional, Protocol

from .constants import health_registry_key_suffix, health_worker_key_suffix
from .utils import timestamp_ms

if TYPE_CHECKING:
    from .connections import ArqRedis


@dataclass
class WorkerSnapshot:
    """
    Independently diagnosable health snapshot of a single worker generation.

    A new ``generation`` is assigned every time a worker with the same ``worker_name``
    starts, so snapshots (and their cleanup) never collide across restarts.
    """

    worker_name: str
    generation: int
    queue_name: str
    updated_ms: int
    stats: dict[str, int]

    def to_bytes(self) -> bytes:
        return json.dumps(asdict(self)).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> 'WorkerSnapshot':
        payload = json.loads(data.decode())
        return cls(**payload)


class HealthStorage(Protocol):
    """
    Minimal storage surface used by the worker health machinery.

    Implemented by :class:`RedisHealthStorage` for real redis and by an in-memory
    double in the tests, so acceptance scenarios can script writes and departures
    in a deterministic order without a running redis.
    """

    def worker_health_key(self, worker_name: str, generation: int) -> str:
        ...

    async def write_snapshot(self, snapshot: WorkerSnapshot, ttl_ms: int) -> None:
        ...

    async def read_snapshot(self, worker_name: str, generation: int) -> Optional[WorkerSnapshot]:
        ...

    async def remove_snapshot(self, worker_name: str, generation: int) -> None:
        ...

    async def queue_snapshots(self) -> list[WorkerSnapshot]:
        ...

    async def latest_generation(self, worker_name: str) -> int:
        ...


class RedisHealthStorage:
    """
    Redis-backed :class:`HealthStorage`.

    Each worker generation owns a dedicated key, so a slow or failed write from one
    worker can never overwrite another worker's snapshot. A registry sorted set keeps
    track of which generations participate in the queue. Members are retained when a
    snapshot expires or is removed so a restarted worker can still observe the highest
    generation previously used by a worker with the same name; only the superseded
    members of a worker (older than its latest member) are pruned when the queue view
    is read.
    """

    def __init__(self, redis: 'ArqRedis', health_check_key: str, queue_name: str) -> None:
        self.redis = redis
        self.health_check_key = health_check_key
        self.queue_name = queue_name
        self.registry_key = health_check_key + health_registry_key_suffix

    def worker_health_key(self, worker_name: str, generation: int) -> str:
        return (
            self.health_check_key
            + health_worker_key_suffix
            + worker_name
            + health_worker_key_suffix
            + str(generation)
        )

    @staticmethod
    def _member(worker_name: str, generation: int) -> str:
        return f'{worker_name}:{generation}'

    async def write_snapshot(self, snapshot: WorkerSnapshot, ttl_ms: int) -> None:
        key = self.worker_health_key(snapshot.worker_name, snapshot.generation)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.psetex(key, ttl_ms, snapshot.to_bytes())
            pipe.zadd(self.registry_key, {self._member(snapshot.worker_name, snapshot.generation): snapshot.updated_ms})
            pipe.pexpire(self.registry_key, ttl_ms)
            await pipe.execute()

    async def read_snapshot(self, worker_name: str, generation: int) -> Optional[WorkerSnapshot]:
        data = await self.redis.get(self.worker_health_key(worker_name, generation))
        if data is None:
            return None
        return WorkerSnapshot.from_bytes(data)

    async def remove_snapshot(self, worker_name: str, generation: int) -> None:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.delete(self.worker_health_key(worker_name, generation))
            # keep the registry member: it records that this generation participated,
            # which is what lets a later restart pick a non-colliding generation
            await pipe.execute()

    async def latest_generation(self, worker_name: str) -> int:
        prefix = f'{worker_name}:'
        members = await self.redis.zrange(self.registry_key, 0, -1)
        generations = [
            int(member.decode().split(':', 1)[1])
            for member in members
            if member.decode().startswith(prefix)
        ]
        return max(generations, default=0)

    async def queue_snapshots(self) -> list[WorkerSnapshot]:
        members = await self.redis.zrange(self.registry_key, 0, -1)
        if not members:
            return []
        keys = [self.health_check_key + health_worker_key_suffix + member.decode() for member in members]
        values = await self.redis.mget(keys)
        latest_generation_by_worker: dict[str, int] = {}
        for member in members:
            worker_name, _, generation_text = member.decode().rpartition(':')
            latest_generation_by_worker[worker_name] = max(
                latest_generation_by_worker.get(worker_name, 0), int(generation_text)
            )
        snapshots: list[WorkerSnapshot] = []
        prune_members: list[str] = []
        for member, value in zip(members, values):
            member_text = member.decode()
            worker_name, _, generation_text = member_text.rpartition(':')
            generation = int(generation_text)
            is_latest = latest_generation_by_worker[worker_name] == generation
            if value is None:
                # the latest member of a departed worker is retained so a restart can
                # allocate beyond it; older, superseded members are pruned
                if not is_latest:
                    prune_members.append(member_text)
                continue
            snapshot = WorkerSnapshot.from_bytes(value)
            if not is_latest:
                prune_members.append(member_text)
                continue
            snapshots.append(snapshot)
        if prune_members:
            await self.redis.zrem(self.registry_key, *prune_members)
        snapshots.sort(key=lambda snapshot: (snapshot.worker_name, snapshot.generation))
        return snapshots


async def queue_health(
    redis: 'ArqRedis',
    health_check_key: str,
    queue_name: Optional[str] = None,
) -> list[WorkerSnapshot]:
    """
    Return the live worker snapshots participating in a queue, newest first.

    Snapshots whose key has expired are pruned from the registry. The legacy queue-wide
    ``health_check_key`` (written alongside the snapshots) is untouched, so older readers
    keep working without any migration.
    """
    storage = RedisHealthStorage(redis, health_check_key, queue_name or '')
    snapshots = await storage.queue_snapshots()
    return sorted(snapshots, key=lambda snapshot: snapshot.updated_ms, reverse=True)


def build_stats(
    jobs_complete: int, jobs_failed: int, jobs_retried: int, jobs_ongoing: int, queued: int
) -> dict[str, int]:
    return {
        'j_complete': jobs_complete,
        'j_failed': jobs_failed,
        'j_retried': jobs_retried,
        'j_ongoing': jobs_ongoing,
        'queued': queued,
    }


def format_legacy_health(now_text: str, stats: dict[str, int]) -> str:
    return (
        f'{now_text} j_complete={stats["j_complete"]} j_failed={stats["j_failed"]} '
        f'j_retried={stats["j_retried"]} j_ongoing={stats["j_ongoing"]} queued={stats["queued"]}'
    )


def now_ms() -> int:
    return timestamp_ms()


__all__ = (
    'HealthStorage',
    'RedisHealthStorage',
    'WorkerSnapshot',
    'build_stats',
    'format_legacy_health',
    'now_ms',
    'queue_health',
)
