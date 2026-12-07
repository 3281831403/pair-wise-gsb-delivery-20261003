from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import textwrap
import typing

import pytest

import portalocker
from portalocker import utils

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def publish_counter(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[pathlib.Path, pathlib.Path]] = []
    real_publish = utils._publish_exclusive

    def counted_publish(source: str, destination: pathlib.Path) -> None:
        calls.append((pathlib.Path(source), destination))
        real_publish(source, destination)

    monkeypatch.setattr(utils, '_publish_exclusive', counted_publish)
    return calls


def test_publish_returns_bound_target_and_file_identity(
    tmp_path: pathlib.Path,
) -> None:
    target = tmp_path / 'lists' / 'manifest.json'
    records = tmp_path / 'records'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='basic',
        record_directory=records,
    )
    payload = b'{"items": ["a", "b"]}'

    result = coordinator.publish(payload=payload)

    assert result.status is portalocker.PublishStatus.PUBLISHED
    assert result.publication_performed is True
    assert result.target == target.absolute()
    assert target.read_bytes() == payload
    assert result.credential.target_identity == (
        portalocker.FileIdentity.from_path(target)
    )
    assert result.credential.parent_identity == (
        portalocker.FileIdentity.from_path(target.parent)
    )

    record = json.loads(coordinator.record_path.read_text(encoding='utf-8'))
    assert record['state'] == 'published'
    assert record['publication_count'] == 1
    assert record['credential']['target_identity'] == (
        result.credential.target_identity.to_dict()
    )
    assert coordinator.lock_path.exists()

    function_result = portalocker.publish_atomic(
        tmp_path / 'function.json',
        operation_id='function',
        record_directory=records,
        payload=b'function',
    )
    assert function_result.status is portalocker.PublishStatus.PUBLISHED


def test_confirmed_retry_recovers_without_second_publication(
    tmp_path: pathlib.Path,
    publish_counter: list[tuple[pathlib.Path, pathlib.Path]],
) -> None:
    target = tmp_path / 'manifest.json'
    records = tmp_path / 'records'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='retry',
        record_directory=records,
    )
    payload = b'confirmed manifest'

    first = coordinator.publish(payload=payload)
    first_identity = first.credential.target_identity
    first_inode = target.stat().st_ino

    assert first.status is portalocker.PublishStatus.PUBLISHED
    assert len(publish_counter) == 1

    retry = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='retry',
        record_directory=records,
    ).publish(payload=b'different bytes are irrelevant')

    assert retry.status is portalocker.PublishStatus.RECOVERED
    assert retry.publication_performed is False
    assert retry.reason == 'previous_published_identity_verified'
    assert retry.credential.target_identity == first_identity
    assert retry.previous_credential == first.credential
    assert len(publish_counter) == 1
    assert target.stat().st_ino == first_inode
    assert target.read_bytes() == payload

    assert coordinator.publish(payload=payload).status is (
        portalocker.PublishStatus.RECOVERED
    )
    assert len(publish_counter) == 1
    record = json.loads(coordinator.record_path.read_text(encoding='utf-8'))
    assert record['publication_count'] == 1


