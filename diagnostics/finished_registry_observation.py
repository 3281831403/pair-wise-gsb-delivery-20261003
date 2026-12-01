"""Deterministic FinishedJobRegistry observation diagnostic.

This module does not change RQ or Redis behaviour.  It builds a small fixture in
an in-memory fake Redis, uses a fake local clock, and records the exact moment a
read, a cleanup write, a passive hash expiry or a test-only read event changes
what an on-call observer can see.

Run from the repository root:

    python -m diagnostics.finished_registry_observation

or directly:

    python diagnostics/finished_registry_observation.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import rq.job as rq_job_module  # noqa: E402
import rq.registry as rq_registry_module  # noqa: E402
from rq.exceptions import NoSuchJobError  # noqa: E402
from rq.job import Job, JobStatus  # noqa: E402
from rq.registry import FinishedJobRegistry  # noqa: E402

QUEUE_NAME = 'diagnostic'
REGISTRY_KEY = 'rq:finished:diagnostic'
BASE_TIMESTAMP = 1_700_000_000
ADVANCE_SECONDS = 60
PAGE_SIZE = 2

CLOCK_FIXED = 'fixed'
CLOCK_ADVANCE = 'advance'
CLOCK_POLICIES = (CLOCK_FIXED, CLOCK_ADVANCE)

MODE_READ_ONLY = 'read_only'
MODE_DEFAULT_PAGE = 'default_page'
MODE_SINGLE_MEMBER = 'single_member'
MODES = (MODE_READ_ONLY, MODE_DEFAULT_PAGE, MODE_SINGLE_MEMBER)

FIXTURE_SPECS = (
    # job id, human role, registry score offset, job-hash expiry offset
    ('expired-index', 'expired index; job hash still live at T', -20, 40),
    ('boundary-index', 'index score exactly at T (inclusive cleanup boundary)', 0, 40),
    ('orphan-index', 'unexpired index; job hash expired before T', 120, -30),
    ('live-job', 'live index and live job hash', 300, 600),
)
FIXTURE_IDS = tuple(spec[0] for spec in FIXTURE_SPECS)
BOUNDARY_ID = 'boundary-index'


@dataclass(frozen=True)
class FixtureSpec:
    job_id: str
    role: str
    score_offset: int
    hash_expiry_offset: int

    def score(self, base: int) -> int:
        return base + self.score_offset

    def hash_expires_at(self, base: int) -> int:
        return base + self.hash_expiry_offset

    def hash_exists_at(self, base: int, timestamp: int) -> bool:
        return self.hash_expires_at(base) > timestamp


FIXTURES = tuple(FixtureSpec(*spec) for spec in FIXTURE_SPECS)


@dataclass
class FakeClock:
    """A local clock that only moves when the diagnostic says so."""

    value: int = BASE_TIMESTAMP

    def now(self) -> int:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value += seconds


@dataclass(frozen=True)
class StateSnapshot:
    zset: tuple[tuple[str, float], ...]
    hashes: tuple[tuple[str, bool], ...]

    @property
    def zset_ids(self) -> tuple[str, ...]:
        return tuple(job_id for job_id, _score in self.zset)

    def rank(self, job_id: str) -> int | None:
        for rank, (member, _score) in enumerate(self.zset):
            if member == job_id:
                return rank
        return None

    def score(self, job_id: str) -> float | None:
        for member, score in self.zset:
            if member == job_id:
                return score
        return None

    def hash_exists(self, job_id: str) -> bool:
        for member, exists in self.hashes:
            if member == job_id:
                return exists
        return False


@dataclass(frozen=True)
class EventRecord:
    seq: int
    clock: int
    category: str
    operation: str
    detail: str
    is_write: bool
    state_changed: bool
    state: StateSnapshot


@dataclass(frozen=True)
class ReadHook:
    """A test-only event fired immediately after a matching Redis read."""

    command: str
    key: str
    member: str | None
    target_key: str
    label: str
    occurrence: int = 1


class FakeRedis:
    """The small Redis surface RQ needs for this diagnostic.

    Only hashes and sorted sets are implemented.  Every command is timestamped
    with the fake clock, and key deadlines are evaluated by the fake clock, not
    by the host clock.
    """

    def __init__(self, clock: FakeClock, zset_key: str, tracked_job_ids: tuple[str, ...]):
        self.clock = clock
        self.zset_key = zset_key
        self.tracked_job_ids = tracked_job_ids
        self.hashes: dict[str, dict[bytes, bytes]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.expires_at: dict[str, int] = {}
        self.events: list[EventRecord] = []
        self.read_hooks: list[ReadHook] = []
        self._read_counts: dict[tuple[str, str, str | None], int] = {}
        self._sequence = 0

    def reset_observations(self) -> None:
        self.events.clear()
        self.read_hooks.clear()
        self._read_counts.clear()
        self._sequence = 0

    def add_read_hook(self, hook: ReadHook) -> None:
        self.read_hooks.append(hook)

    def emit_snapshot(self, label: str) -> StateSnapshot:
        state = self.snapshot()
        self.record('snapshot', label, '', state=state)
        return state

    def record(
        self,
        category: str,
        operation: str,
        detail: str,
        *,
        is_write: bool = False,
        state_changed: bool = False,
        state: StateSnapshot | None = None,
    ) -> EventRecord:
        self._sequence += 1
        event = EventRecord(
            seq=self._sequence,
            clock=self.clock.now(),
            category=category,
            operation=operation,
            detail=detail,
            is_write=is_write,
            state_changed=state_changed,
            state=state if state is not None else self._state_snapshot(),
        )
        self.events.append(event)
        return event

    def snapshot(self) -> StateSnapshot:
        self._expire_due()
        return self._state_snapshot()

    def _state_snapshot(self) -> StateSnapshot:
        members = sorted(self.zsets.get(self.zset_key, {}).items(), key=lambda item: (item[1], item[0]))
        hashes = tuple((job_id, Job.key_for(job_id) in self.hashes) for job_id in self.tracked_job_ids)
        return StateSnapshot(
            zset=tuple((job_id, float(score)) for job_id, score in members),
            hashes=hashes,
        )

    def advance(self, seconds: int) -> None:
        old = self.clock.now()
        self.clock.advance(seconds)
        self.record('clock', 'ADVANCE', f'{old} -> {self.clock.now()} (+{seconds}s)')
        self._expire_due()

    def set_expiry_at(self, key: str, deadline: int) -> None:
        self.expires_at[key] = deadline
        self.record('write', f'EXPIREAT {key} {deadline}', 'fixture setup', is_write=True)

    def _expire_due(self) -> None:
        now = self.clock.now()
        due = sorted((key, deadline) for key, deadline in self.expires_at.items() if deadline <= now)
        if not due:
            return
        for key, _deadline in due:
            self._delete_storage(key)
            del self.expires_at[key]
        for key, deadline in due:
            self.record(
                'expire',
                f'PASSIVE-EXPIRE {key}',
                f'deadline={deadline}',
                state_changed=True,
            )

    def _delete_storage(self, key: str) -> None:
        self.hashes.pop(key, None)
        self.zsets.pop(key, None)

    def _fire_read_hooks(self, command: str, key: str, member: str | None) -> None:
        count_key = (command, key, member)
        count = self._read_counts.get(count_key, 0)
        for hook in list(self.read_hooks):
            if (hook.command, hook.key, hook.member) == count_key and hook.occurrence == count:
                self.read_hooks.remove(hook)
                self.delete(hook.target_key, _cause=hook.label)

    def _record_read(
        self,
        command: str,
        key: str,
        member: str | None,
        operation: str,
        detail: str,
    ) -> None:
        count_key = (command, key, member)
        self._read_counts[count_key] = self._read_counts.get(count_key, 0) + 1
        self.record('read', operation, detail)
        self._fire_read_hooks(command, key, member)

    @staticmethod
    def _score(value: float | int | str) -> float:
        if isinstance(value, str):
            if value == '-inf':
                return float('-inf')
            if value == '+inf':
                return float('inf')
        return float(value)

    def zadd(self, key: str, mapping: dict[str, float | int], xx: bool = False, **_kwargs: Any) -> int:
        self._expire_due()
        values = self.zsets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            member = str(member)
            if xx and member not in values:
                continue
            if member not in values:
                added += 1
            values[member] = self._score(score)
        self.record(
            'write',
            f'ZADD {key} {mapping}',
            f'added={added}',
            is_write=True,
            state_changed=added > 0,
        )
        return added

    def zrem(self, key: str, *members: str) -> int:
        self._expire_due()
        values = self.zsets.get(key, {})
        removed = 0
        for member in members:
            if member in values:
                del values[member]
                removed += 1
        self.record(
            'write',
            f'ZREM {key} {list(members)}',
            f'removed={removed}',
            is_write=True,
            state_changed=removed > 0,
        )
        return removed

    def zremrangebyscore(self, key: str, minimum: float | str, maximum: float | str) -> int:
        self._expire_due()
        low = self._score(minimum)
        high = self._score(maximum)
        values = self.zsets.get(key, {})
        members = sorted(
            (member for member, score in values.items() if low <= score <= high),
            key=lambda member: (values[member], member),
        )
        for member in members:
            del values[member]
        self.record(
            'write',
            f'ZREMRANGEBYSCORE {key} {minimum} {maximum}',
            f'removed={len(members)} {members}',
            is_write=True,
            state_changed=bool(members),
        )
        return len(members)

    def _ordered_members(self, key: str, desc: bool = False) -> list[tuple[str, float]]:
        values = self.zsets.get(key, {})
        members = sorted(values.items(), key=lambda item: (item[1], item[0]))
        if desc:
            members.reverse()
        return members

    def zrange(self, key: str, start: int, end: int, desc: bool = False) -> list[str]:
        self._expire_due()
        members = self._ordered_members(key, desc=desc)
        stop = None if end == -1 else end + 1
        result = [member for member, _score in members[start:stop]]
        self._record_read(
            'ZRANGE',
            key,
            None,
            f'ZRANGE {key} {start} {end}' + (' DESC' if desc else ''),
            str(result),
        )
        return result

    def zrangebyscore(self, key: str, minimum: float | str, maximum: float | str) -> list[str]:
        self._expire_due()
        low = self._score(minimum)
        high = self._score(maximum)
        result = [
            member
            for member, score in self._ordered_members(key)
            if low <= score <= high
        ]
        self._record_read(
            'ZRANGEBYSCORE',
            key,
            None,
            f'ZRANGEBYSCORE {key} {minimum} {maximum}',
            str(result),
        )
        return result

    def zscore(self, key: str, member: str) -> float | None:
        self._expire_due()
        result = self.zsets.get(key, {}).get(str(member))
        self._record_read(
            'ZSCORE',
            key,
            str(member),
            f'ZSCORE {key} {member}',
            'None' if result is None else str(result),
        )
        return result

    def zcard(self, key: str) -> int:
        self._expire_due()
        result = len(self.zsets.get(key, {}))
        self._record_read('ZCARD', key, None, f'ZCARD {key}', str(result))
        return result

    def hset(self, key: str, mapping: dict[Any, Any] | None = None, **_kwargs: Any) -> int:
        self._expire_due()
        values = self.hashes.setdefault(key, {})
        added = 0
        for field, value in (mapping or {}).items():
            encoded_field = _bytes(field)
            if encoded_field not in values:
                added += 1
            values[encoded_field] = _bytes(value)
        self.record(
            'write',
            f'HSET {key}',
            f'added={added} fields={len(mapping or {})}',
            is_write=True,
            state_changed=added > 0,
        )
        return added

    def hgetall(self, key: str) -> dict[bytes, bytes]:
        self._expire_due()
        result = dict(self.hashes.get(key, {}))
        self._record_read('HGETALL', key, None, f'HGETALL {key}', f'{len(result)} fields')
        return result

    def exists(self, *keys: str) -> int:
        self._expire_due()
        result = sum(1 for key in keys if key in self.hashes or key in self.zsets)
        joined = ' '.join(keys)
        self._record_read('EXISTS', joined, None, f'EXISTS {joined}', str(result))
        return result

    def delete(self, *keys: str, _cause: str | None = None) -> int:
        self._expire_due()
        removed = 0
        for key in keys:
            if key in self.hashes or key in self.zsets:
                removed += 1
            self._delete_storage(key)
            self.expires_at.pop(key, None)
        detail = f'deleted={removed}'
        if _cause:
            detail += f' [fixture read event: {_cause}]'
        self.record(
            'write',
            f'DEL {" ".join(keys)}',
            detail,
            is_write=True,
            state_changed=removed > 0,
        )
        return removed

    def expire(self, key: str, ttl: int) -> bool:
        self._expire_due()
        exists = key in self.hashes or key in self.zsets
        if exists:
            self.expires_at[key] = self.clock.now() + int(ttl)
        self.record(
            'write',
            f'EXPIRE {key} {ttl}',
            f'exists={int(exists)}',
            is_write=True,
            state_changed=exists,
        )
        return exists


def _bytes(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, Enum):
        value = value.value
    return str(value).encode('utf-8')


@contextmanager
def patched_rq_clock(clock: FakeClock) -> Iterator[None]:
    """Make RQ's cleanup and Job timestamps follow the fake clock."""

    old_registry_timestamp = rq_registry_module.current_timestamp
    old_job_now = rq_job_module.now

    def fake_now() -> datetime:
        return datetime.fromtimestamp(clock.now(), timezone.utc)

    rq_registry_module.current_timestamp = clock.now
    rq_job_module.now = fake_now
    try:
        yield
    finally:
        rq_registry_module.current_timestamp = old_registry_timestamp
        rq_job_module.now = old_job_now


@dataclass(frozen=True)
class ScenarioResult:
    mode: str
    clock_policy: str
    operation: str
    observed_at: int
    read_result: tuple[str, ...] | tuple[tuple[str, str], ...]
    initial: StateSnapshot
    before: StateSnapshot
    after: StateSnapshot
    final: StateSnapshot
    fetch_results: tuple[tuple[str, str], ...]
    events: tuple[EventRecord, ...]

    def fetch_result(self, job_id: str) -> str:
        return dict(self.fetch_results)[job_id]


@dataclass(frozen=True)
class DiagnosticReport:
    base_timestamp: int
    advance_seconds: int
    fixtures: tuple[FixtureSpec, ...]
    scenarios: tuple[ScenarioResult, ...]
    repeat_equal: bool | None
    fingerprint: str | None


def build_fixture(base: int) -> tuple[FakeClock, FakeRedis, FinishedJobRegistry]:
    clock = FakeClock(base)
    connection = FakeRedis(clock, REGISTRY_KEY, FIXTURE_IDS)
    registry = FinishedJobRegistry(name=QUEUE_NAME, connection=connection)

    for spec in FIXTURES:
        connection.zadd(REGISTRY_KEY, {spec.job_id: spec.score(base)})
        if spec.hash_exists_at(base, base):
            job = Job.create(
                'rq.utils.now',
                connection=connection,
                id=spec.job_id,
                origin=QUEUE_NAME,
                status=JobStatus.FINISHED,
                description=spec.role,
                result_ttl=spec.hash_expiry_offset,
            )
            job.created_at = datetime.fromtimestamp(base, timezone.utc)
            job.ended_at = datetime.fromtimestamp(base, timezone.utc)
            job.save()
            connection.set_expiry_at(job.key, spec.hash_expires_at(base))

    connection.reset_observations()
    return clock, connection, registry