def test_interrupted_after_publication_recovers_without_second_publication(
    tmp_path: pathlib.Path,
    publish_counter: list[tuple[pathlib.Path, pathlib.Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / 'manifest.json'
    records = tmp_path / 'records'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='interrupted-completion',
        record_directory=records,
    )
    payload = b'published before the receipt was saved'

    def abort_before_credential(
        self: portalocker.AtomicPublishCoordinator,
        record: dict[str, typing.Any],
    ) -> portalocker.PublishResult:
        raise RuntimeError('completion credential was not saved')

    monkeypatch.setattr(
        portalocker.atomic_publish.AtomicPublishCoordinator,
        '_confirm_published',
        abort_before_credential,
    )
    with pytest.raises(RuntimeError, match='completion credential'):
        coordinator.publish(payload=payload)

    assert target.read_bytes() == payload
    assert len(publish_counter) == 1
    assert json.loads(
        coordinator.record_path.read_text(encoding='utf-8'),
    )['state'] == 'staged'

    recovered = coordinator.publish(payload=b'different content')

    assert recovered.status is portalocker.PublishStatus.RECOVERED
    assert recovered.publication_performed is False
    assert recovered.target == target.absolute()
    assert recovered.reason == 'previous_published_identity_verified'
    assert target.read_bytes() == payload
    assert len(publish_counter) == 1
    record = json.loads(coordinator.record_path.read_text(encoding='utf-8'))
    assert record['state'] == 'published'
    assert record['publication_count'] == 1


def test_body_failure_does_not_block_a_later_attempt(
    tmp_path: pathlib.Path,
    publish_counter: list[tuple[pathlib.Path, pathlib.Path]],
) -> None:
    target = tmp_path / 'manifest.json'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='body-failure',
        record_directory=tmp_path / 'records',
    )

    def fail_body(handle: typing.IO[bytes]) -> None:
        handle.write(b'incomplete')
        raise RuntimeError('body failed')

    with pytest.raises(RuntimeError, match='body failed'):
        coordinator.publish(writer=fail_body)

    assert not target.exists()
    assert len(publish_counter) == 0
    record = json.loads(coordinator.record_path.read_text(encoding='utf-8'))
    assert record['state'] == 'body_failed'
    assert record['publication_count'] == 0

    retried = coordinator.publish(payload=b'complete')
    assert retried.status is portalocker.PublishStatus.PUBLISHED
    assert retried.publication_performed is True
    assert target.read_bytes() == b'complete'
    assert len(publish_counter) == 1
    record = json.loads(coordinator.record_path.read_text(encoding='utf-8'))
    assert record['publication_count'] == 1


def test_publication_failure_preserves_staging_and_blocks_retry(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / 'manifest.json'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='publication-failure',
        record_directory=tmp_path / 'records',
    )
    payload = b'complete payload waiting for publication'

    def fail_publication(source: str, destination: pathlib.Path) -> None:
        assert destination == target
        raise OSError('publication failed')

    monkeypatch.setattr(utils, '_publish_exclusive', fail_publication)

    with pytest.raises(OSError, match='publication failed') as exc_info:
        coordinator.publish(payload=payload)

    staging = pathlib.Path(getattr(exc_info.value, 'payload_path'))
    assert staging.exists()
    assert staging.read_bytes() == payload
    result = getattr(exc_info.value, 'publish_result')
    assert result.status is portalocker.PublishStatus.FAILED
    assert result.credential.staging == str(staging)
    assert not target.exists()

    retry = coordinator.publish(payload=b'new content')
    assert retry.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert retry.reason == 'publication_failed:OSError'
    assert not target.exists()
    assert staging.read_bytes() == payload


def test_same_content_replacement_is_not_a_published_retry(
    tmp_path: pathlib.Path,
) -> None:
    target = tmp_path / 'manifest.json'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='replacement',
        record_directory=tmp_path / 'records',
    )
    payload = b'identical bytes, different file'
    assert coordinator.publish(payload=payload).status is (
        portalocker.PublishStatus.PUBLISHED
    )

    target.unlink()
    target.write_bytes(payload)
    review = coordinator.recover()

    assert review.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert review.reason == 'target_file_identity_mismatch'
    assert review.target == target.absolute()
    assert target.read_bytes() == payload


def test_independent_same_content_conflict_keeps_record(
    tmp_path: pathlib.Path,
    publish_counter: list[tuple[pathlib.Path, pathlib.Path]],
) -> None:
    target = tmp_path / 'manifest.json'
    records = tmp_path / 'records'
    payload = b'identical independent content'
    target.write_bytes(payload)
    independent_identity = portalocker.FileIdentity.from_path(target)
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='ours',
        record_directory=records,
    )

    result = coordinator.publish(payload=payload)

    assert result.status is portalocker.PublishStatus.CONFLICT
    assert not result.ok
    assert result.target == target.absolute()
    assert result.credential.target_identity == independent_identity
    assert isinstance(result.error, FileExistsError)
    assert result.error.filename == str(target.absolute())
    assert len(publish_counter) == 0
    with pytest.raises(FileExistsError):
        result.raise_for_status()
    assert target.read_bytes() == payload

    record = json.loads(coordinator.record_path.read_text(encoding='utf-8'))
    assert record['state'] == 'conflict'
    assert record['credential']['target_identity'] == (
        independent_identity.to_dict()
    )
    assert coordinator.recover().status is portalocker.PublishStatus.CONFLICT
    assert len(publish_counter) == 0