def _arm_read_event(connection: FakeRedis, mode: str) -> None:
    """Make a read expose a different hash before and after the query.

    This is deliberately a fixture event, not RQ behaviour.  It deletes the
    boundary job hash immediately after the first relevant read.  The report
    labels the resulting DEL so it cannot be mistaken for cleanup.
    """

    if mode == MODE_SINGLE_MEMBER:
        hook = ReadHook(
            command='ZSCORE',
            key=REGISTRY_KEY,
            member=BOUNDARY_ID,
            target_key=Job.key_for(BOUNDARY_ID),
            label=f'first ZSCORE({BOUNDARY_ID})',
        )
    else:
        hook = ReadHook(
            command='ZRANGE',
            key=REGISTRY_KEY,
            member=None,
            target_key=Job.key_for(BOUNDARY_ID),
            label='first registry ZRANGE',
        )
    connection.add_read_hook(hook)


def _observe(registry: FinishedJobRegistry, mode: str) -> tuple[tuple[Any, ...], str]:
    if mode == MODE_READ_ONLY:
        result = tuple(registry.get_job_ids(cleanup=False))
        operation = 'registry.get_job_ids(cleanup=False)'
    elif mode == MODE_DEFAULT_PAGE:
        result = tuple(registry.get_job_ids())
        operation = 'registry.get_job_ids()  # start=0, end=-1, cleanup=True (defaults)'
    elif mode == MODE_SINGLE_MEMBER:
        result = tuple(
            (job_id, 'present' if job_id in registry else 'absent')
            for job_id in FIXTURE_IDS
        )
        operation = 'job_id in registry  # one ZSCORE per member'
    else:
        raise ValueError(f'Unknown mode: {mode}')
    return result, operation


def run_scenario(mode: str, clock_policy: str, base: int = BASE_TIMESTAMP) -> ScenarioResult:
    clock, connection, registry = build_fixture(base)
    _arm_read_event(connection, mode)

    with patched_rq_clock(clock):
        initial = connection.emit_snapshot('fixture ready')
        if clock_policy == CLOCK_ADVANCE:
            connection.advance(ADVANCE_SECONDS)
        before = connection.emit_snapshot('before observation')
        observed_at = clock.now()

        read_result, operation = _observe(registry, mode)
        after = connection.emit_snapshot('after observation')

        fetch_results: list[tuple[str, str]] = []
        for spec in FIXTURES:
            try:
                job = Job.fetch(spec.job_id, connection=connection)
            except NoSuchJobError:
                fetch_results.append((spec.job_id, 'NoSuchJobError'))
                connection.record('fetch', f'Job.fetch({spec.job_id})', 'NoSuchJobError')
            else:
                status = job.get_status(refresh=False)
                fetch_results.append((spec.job_id, f'ok ({status.value})'))
                connection.record('fetch', f'Job.fetch({spec.job_id})', f'ok ({status.value})')

        final = connection.emit_snapshot('final')

    return ScenarioResult(
        mode=mode,
        clock_policy=clock_policy,
        operation=operation,
        observed_at=observed_at,
        read_result=read_result,
        initial=initial,
        before=before,
        after=after,
        final=final,
        fetch_results=tuple(fetch_results),
        events=tuple(connection.events),
    )