def test_conflict_during_write_preserves_staging_credential(
    tmp_path: pathlib.Path,
    publish_counter: list[tuple[pathlib.Path, pathlib.Path]],
) -> None:
    target = tmp_path / 'manifest.json'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='race',
        record_directory=tmp_path / 'records',
    )
    payload = b'our complete staging payload'

    def write_manifest(handle: typing.IO[bytes]) -> None:
        handle.write(payload)
        target.write_bytes(b'concurrent winner')

    result = coordinator.publish(writer=write_manifest)

    assert result.status is portalocker.PublishStatus.CONFLICT
    assert len(publish_counter) == 1
    staging = pathlib.Path(result.credential.staging)  # type: ignore[arg-type]
    assert staging.exists()
    assert staging.read_bytes() == payload
    assert result.credential.staging_identity == (
        portalocker.FileIdentity.from_path(staging)
    )
    assert target.read_bytes() == b'concurrent winner'
    assert result.credential.target_identity == (
        portalocker.FileIdentity.from_path(target)
    )
    assert getattr(result.error, 'payload_path', None) == str(staging)

    record = json.loads(coordinator.record_path.read_text(encoding='utf-8'))
    assert record['credential']['staging'] == str(staging)


def test_reused_staging_name_returns_manual_review(
    tmp_path: pathlib.Path,
    publish_counter: list[tuple[pathlib.Path, pathlib.Path]],
) -> None:
    target = tmp_path / 'manifest.json'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='staging-reuse',
        record_directory=tmp_path / 'records',
    )

    def write_manifest(handle: typing.IO[bytes]) -> None:
        handle.write(b'original staging')
        target.write_bytes(b'winner')

    conflict = coordinator.publish(writer=write_manifest)
    staging = pathlib.Path(
        conflict.credential.staging,  # type: ignore[arg-type]
    )
    original_identity = conflict.credential.staging_identity
    reused_source = tmp_path / 'other-staging'
    reused_source.write_bytes(b'another operation reused the name')
    os.replace(reused_source, staging)

    review = coordinator.recover()
    assert review.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert review.reason == 'staging_filename_identity_reused'
    assert staging.read_bytes() == b'another operation reused the name'
    assert portalocker.FileIdentity.from_path(staging) != original_identity

    retry = coordinator.publish(payload=b'new attempt')
    assert retry.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert retry.reason == 'staging_filename_identity_reused'
    assert len(publish_counter) == 1


def test_parent_mismatch_never_follows_current_location(
    tmp_path: pathlib.Path,
) -> None:
    records = tmp_path / 'records'
    bound_parent = tmp_path / 'bound-parent'
    bound_parent.mkdir()
    bound_target = bound_parent / 'manifest.json'
    bound = portalocker.AtomicPublishCoordinator(
        bound_target,
        operation_id='parent-binding',
        record_directory=records,
    ).publish(payload=b'bound')
    assert bound.status is portalocker.PublishStatus.PUBLISHED

    current_parent = tmp_path / 'current-parent'
    current_parent.mkdir()
    current_target = current_parent / 'manifest.json'
    result = portalocker.AtomicPublishCoordinator(
        current_target,
        operation_id='parent-binding',
        record_directory=records,
    ).publish(payload=b'current')

    assert result.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert result.reason == 'parent_path_mismatch'
    assert result.target == bound_target.absolute()
    assert result.requested_target == current_target.absolute()
    assert not current_target.exists()
    assert bound_target.read_bytes() == b'bound'