def run_diagnostic(*, verify_repeat: bool = True, base: int = BASE_TIMESTAMP) -> DiagnosticReport:
    scenarios = tuple(
        run_scenario(mode, clock_policy, base=base)
        for clock_policy in CLOCK_POLICIES
        for mode in MODES
    )

    repeat_equal: bool | None = None
    fingerprint: str | None = None
    if verify_repeat:
        repeated = tuple(
            run_scenario(mode, clock_policy, base=base)
            for clock_policy in CLOCK_POLICIES
            for mode in MODES
        )
        first_payload = _canonical_scenarios(scenarios)
        second_payload = _canonical_scenarios(repeated)
        repeat_equal = first_payload == second_payload
        fingerprint = hashlib.sha256(first_payload.encode('utf-8')).hexdigest()

    return DiagnosticReport(
        base_timestamp=base,
        advance_seconds=ADVANCE_SECONDS,
        fixtures=FIXTURES,
        scenarios=scenarios,
        repeat_equal=repeat_equal,
        fingerprint=fingerprint,
    )


def _canonical_scenarios(scenarios: tuple[ScenarioResult, ...]) -> str:
    payload = [scenario_to_dict(scenario) for scenario in scenarios]
    return json.dumps(payload, sort_keys=True, separators=(',', ':'))


def state_to_dict(state: StateSnapshot) -> dict[str, Any]:
    return {
        'zset': [[job_id, score] for job_id, score in state.zset],
        'hashes': [[job_id, exists] for job_id, exists in state.hashes],
    }


def event_to_dict(event: EventRecord) -> dict[str, Any]:
    return {
        'seq': event.seq,
        'clock': event.clock,
        'category': event.category,
        'operation': event.operation,
        'detail': event.detail,
        'is_write': event.is_write,
        'state_changed': event.state_changed,
        'state': state_to_dict(event.state),
    }


def scenario_to_dict(scenario: ScenarioResult) -> dict[str, Any]:
    return {
        'mode': scenario.mode,
        'clock_policy': scenario.clock_policy,
        'operation': scenario.operation,
        'observed_at': scenario.observed_at,
        'read_result': scenario.read_result,
        'initial': state_to_dict(scenario.initial),
        'before': state_to_dict(scenario.before),
        'after': state_to_dict(scenario.after),
        'final': state_to_dict(scenario.final),
        'fetch_results': dict(scenario.fetch_results),
        'events': [event_to_dict(event) for event in scenario.events],
    }


def report_to_dict(report: DiagnosticReport) -> dict[str, Any]:
    return {
        'base_timestamp': report.base_timestamp,
        'advance_seconds': report.advance_seconds,
        'fixtures': [
            {
                'job_id': spec.job_id,
                'role': spec.role,
                'score': spec.score(report.base_timestamp),
                'hash_expires_at': spec.hash_expires_at(report.base_timestamp),
            }
            for spec in report.fixtures
        ],
        'scenarios': [scenario_to_dict(scenario) for scenario in report.scenarios],
        'repeat_equal': report.repeat_equal,
        'fingerprint': report.fingerprint,
    }


def _fmt_clock(timestamp: int) -> str:
    rendered = datetime.fromtimestamp(timestamp, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return f'{timestamp} ({rendered})'


def _fmt_score(base: int, score: float | None) -> str:
    if score is None:
        return '-'
    delta = int(round(score - base))
    if delta > 0:
        relative = f'T+{delta}'
    elif delta < 0:
        relative = f'T{delta}'
    else:
        relative = 'T'
    return f'{relative}/{int(round(score))}'


def _fmt_zset(state: StateSnapshot, base: int) -> str:
    if not state.zset:
        return '(empty)'
    return ' -> '.join(f'{job_id}@{_fmt_score(base, score)}' for job_id, score in state.zset)


def _fmt_hashes(state: StateSnapshot) -> str:
    return ', '.join(f'{job_id}={"present" if exists else "absent"}' for job_id, exists in state.hashes)


def _fmt_rank(state: StateSnapshot, job_id: str) -> str:
    rank = state.rank(job_id)
    return '-' if rank is None else str(rank)


def _fmt_read_result(scenario: ScenarioResult) -> str:
    if scenario.mode == MODE_SINGLE_MEMBER:
        return ', '.join(f'{job_id}={value}' for job_id, value in scenario.read_result)
    return str(list(scenario.read_result))


def _ids_between(before: StateSnapshot, after: StateSnapshot) -> list[str]:
    after_ids = set(after.zset_ids)
    return [job_id for job_id in before.zset_ids if job_id not in after_ids]


def _cleanup_removed(scenario: ScenarioResult) -> list[str]:
    changed_cleanup = any(
        event.is_write and event.state_changed and event.operation.startswith('ZREMRANGEBYSCORE')
        for event in scenario.events
    )
    if not changed_cleanup:
        return []
    return _ids_between(scenario.before, scenario.after)


def _read_event_label(scenario: ScenarioResult) -> str:
    events = [event for event in scenario.events if 'fixture read event' in event.detail]
    if not events:
        return 'not fired'
    return '; '.join(
        f'{event.operation} ({event.detail.split("deleted=")[-1].split(" ")[0]} deleted)'
        for event in events
    )


def _hash_change_source(scenario: ScenarioResult, job_id: str) -> str:
    before = scenario.before.hash_exists(job_id)
    after = scenario.after.hash_exists(job_id)
    if before and not after:
        read_event = any(
            'fixture read event' in event.detail and job_id in event.operation
            for event in scenario.events
        )
        if read_event:
            return 'fixture read DEL'
        expired = any(
            event.category == 'expire' and job_id in event.operation
            for event in scenario.events
        )
        if expired:
            return 'job hash TTL expiry'
        return 'other'
    if not before:
        return 'already expired before query'
    return 'unchanged'


def _scenario_summary_row(scenario: ScenarioResult) -> str:
    cleanup_removed = _cleanup_removed(scenario)
    absent_before = [
        job_id for job_id, exists in scenario.before.hashes if not exists
    ]
    still_fetchable = [
        job_id
        for job_id in cleanup_removed
        if scenario.fetch_result(job_id).startswith('ok')
    ]
    return (
        f'| `{scenario.mode}` | {scenario.clock_policy} | `{_fmt_read_result(scenario)}` | '
        f'{", ".join(cleanup_removed) or "-"} | '
        f'{", ".join(absent_before) or "-"} | '
        f'{_read_event_label(scenario)} | '
        f'{", ".join(still_fetchable) or "-"} |'
    )


def _scenario_notes(scenario: ScenarioResult) -> list[str]:
    before_ids = list(scenario.before.zset_ids)
    after_ids = list(scenario.after.zset_ids)
    removed = _ids_between(scenario.before, scenario.after)
    cleanup_events = [
        event
        for event in scenario.events
        if event.is_write and event.operation.startswith('ZREMRANGEBYSCORE')
    ]
    read_events = [event for event in scenario.events if 'fixture read event' in event.detail]
    expired_before_query = [
        job_id
        for job_id, exists in scenario.initial.hashes
        if exists and not scenario.before.hash_exists(job_id)
    ]
    already_absent = [
        job_id
        for job_id, exists in scenario.initial.hashes
        if not exists
    ]
    still_fetchable = [
        job_id for job_id in removed if scenario.fetch_result(job_id).startswith('ok')
    ]
    missing_hash_after = [
        job_id for job_id in after_ids if not scenario.after.hash_exists(job_id)
    ]
    page_before = before_ids[:PAGE_SIZE]
    page_after = after_ids[:PAGE_SIZE]

    notes = []
    if cleanup_events:
        rendered = '; '.join(
            f'{event.operation} -> {event.detail}' for event in cleanup_events
        )
        notes.append(f'query-triggered cleanup write: {rendered}')
    else:
        notes.append('query-triggered cleanup write: none (this read path never calls cleanup)')

    notes.append(
        'indexes at/before the observation clock: '
        + (', '.join(job_id for job_id, score in scenario.before.zset if score <= scenario.observed_at) or 'none')
    )
    notes.append(
        'hashes already absent at fixture time: ' + (', '.join(already_absent) or 'none')
    )
    if scenario.clock_policy == CLOCK_ADVANCE:
        notes.append(
            f'hashes expired by advancing the clock +{ADVANCE_SECONDS}s: '
            + (', '.join(expired_before_query) or 'none')
        )
    if read_events:
        notes.append(
            'read-triggered fixture event: '
            + '; '.join(f'{event.operation} -> {event.detail}' for event in read_events)
        )
    else:
        notes.append('read-triggered fixture event: not fired')
    notes.append(
        f'page of {PAGE_SIZE} before query: {page_before or "[]"}; after query: {page_after or "[]"}'
    )
    notes.append(
        'removed by cleanup but still readable via Job.fetch: '
        + (', '.join(still_fetchable) or 'none')
    )
    notes.append(
        'indexes still listed without a job hash after query: '
        + (', '.join(missing_hash_after) or 'none')
    )
    return notes


def render_markdown(report: DiagnosticReport) -> str:
    base = report.base_timestamp
    lines: list[str] = []
    lines.append('# FinishedJobRegistry observation diagnostic')
    lines.append('')
    lines.append(
        'This is a read-only diagnostic over a fake clock and in-memory fake Redis. '
        'It does not change RQ or Redis behaviour.'
    )
    lines.append('')
    lines.append('## Clock and fixture')
    lines.append('')
    lines.append(f'- Base clock: `{_fmt_clock(base)}`')
    lines.append(
        f'- Advancing policy: `+{report.advance_seconds}s` -> `{_fmt_clock(base + report.advance_seconds)}`'
    )
    lines.append(f'- Queue/registry: `{QUEUE_NAME}` / `{REGISTRY_KEY}`')
    lines.append('')
    lines.append('| job id | role | registry score | job hash expires |')
    lines.append('| --- | --- | --- | --- |')
    for spec in report.fixtures:
        lines.append(
            f'| `{spec.job_id}` | {spec.role} | `{_fmt_score(base, spec.score(base))}` | '
            f'`{_fmt_score(base, spec.hash_expires_at(base))}` |'
        )
    lines.append('')
    lines.append('`T` is the base timestamp. Sorted-set order is `(score, member id)`; lower scores are earlier pages.')
    lines.append(
        'The fixture intentionally decouples each registry score from its job-hash TTL so index cleanup '
        'and hash expiry can be attributed separately. RQ normally derives both from the same `result_ttl` '
        'but they are still two independent redis mechanisms.'
    )
    lines.append('')
    lines.append('## Cross-scenario summary')
    lines.append('')
    lines.append(
        '| mode | clock | read result | removed by cleanup | hashes absent before query | read event | '
        'removed but still fetchable |'
    )
    lines.append('| --- | --- | --- | --- | --- | --- | --- |')
    for scenario in report.scenarios:
        lines.append(_scenario_summary_row(scenario))
    lines.append('')

    for scenario in report.scenarios:
        lines.append(f'## {scenario.mode} / {scenario.clock_policy} clock')
        lines.append('')
        lines.append(f'- Observation: `{scenario.operation}`')
        lines.append(f'- Observed at: `{_fmt_clock(scenario.observed_at)}`')
        lines.append(f'- Read result: `{_fmt_read_result(scenario)}`')
        lines.append('')
        lines.append(
            '| job id | role | score @ fixture | rank @ fixture | hash @ fixture | '
            'rank @ before | hash @ before | rank @ after | hash @ after | Job.fetch @ after |'
        )
        lines.append('| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |')
        for spec in report.fixtures:
            lines.append(
                f'| `{spec.job_id}` | {spec.role} | '
                f'`{_fmt_score(base, scenario.initial.score(spec.job_id))}` | '
                f'{_fmt_rank(scenario.initial, spec.job_id)} | '
                f'{"present" if scenario.initial.hash_exists(spec.job_id) else "absent"} | '
                f'{_fmt_rank(scenario.before, spec.job_id)} | '
                f'{"present" if scenario.before.hash_exists(spec.job_id) else "absent"} | '
                f'{_fmt_rank(scenario.after, spec.job_id)} | '
                f'{"present" if scenario.after.hash_exists(spec.job_id) else "absent"} | '
                f'`{scenario.fetch_result(spec.job_id)}` |'
            )
        lines.append('')
        lines.append('### Per-item verdict')
        lines.append('')
        lines.append(
            '| job id | removed by query cleanup? | hash before query | hash after query | '
            'hash change source | Job.fetch after |'
        )
        lines.append('| --- | --- | --- | --- | --- | --- |')
        cleanup_removed = set(_cleanup_removed(scenario))
        for spec in report.fixtures:
            lines.append(
                f'| `{spec.job_id}` | '
                f'{"yes" if spec.job_id in cleanup_removed else "no"} | '
                f'{"present" if scenario.before.hash_exists(spec.job_id) else "absent"} | '
                f'{"present" if scenario.after.hash_exists(spec.job_id) else "absent"} | '
                f'{_hash_change_source(scenario, spec.job_id)} | '
                f'`{scenario.fetch_result(spec.job_id)}` |'
            )
        lines.append('')
        lines.append('### Timeline')
        lines.append('')
        lines.append(
            '| # | clock | kind | operation | detail | ordered zset | hashes | state change? | write? |'
        )
        lines.append('| --- | --- | --- | --- | --- | --- | --- | --- | --- |')
        for event in scenario.events:
            if not event.is_write:
                write_label = '-'
            elif event.state_changed:
                write_label = 'write (changed)'
            else:
                write_label = 'write (no-op)'
            detail = event.detail.replace('|', '\\|')
            operation = event.operation.replace('|', '\\|')
            lines.append(
                f'| {event.seq} | {event.clock} | {event.category} | `{operation}` | '
                f'{detail} | {_fmt_zset(event.state, base)} | {_fmt_hashes(event.state)} | '
                f'{"yes" if event.state_changed else "no"} | {write_label} |'
            )
        lines.append('')
        lines.append('### Causal notes')
        lines.append('')
        for note in _scenario_notes(scenario):
            lines.append(f'- {note}')
        lines.append('')

    lines.append('## Factor -> cell map')
    lines.append('')
    lines.append('| factor | what it changes | affected report cells |')
    lines.append('| --- | --- | --- |')
    lines.append(
        '| index expiry | A registry member whose score is `<= now` is removed by cleanup. '
        '`ZREMRANGEBYSCORE ... 0 now` is inclusive, so score `== now` is removed too. | '
        '`rank @ before/after`, `read result`, `removed by cleanup` |'
    )
    lines.append(
        '| job expiry | A job hash TTL is independent of the sorted-set score. '
        'The index can still be listed while `Job.fetch` raises `NoSuchJobError`. | '
        '`hash @ fixture/before/after`, `Job.fetch @ after`, `listed without a job hash` |'
    )
    lines.append(
        '| query page ordering | Rank is derived from `(score, member id)`. '
        'Expired members that have not been cleaned still occupy early ranks, '
        'so removing them shifts later pages forward. | '
        '`rank @ before/after`, `page of N before/after` |'
    )
    lines.append(
        '| read fixture event | Test-only `DEL` fired immediately after a read. It changes hash existence, '
        'not sorted-set membership, and is labelled in the timeline. | `hash @ after` |'
    )
    lines.append('')
    lines.append('## Reproducibility')
    lines.append('')
    if report.repeat_equal is None:
        lines.append('- Repeat check: disabled')
    elif report.repeat_equal:
        lines.append(
            '- Two independent runs produced identical causal payloads: '
            f'`PASS` (`sha256={report.fingerprint}`)'
        )
    else:
        lines.append(f'- Two independent runs produced different payloads: `FAIL` (`sha256={report.fingerprint}`)')
    lines.append('')
    return '\n'.join(lines)


def render_json(report: DiagnosticReport) -> str:
    return json.dumps(report_to_dict(report), indent=2, sort_keys=True) + '\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--format',
        choices=('markdown', 'json'),
        default='markdown',
        help='Output format (default: markdown).',
    )
    parser.add_argument(
        '--output',
        type=Path,
        help='Write the report to this file instead of stdout.',
    )
    parser.add_argument(
        '--no-repeat-check',
        action='store_true',
        help='Skip the second independent run used to verify determinism.',
    )
    args = parser.parse_args(argv)

    report = run_diagnostic(verify_repeat=not args.no_repeat_check)
    rendered = render_json(report) if args.format == 'json' else render_markdown(report)

    if args.output:
        args.output.write_text(rendered, encoding='utf-8', newline='\n')
    else:
        print(rendered)

    if report.repeat_equal is False:
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