def test_replaced_parent_identity_is_manual(tmp_path: pathlib.Path) -> None:
    parent = tmp_path / 'parent'
    parent.mkdir()
    target = parent / 'manifest.json'
    moved_parent = tmp_path / 'parent-moved'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='parent-identity',
        record_directory=tmp_path / 'records',
    )
    assert coordinator.publish(payload=b'parent identity').status is (
        portalocker.PublishStatus.PUBLISHED
    )

    parent.rename(moved_parent)
    parent.mkdir()
    review = coordinator.recover()

    assert review.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert review.reason == 'parent_identity_mismatch'
    assert review.target == target.absolute()
    assert (moved_parent / 'manifest.json').read_bytes() == b'parent identity'
    assert not target.exists()


def test_portable_credential_and_other_operation_identity(
    tmp_path: pathlib.Path,
) -> None:
    target = tmp_path / 'manifest.json'
    first = portalocker.publish_atomic(
        target,
        operation_id='portable',
        record_directory=tmp_path / 'first-records',
        payload=b'portable credential',
    )
    recovered = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='portable',
        record_directory=tmp_path / 'second-records',
        credential=first.credential.to_dict(),
    ).publish(payload=b'content equality is not enough')
    assert recovered.status is portalocker.PublishStatus.RECOVERED
    assert target.read_bytes() == b'portable credential'

    other = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='other-operation',
        record_directory=tmp_path / 'records',
        credential=first.credential,
    ).publish(payload=b'same content')
    assert other.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert other.reason == 'operation_identity_mismatch'
    assert target.read_bytes() == b'portable credential'


def test_unreadable_record_is_manual_review(tmp_path: pathlib.Path) -> None:
    target = tmp_path / 'manifest.json'
    coordinator = portalocker.AtomicPublishCoordinator(
        target,
        operation_id='corrupt',
        record_directory=tmp_path / 'records',
    )
    coordinator.record_path.parent.mkdir(parents=True, exist_ok=True)
    coordinator.record_path.write_text('{broken', encoding='utf-8')

    result = coordinator.publish(payload=b'cannot start')
    assert result.status is portalocker.PublishStatus.MANUAL_REVIEW
    assert result.reason == 'local_record_unreadable'
    assert not target.exists()


def test_cross_process_retry_has_one_publication(
    tmp_path: pathlib.Path,
) -> None:
    target = tmp_path / 'process-target' / 'manifest.json'
    records = tmp_path / 'process-records'
    count_file = tmp_path / 'count.json'
    script = textwrap.dedent(
        '''
        import json, pathlib, sys
        import portalocker
        import portalocker.utils as utils

        count_file = pathlib.Path(sys.argv[1])
        target = pathlib.Path(sys.argv[2])
        records = pathlib.Path(sys.argv[3])
        operation_id = sys.argv[4]
        payload = sys.argv[5].encode()
        calls = []
        real_publish = utils._publish_exclusive

        def counted(source, destination):
            calls.append(str(destination))
            return real_publish(source, destination)

        utils._publish_exclusive = counted
        result = portalocker.AtomicPublishCoordinator(
            target, operation_id=operation_id, record_directory=records,
        ).publish(payload=payload)
        count_file.write_text(json.dumps({
            "calls": len(calls),
            "status": result.status.value,
            "target": str(result.target),
        }), encoding="utf-8")
        ''',
    )
    environment = os.environ.copy()
    environment['PYTHONPATH'] = (
        str(REPO_ROOT) + os.pathsep + environment.get('PYTHONPATH', '')
    )
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    arguments = [
        sys.executable,
        '-c',
        script,
        str(count_file),
        str(target),
        str(records),
        'cross-process',
        'cross-process-manifest',
    ]

    first = subprocess.run(
        arguments,
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert first.returncode == 0, first.stderr
    first_count = json.loads(count_file.read_text(encoding='utf-8'))
    assert first_count['calls'] == 1
    assert first_count['status'] == 'published'
    first_inode = target.stat().st_ino
    assert list(target.parent.iterdir()) == [target]

    second = subprocess.run(
        arguments,
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert second.returncode == 0, second.stderr
    second_count = json.loads(count_file.read_text(encoding='utf-8'))
    assert second_count['calls'] == 0
    assert second_count['status'] == 'recovered'
    assert target.stat().st_ino == first_inode
    assert target.read_bytes() == b'cross-process-manifest'
