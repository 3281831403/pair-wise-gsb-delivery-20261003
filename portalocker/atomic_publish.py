"""Identity-bound collaborative publication built on `open_atomic`.

`open_atomic` guarantees that a destination is never replaced and keeps a
complete staging file when publication fails. It cannot, by itself, tell a
retry of one logical operation from a different publisher that wrote the
same bytes. This module adds that explicit collaboration layer.

The caller supplies a stable ``operation_id`` for one logical publication.
A generated identity is returned when the caller leaves it out, so a later
attempt can reuse it explicitly. Local JSON records bind that identity to
the absolute target and parent paths and to the operating-system identities
of the published and preserved staging files. Recovery compares those
identities with the files currently at the bound paths. Payload bytes are
never used to infer success, and a moved or replaced parent is never
followed into a new destination.

The credential object itself is portable. When a later process has the
credential but not the local record directory, it can pass the credential
back and still receive the previous conclusion, provided the pre-bound
target and the observed file identities still agree.
"""

from __future__ import annotations

import contextlib
import dataclasses
import enum
import errno
import hashlib
import json
import os
import pathlib
import tempfile
import time
import typing
from collections.abc import Callable, Mapping

from . import utils
from .types import Filename

__all__ = [
    'AtomicPublishCoordinator',
    'AtomicPublishError',
    'FileIdentity',
    'PublishConflictError',
    'PublishCredential',
    'PublishManualReviewError',
    'PublishResult',
    'PublishStatus',
    'publish_atomic',
    'recover_publish',
]

SCHEMA_VERSION: int = 1


class PublishStatus(str, enum.Enum):
    """The conclusion produced by one collaborative publish attempt."""

    PUBLISHED = 'published'
    RECOVERED = 'recovered'
    CONFLICT = 'conflict'
    MANUAL_REVIEW = 'manual_review'
    FAILED = 'failed'


@dataclasses.dataclass(frozen=True, slots=True)
class FileIdentity:
    """Stable operating-system identity of a file or directory.

    The device and inode pair identifies the directory entry itself, without
    reading or hashing its content. `lstat` is used deliberately: a symlink
    or other replacement at the bound name must not be mistaken for the file
    that was originally observed.
    """

    device: int
    inode: int

    @classmethod
    def from_stat(cls, stat_result: os.stat_result) -> FileIdentity:
        """Build an identity from a ``stat`` result."""
        return cls(stat_result.st_dev, stat_result.st_ino)

    @classmethod
    def from_path(cls, path: Filename) -> FileIdentity | None:
        """Return the identity at ``path`` or `None` when it is absent."""
        try:
            return cls.from_stat(os.lstat(os.fspath(path)))
        except FileNotFoundError:
            return None

    def to_dict(self) -> dict[str, int]:
        """Serialize the identity as JSON-safe data."""
        return {'device': self.device, 'inode': self.inode}

    @classmethod
    def from_dict(cls, data: Mapping[str, typing.Any]) -> FileIdentity:
        """Deserialize an identity written by `to_dict`."""
        return cls(
            device=int(data['device']),
            inode=int(data['inode']),
        )


@dataclasses.dataclass(frozen=True, slots=True)
class PublishCredential:
    """A verifiable binding between one operation and its files.

    The credential explains only the pre-bound target and the file
    identities observed for that operation. It is not a content hash and
    must not be used to redirect publication after the bound parent or
    target identity no longer matches.
    """

    operation_id: str
    target: str
    parent: str
    status: str
    parent_identity: FileIdentity | None = None
    target_identity: FileIdentity | None = None
    staging: str | None = None
    staging_identity: FileIdentity | None = None
    record_path: str | None = None
    created_at: float = dataclasses.field(default_factory=time.time)
    schema_version: int = SCHEMA_VERSION
    reason: str | None = None

    def to_dict(self) -> dict[str, typing.Any]:
        """Serialize the credential as JSON-safe data."""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, typing.Any]) -> PublishCredential:
        """Deserialize and minimally validate a persisted credential."""
        if int(data.get('schema_version', SCHEMA_VERSION)) != SCHEMA_VERSION:
            raise ValueError('unsupported publish credential schema')

        def identity(
            value: Mapping[str, typing.Any] | None,
        ) -> FileIdentity | None:
            return FileIdentity.from_dict(value) if value is not None else None

        operation_id = str(data['operation_id'])
        target = str(data['target'])
        parent = str(data['parent'])
        status = str(data['status'])
        if not operation_id:
            raise ValueError('publish credential has an empty operation_id')
        if not pathlib.Path(target).is_absolute():
            raise ValueError('publish credential target is not absolute')
        if not pathlib.Path(parent).is_absolute():
            raise ValueError('publish credential parent is not absolute')

        return cls(
            operation_id=operation_id,
            target=target,
            parent=parent,
            status=status,
            parent_identity=identity(data.get('parent_identity')),
            target_identity=identity(data.get('target_identity')),
            staging=(
                str(data['staging'])
                if data.get('staging') is not None
                else None
            ),
            staging_identity=identity(data.get('staging_identity')),
            record_path=(
                str(data['record_path'])
                if data.get('record_path') is not None
                else None
            ),
            created_at=float(data.get('created_at', time.time())),
            schema_version=SCHEMA_VERSION,
            reason=(
                str(data['reason']) if data.get('reason') is not None else None
            ),
        )


@dataclasses.dataclass(frozen=True, slots=True)
class PublishResult:
    """The return value used to decide whether an operation may proceed."""

    status: PublishStatus
    operation_id: str
    target: pathlib.Path
    credential: PublishCredential
    requested_target: pathlib.Path | None = None
    previous_credential: PublishCredential | None = None
    publication_performed: bool = False
    reason: str | None = None
    error: BaseException | None = dataclasses.field(
        default=None,
        compare=False,
        repr=False,
    )

    @property
    def ok(self) -> bool:
        """Whether this call published or recovered the prior conclusion."""
        return self.status in {
            PublishStatus.PUBLISHED,
            PublishStatus.RECOVERED,
        }

    @property
    def needs_manual_review(self) -> bool:
        """Return whether identity evidence needs manual inspection."""
        return self.status is PublishStatus.MANUAL_REVIEW

    def raise_for_status(self) -> PublishResult:
        """Raise the stored error for a non-success result."""
        if self.ok:
            return self
        if isinstance(self.error, BaseException):
            raise self.error
        if self.status is PublishStatus.CONFLICT:
            raise PublishConflictError(
                self.reason or 'destination conflict',
                self,
            )
        if self.status is PublishStatus.MANUAL_REVIEW:
            raise PublishManualReviewError(
                self.reason or 'manual review required',
                self,
            )
        raise AtomicPublishError(
            self.reason or f'publication result is {self.status.value}',
            self,
        )


class AtomicPublishError(Exception):
    """Base class for explicit collaborative publication failures."""

    result: PublishResult | None

    def __init__(
        self,
        message: str,
        result: PublishResult | None = None,
    ) -> None:
        """Initialize the failure with optional publish result context."""
        super().__init__(message)
        self.result = result


class PublishConflictError(AtomicPublishError):
    """The bound destination is owned by a different publication identity."""


class PublishManualReviewError(AtomicPublishError):
    """The recorded identity or binding cannot be reconciled safely."""


def _normalized_path(path: Filename | pathlib.Path) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(path)))


def _atomic_json_write(
    path: pathlib.Path,
    payload: Mapping[str, typing.Any],
) -> None:
    """Write a JSON record atomically with a temporary file and replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix='.portalocker-record-',
        suffix='.tmp',
        dir=path.parent,
    )
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            json.dump(
                dict(payload),
                handle,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary_name)
        raise


def _coerce_credential(value: typing.Any) -> PublishCredential | None:
    """Accept a credential object, mapping, JSON string, or credential file."""
    if value is None:
        return None
    if isinstance(value, PublishCredential):
        return value
    if isinstance(value, PublishResult):
        return value.credential
    if isinstance(value, Mapping):
        return PublishCredential.from_dict(value)
    if isinstance(value, (str, pathlib.Path)):
        text = os.fspath(value)
        if text.lstrip().startswith('{'):
            return PublishCredential.from_dict(json.loads(text))
        path = pathlib.Path(text)
        if path.is_file():
            return PublishCredential.from_dict(
                json.loads(path.read_text(encoding='utf-8')),
            )
        raise FileNotFoundError(
            errno.ENOENT,
            os.strerror(errno.ENOENT),
            text,
        )
    raise TypeError(f'unsupported publish credential: {type(value)!r}')


class AtomicPublishCoordinator:
    """Coordinate repeated publication of one explicitly identified operation.

    Args:
        target: The destination name pre-bound to this operation. A relative
            path is anchored when the coordinator is constructed, before any
            caller body or working-directory change.
        operation_id: Stable identity shared by all retries of this logical
            publication. A random identity is generated when omitted and is
            available on the first `PublishResult`.
        record_directory: Directory for the local JSON record and
            per-operation lock. Defaults to
            ``<target-parent>/.portalocker-atomic-publish``.
        binary: Whether `open_atomic` opens the staging file in binary mode.
        lock_timeout: Maximum time to wait for the per-operation record lock.
        credential: An optional previously returned credential, mapping, or
            credential file used when no local record is available.
    """

    def __init__(
        self,
        target: Filename,
        *,
        operation_id: str | None = None,
        record_directory: Filename | None = None,
        binary: bool = True,
        lock_timeout: float = 5.0,
        credential: typing.Any = None,
    ) -> None:
        """Bind the operation identity to the anchored target and records."""
        supplied_credential = _coerce_credential(credential)
        if operation_id is None and supplied_credential is not None:
            operation_id = supplied_credential.operation_id

        self.target: pathlib.Path = pathlib.Path(target).absolute()
        self.parent: pathlib.Path = self.target.parent
        self.binary = binary
        self.lock_timeout = lock_timeout
        self.operation_id = (
            operation_id or f'portalocker-op-{os.urandom(12).hex()}'
        )
        if not self.operation_id:
            raise ValueError('operation_id must not be empty')
        self.record_directory: pathlib.Path = pathlib.Path(
            record_directory
            if record_directory is not None
            else self.parent / '.portalocker-atomic-publish'
        ).absolute()
        self.operation_key: str = hashlib.sha256(
            self.operation_id.encode('utf-8'),
        ).hexdigest()[:32]
        self.record_path: pathlib.Path = (
            self.record_directory / f'{self.operation_key}.json'
        )
        self.lock_path: pathlib.Path = (
            self.record_directory / f'{self.operation_key}.lock'
        )
        self._initial_credential = supplied_credential

    @contextlib.contextmanager
    def _operation_lock(self) -> typing.Iterator[None]:
        self.record_directory.mkdir(parents=True, exist_ok=True)
        lock = utils.Lock(
            self.lock_path,
            mode='a',
            timeout=self.lock_timeout,
            check_interval=0.02,
        )
        with lock:
            yield

    def _make_credential(
        self,
        status: PublishStatus,
        *,
        reason: str | None = None,
        parent_identity: FileIdentity | None = None,
        target_identity: FileIdentity | None = None,
        staging: str | None = None,
        staging_identity: FileIdentity | None = None,
    ) -> PublishCredential:
        return PublishCredential(
            operation_id=self.operation_id,
            target=str(self.target),
            parent=str(self.parent),
            status=status.value,
            parent_identity=(
                parent_identity
                if parent_identity is not None
                else FileIdentity.from_path(self.parent)
            ),
            target_identity=target_identity,
            staging=staging,
            staging_identity=staging_identity,
            record_path=str(self.record_path),
            reason=reason,
        )

    def _record_credential(
        self,
        record: Mapping[str, typing.Any],
    ) -> PublishCredential | None:
        value = record.get('credential')
        if not isinstance(value, Mapping):
            return None
        return PublishCredential.from_dict(value)

    def _result(
        self,
        status: PublishStatus,
        credential: PublishCredential,
        *,
        reason: str | None = None,
        previous_credential: PublishCredential | None = None,
        publication_performed: bool = False,
        error: BaseException | None = None,
    ) -> PublishResult:
        return PublishResult(
            status=status,
            operation_id=self.operation_id,
            target=pathlib.Path(credential.target),
            credential=credential,
            requested_target=self.target,
            previous_credential=previous_credential or credential,
            publication_performed=publication_performed,
            reason=reason or credential.reason,
            error=error,
        )

    def _manual(
        self,
        reason: str,
        credential: PublishCredential,
    ) -> PublishResult:
        return self._result(
            PublishStatus.MANUAL_REVIEW,
            credential,
            reason=reason,
        )

    def _binding_reason(self, credential: PublishCredential) -> str | None:
        if _normalized_path(self.parent) != _normalized_path(
            credential.parent,
        ):
            return 'parent_path_mismatch'
        if _normalized_path(self.target) != _normalized_path(
            credential.target,
        ):
            return 'target_path_mismatch'
        if credential.parent_identity is not None:
            current_identity = FileIdentity.from_path(self.parent)
            if current_identity != credential.parent_identity:
                return 'parent_identity_mismatch'
        return None

    def _evaluate_credential(
        self,
        credential: PublishCredential,
    ) -> PublishResult:
        if credential.operation_id != self.operation_id:
            return self._manual('operation_identity_mismatch', credential)

        binding_reason = self._binding_reason(credential)
        if binding_reason is not None:
            return self._manual(binding_reason, credential)

        if credential.status == PublishStatus.PUBLISHED.value:
            if credential.target_identity is None:
                return self._manual(
                    'missing_target_file_identity',
                    credential,
                )
            current_identity = FileIdentity.from_path(credential.target)
            if current_identity is None:
                return self._manual('bound_target_missing', credential)
            if current_identity != credential.target_identity:
                return self._manual(
                    'target_file_identity_mismatch',
                    credential,
                )
            return self._result(
                PublishStatus.RECOVERED,
                credential,
                reason='previous_published_identity_verified',
            )

        if credential.status == PublishStatus.CONFLICT.value:
            if credential.staging is not None:
                if _normalized_path(
                    pathlib.Path(credential.staging).parent,
                ) != _normalized_path(credential.parent):
                    return self._manual(
                        'staging_parent_mismatch',
                        credential,
                    )
                staging_identity = FileIdentity.from_path(credential.staging)
                if staging_identity is None:
                    return self._manual(
                        'preserved_staging_missing',
                        credential,
                    )
                if (
                    credential.staging_identity is None
                    or staging_identity != credential.staging_identity
                ):
                    return self._manual(
                        'staging_filename_identity_reused',
                        credential,
                    )

            current_target_identity = FileIdentity.from_path(credential.target)
            if credential.target_identity is None:
                return self._manual(
                    'missing_conflict_target_identity',
                    credential,
                )
            if current_target_identity != credential.target_identity:
                return self._manual(
                    'conflict_target_identity_mismatch',
                    credential,
                )

            conflict_error = FileExistsError(
                errno.EEXIST,
                os.strerror(errno.EEXIST),
                credential.target,
            )
            return self._result(
                PublishStatus.CONFLICT,
                credential,
                reason='previous_conflict_identity_verified',
                error=conflict_error,
            )

        if credential.status == PublishStatus.FAILED.value:
            if credential.staging is not None:
                if _normalized_path(
                    pathlib.Path(credential.staging).parent,
                ) != _normalized_path(credential.parent):
                    return self._manual(
                        'staging_parent_mismatch',
                        credential,
                    )
                staging_identity = FileIdentity.from_path(credential.staging)
                if staging_identity is None:
                    return self._manual(
                        'preserved_staging_missing',
                        credential,
                    )
                if (
                    credential.staging_identity is None
                    or staging_identity != credential.staging_identity
                ):
                    return self._manual(
                        'staging_filename_identity_reused',
                        credential,
                    )
            return self._manual(
                credential.reason or 'previous_publication_failed',
                credential,
            )

        if credential.status == PublishStatus.MANUAL_REVIEW.value:
            return self._manual(
                credential.reason or 'previous_manual_review',
                credential,
            )

        return self._manual(
            f'unrecognized_credential_status:{credential.status}',
            credential,
        )

    def _read_record(self) -> dict[str, typing.Any]:
        with self.record_path.open('r', encoding='utf-8') as handle:
            record = json.load(handle)
        if not isinstance(record, dict):
            raise ValueError('publish record is not a JSON object')
        return record

    def _save_record(self, record: Mapping[str, typing.Any]) -> None:
        updated = dict(record)
        updated['schema_version'] = SCHEMA_VERSION
        updated['updated_at'] = time.time()
        _atomic_json_write(self.record_path, updated)

    def _record_binding_credential(
        self,
        record: Mapping[str, typing.Any],
        status: PublishStatus,
        *,
        reason: str | None = None,
    ) -> PublishCredential:
        parent_identity: FileIdentity | None = None
        raw_parent_identity = record.get('parent_identity')
        if isinstance(raw_parent_identity, Mapping):
            parent_identity = FileIdentity.from_dict(raw_parent_identity)
        staging = record.get('staging')
        staging_identity: FileIdentity | None = None
        raw_staging_identity = record.get('staging_identity')
        if isinstance(raw_staging_identity, Mapping):
            staging_identity = FileIdentity.from_dict(raw_staging_identity)
        target = record.get('target')
        parent = record.get('parent')
        return PublishCredential(
            operation_id=self.operation_id,
            target=str(target) if target is not None else str(self.target),
            parent=str(parent) if parent is not None else str(self.parent),
            status=status.value,
            parent_identity=parent_identity,
            staging=str(staging) if staging is not None else None,
            staging_identity=staging_identity,
            record_path=str(self.record_path),
            reason=reason,
        )

    def _complete_interrupted_publication(
        self,
        record: dict[str, typing.Any],
        target_identity: FileIdentity,
    ) -> PublishResult:
        credential = self._make_credential(
            PublishStatus.PUBLISHED,
            reason='previous_published_identity_verified',
            target_identity=target_identity,
        )
        record['state'] = PublishStatus.PUBLISHED.value
        record['credential'] = credential.to_dict()
        record['publication_count'] = int(
            record.get('publication_count', 0),
        ) + 1
        record.setdefault('events', []).append({
            'type': 'recovered_without_completion_credential',
            'at': time.time(),
            'target_identity': target_identity.to_dict(),
        })
        self._save_record(record)
        return self._result(
            PublishStatus.RECOVERED,
            credential,
            reason='previous_published_identity_verified',
        )

    def _evaluate_staged_record(
        self,
        record: dict[str, typing.Any],
    ) -> PublishResult | None:
        staging_value = record.get('staging')
        staging = str(staging_value) if staging_value is not None else None
        staging_identity: FileIdentity | None = None
        raw_staging_identity = record.get('staging_identity')
        if isinstance(raw_staging_identity, Mapping):
            staging_identity = FileIdentity.from_dict(raw_staging_identity)

        credential = self._record_binding_credential(
            record,
            PublishStatus.MANUAL_REVIEW,
            reason='interrupted_before_completion_credential',
        )
        binding_reason = self._binding_reason(credential)
        if binding_reason is not None:
            return self._manual(binding_reason, credential)

        if staging is None or staging_identity is None:
            return self._manual(
                'missing_staging_identity',
                credential,
            )
        if _normalized_path(pathlib.Path(staging).parent) != (
            _normalized_path(credential.parent)
        ):
            return self._manual('staging_parent_mismatch', credential)

        current_staging_identity = FileIdentity.from_path(staging)
        if current_staging_identity is not None:
            if current_staging_identity != staging_identity:
                return self._manual(
                    'staging_filename_identity_reused',
                    credential,
                )

        target_identity = FileIdentity.from_path(self.target)
        if target_identity is None:
            if current_staging_identity is None:
                return self._manual(
                    'preserved_staging_missing',
                    credential,
                )
            return None

        if target_identity == staging_identity:
            return self._complete_interrupted_publication(
                record,
                target_identity,
            )

        conflict_credential = self._make_credential(
            PublishStatus.CONFLICT,
            reason='destination_already_exists',
            target_identity=target_identity,
            staging=staging,
            staging_identity=staging_identity,
        )
        record['state'] = PublishStatus.CONFLICT.value
        record['credential'] = conflict_credential.to_dict()
        record.setdefault('events', []).append({
            'type': 'publication_refused',
            'at': time.time(),
            'target_identity': target_identity.to_dict(),
            'staging': staging,
        })
        self._save_record(record)
        conflict_error = FileExistsError(
            errno.EEXIST,
            os.strerror(errno.EEXIST),
            str(self.target),
        )
        with contextlib.suppress(Exception):
            setattr(conflict_error, 'payload_path', staging)
        return self._result(
            PublishStatus.CONFLICT,
            conflict_credential,
            reason='destination_already_exists',
            error=conflict_error,
        )

    def _evaluate_record(
        self,
        record: dict[str, typing.Any],
    ) -> PublishResult | None:
        credential = self._record_credential(record)
        if credential is not None:
            return self._evaluate_credential(credential)

        state = record.get('state')
        if state == 'staged':
            return self._evaluate_staged_record(record)

        if state == 'interrupted':
            interrupted_credential = self._record_binding_credential(
                record,
                PublishStatus.MANUAL_REVIEW,
                reason='interrupted_before_completion_credential',
            )
            return self._manual(
                'interrupted_before_completion_credential',
                interrupted_credential,
            )

        interrupted_states = {
            'starting',
            'body_failed',
            'failed',
            'published',
            'conflict',
        }
        if state in interrupted_states:
            if FileIdentity.from_path(self.target) is not None:
                interrupted_credential = self._record_binding_credential(
                    record,
                    PublishStatus.MANUAL_REVIEW,
                    reason='interrupted_before_completion_credential',
                )
                return self._manual(
                    'interrupted_before_completion_credential',
                    interrupted_credential,
                )
            if state in {'starting', 'body_failed'}:
                return None

        if state is None:
            broken_credential = self._make_credential(
                PublishStatus.MANUAL_REVIEW,
                reason='local_record_unreadable',
            )
            return self._manual('local_record_unreadable', broken_credential)

        unknown_credential = self._record_binding_credential(
            record,
            PublishStatus.MANUAL_REVIEW,
            reason=f'unrecognized_record_state:{state}',
        )
        return self._manual(
            f'unrecognized_record_state:{state}',
            unknown_credential,
        )

    def _recover_locked(
        self,
        credential: typing.Any = None,
    ) -> tuple[PublishResult | None, dict[str, typing.Any] | None]:
        try:
            record = self._read_record()
        except FileNotFoundError:
            record = None
        except (OSError, ValueError, json.JSONDecodeError) as error:
            broken_credential = self._make_credential(
                PublishStatus.MANUAL_REVIEW,
                reason='local_record_unreadable',
            )
            return self._result(
                PublishStatus.MANUAL_REVIEW,
                broken_credential,
                reason='local_record_unreadable',
                error=error,
            ), None

        record_credential: PublishCredential | None = None
        if record is not None:
            try:
                record_credential = self._record_credential(record)
            except (KeyError, TypeError, ValueError) as error:
                broken_credential = self._make_credential(
                    PublishStatus.MANUAL_REVIEW,
                    reason='record_credential_invalid',
                )
                return self._result(
                    PublishStatus.MANUAL_REVIEW,
                    broken_credential,
                    reason='record_credential_invalid',
                    error=error,
                ), None

        if record_credential is not None:
            return self._evaluate_credential(record_credential), None

        supplied = _coerce_credential(credential) or self._initial_credential
        if supplied is not None:
            result = self._evaluate_credential(supplied)
            if result.status in {
                PublishStatus.RECOVERED,
                PublishStatus.CONFLICT,
            }:
                self._persist_credential_record(result, record)
            return result, None

        if record is None:
            return None, None

        result = self._evaluate_record(record)
        if result is None:
            if record.get('state') == 'staged':
                return None, record
            return None, None
        return result, None

    def _persist_credential_record(
        self,
        result: PublishResult,
        record: dict[str, typing.Any] | None,
    ) -> None:
        persisted = dict(record or {})
        persisted.update({
            'operation_id': self.operation_id,
            'target': str(self.target),
            'parent': str(self.parent),
            'state': result.credential.status,
            'publication_count': (
                int(persisted.get('publication_count', 0))
                if result.status is PublishStatus.CONFLICT
                else max(int(persisted.get('publication_count', 0)), 1)
            ),
            'credential': result.credential.to_dict(),
        })
        persisted.setdefault('events', []).append({
            'type': result.credential.status,
            'at': time.time(),
            'credential_recovered': True,
        })
        self._save_record(persisted)

    def recover(
        self,
        credential: typing.Any = None,
    ) -> PublishResult:
        """Check recorded state or a credential without publishing."""
        with self._operation_lock():
            result, resumable = self._recover_locked(credential)
        if result is not None:
            return result
        if resumable is not None:
            interrupted_credential = self._record_binding_credential(
                resumable,
                PublishStatus.MANUAL_REVIEW,
                reason='interrupted_before_publication',
            )
            return self._manual(
                'interrupted_before_publication',
                interrupted_credential,
            )
        credential_object = self._make_credential(
            PublishStatus.MANUAL_REVIEW,
            reason='no_previous_operation_identity',
        )
        return self._manual(
            'no_previous_operation_identity',
            credential_object,
        )

    @staticmethod
    def _sync_handle(handle: typing.IO[typing.Any]) -> None:
        if handle.closed:
            sync_fd = os.open(os.fspath(handle.name), os.O_RDWR)
            try:
                os.fsync(sync_fd)
            finally:
                os.close(sync_fd)
            return
        handle.flush()
        os.fsync(handle.fileno())

    @staticmethod
    def _write_payload(
        handle: typing.IO[typing.Any],
        writer: Callable[[typing.IO[typing.Any]], None] | None,
        payload: bytes | str | bytearray | memoryview | None,
        binary: bool,
    ) -> None:
        if writer is not None:
            writer(handle)
            return
        if payload is None:
            return
        if isinstance(payload, (bytes, bytearray, memoryview)):
            data = bytes(payload)
            if binary:
                handle.write(data)
            else:
                handle.write(data.decode('utf-8'))
            return
        if isinstance(payload, str):
            if binary:
                handle.write(payload.encode('utf-8'))
            else:
                handle.write(payload)
            return
        raise TypeError(f'unsupported payload type: {type(payload)!r}')

    def _confirm_published(
        self,
        record: dict[str, typing.Any],
    ) -> PublishResult:
        target_identity = FileIdentity.from_path(self.target)
        if target_identity is None:
            credential = self._make_credential(
                PublishStatus.MANUAL_REVIEW,
                reason='published_target_identity_unavailable',
            )
            record['state'] = 'manual_review'
            record['credential'] = credential.to_dict()
            self._save_record(record)
            return self._result(
                PublishStatus.MANUAL_REVIEW,
                credential,
                reason='published_target_identity_unavailable',
                publication_performed=True,
            )

        credential = self._make_credential(
            PublishStatus.PUBLISHED,
            reason='operation_published',
            target_identity=target_identity,
        )
        record['state'] = PublishStatus.PUBLISHED.value
        record['credential'] = credential.to_dict()
        record['publication_count'] = int(
            record.get('publication_count', 0),
        ) + 1
        record.setdefault('events', []).append({
            'type': PublishStatus.PUBLISHED.value,
            'at': time.time(),
            'target_identity': target_identity.to_dict(),
        })
        self._save_record(record)
        return PublishResult(
            status=PublishStatus.PUBLISHED,
            operation_id=self.operation_id,
            target=self.target,
            credential=credential,
            requested_target=self.target,
            previous_credential=credential,
            publication_performed=True,
            reason='operation_published',
        )

    def _conflict_result(
        self,
        record: dict[str, typing.Any],
        error: BaseException,
    ) -> PublishResult:
        staging_value = record.get('staging')
        staging = str(staging_value) if staging_value is not None else None
        staged_identity: FileIdentity | None = None
        raw_staging_identity = record.get('staging_identity')
        if isinstance(raw_staging_identity, Mapping):
            staged_identity = FileIdentity.from_dict(raw_staging_identity)
        if staged_identity is None and staging is not None:
            staged_identity = FileIdentity.from_path(staging)

        target_identity = FileIdentity.from_path(self.target)
        credential = self._make_credential(
            PublishStatus.CONFLICT,
            reason='destination_already_exists',
            target_identity=target_identity,
            staging=staging,
            staging_identity=staged_identity,
        )
        record['state'] = PublishStatus.CONFLICT.value
        record['credential'] = credential.to_dict()
        record.setdefault('events', []).append({
            'type': 'publication_refused',
            'at': time.time(),
            'target_identity': (
                target_identity.to_dict()
                if target_identity is not None
                else None
            ),
            'staging': staging,
        })
        self._save_record(record)
        result = self._result(
            PublishStatus.CONFLICT,
            credential,
            reason='destination_already_exists',
            error=error,
        )
        with contextlib.suppress(Exception):
            setattr(error, 'publish_result', result)
        return result

    def _failed_result(
        self,
        record: dict[str, typing.Any],
        error: Exception,
        staging: str,
    ) -> PublishResult:
        staging_identity = FileIdentity.from_path(staging)
        credential = self._make_credential(
            PublishStatus.FAILED,
            reason=f'publication_failed:{type(error).__name__}',
            staging=staging,
            staging_identity=staging_identity,
        )
        record['state'] = PublishStatus.FAILED.value
        record['credential'] = credential.to_dict()
        self._save_record(record)
        result = self._result(
            PublishStatus.FAILED,
            credential,
            reason=credential.reason,
            error=error,
        )
        with contextlib.suppress(Exception):
            setattr(error, 'publish_result', result)
        return result

    def _handle_publish_error(
        self,
        error: Exception,
        record: dict[str, typing.Any],
    ) -> PublishResult:
        preserved_value = getattr(error, 'payload_path', None)
        preserved_path = (
            str(preserved_value)
            if isinstance(preserved_value, (str, os.PathLike))
            else None
        )
        if preserved_path is None and record.get('state') == 'staged':
            staging_value = record.get('staging')
            preserved_path = (
                str(staging_value) if staging_value is not None else None
            )

        staging_identity: FileIdentity | None = None
        raw_staging_identity = record.get('staging_identity')
        if isinstance(raw_staging_identity, Mapping):
            staging_identity = FileIdentity.from_dict(raw_staging_identity)
        target_identity = FileIdentity.from_path(self.target)

        if (
            target_identity is not None
            and staging_identity is not None
            and target_identity == staging_identity
        ):
            return self._confirm_published(record)

        if isinstance(error, FileExistsError):
            return self._conflict_result(record, error)

        if preserved_path is not None and target_identity is not None:
            if staging_identity is None:
                staging_identity = FileIdentity.from_path(preserved_path)
            if staging_identity != target_identity:
                return self._conflict_result(record, error)

        if preserved_path is not None:
            self._failed_result(record, error, preserved_path)
            raise

        record['state'] = 'body_failed'
        self._save_record(record)
        raise error

    def _resume_staged(
        self,
        record: dict[str, typing.Any],
    ) -> PublishResult:
        staging_value = record.get('staging')
        staging = str(staging_value) if staging_value is not None else None
        if staging is None:
            credential = self._record_binding_credential(
                record,
                PublishStatus.MANUAL_REVIEW,
                reason='missing_staging_path',
            )
            return self._manual('missing_staging_path', credential)
        if _normalized_path(pathlib.Path(staging).parent) != (
            _normalized_path(self.parent)
        ):
            credential = self._record_binding_credential(
                record,
                PublishStatus.MANUAL_REVIEW,
                reason='staging_parent_mismatch',
            )
            return self._manual('staging_parent_mismatch', credential)

        try:
            utils._publish_exclusive(staging, self.target)
        except FileExistsError as error:
            return self._conflict_result(record, error)
        except Exception as error:
            target_identity = FileIdentity.from_path(self.target)
            raw_staging_identity = record.get('staging_identity')
            if (
                target_identity is not None
                and isinstance(raw_staging_identity, Mapping)
                and target_identity
                == FileIdentity.from_dict(raw_staging_identity)
            ):
                return self._confirm_published(record)
            utils._annotate_preserved_payload(error, staging)
            self._failed_result(record, error, staging)
            raise

        target_identity = FileIdentity.from_path(self.target)
        if target_identity is None:
            credential = self._record_binding_credential(
                record,
                PublishStatus.MANUAL_REVIEW,
                reason='published_target_identity_unavailable',
            )
            return self._manual(
                'published_target_identity_unavailable',
                credential,
            )

        with contextlib.suppress(OSError):
            os.remove(staging)
        return self._confirm_published(record)

    def _start_record(self) -> dict[str, typing.Any]:
        previous: dict[str, typing.Any] = {}
        with contextlib.suppress(
            OSError,
            ValueError,
            json.JSONDecodeError,
        ):
            previous = self._read_record()
        record: dict[str, typing.Any] = {
            'operation_id': self.operation_id,
            'target': str(self.target),
            'parent': str(self.parent),
            'state': 'starting',
            'publication_count': int(
                previous.get('publication_count', 0),
            ),
            'events': list(previous.get('events', [])),
        }
        parent_identity = FileIdentity.from_path(self.parent)
        if parent_identity is not None:
            record['parent_identity'] = parent_identity.to_dict()
        record['events'].append({
            'type': 'started',
            'at': time.time(),
        })
        self._save_record(record)
        return record

    def _write_staged(
        self,
        record: dict[str, typing.Any],
        writer: Callable[[typing.IO[typing.Any]], None] | None,
        payload: bytes | str | bytearray | memoryview | None,
    ) -> None:
        with utils.open_atomic(self.target, binary=self.binary) as handle:
            self._write_payload(handle, writer, payload, self.binary)
            self._sync_handle(handle)
            staging = pathlib.Path(os.fspath(handle.name))
            staging_identity = FileIdentity.from_path(staging)
            if staging_identity is None:
                raise OSError(f'staging file vanished: {staging}')
            record.update({
                'state': 'staged',
                'staging': str(staging),
                'staging_identity': staging_identity.to_dict(),
            })
            parent_identity = FileIdentity.from_path(self.parent)
            if parent_identity is not None:
                record['parent_identity'] = parent_identity.to_dict()
            record.setdefault('events', []).append({
                'type': 'staged',
                'at': time.time(),
                'staging': str(staging),
                'staging_identity': staging_identity.to_dict(),
            })
            self._save_record(record)

    def publish(
        self,
        writer: Callable[[typing.IO[typing.Any]], None] | None = None,
        payload: bytes | str | bytearray | memoryview | None = None,
        *,
        credential: typing.Any = None,
    ) -> PublishResult:
        """Write and publish one operation, or recover its prior conclusion.

        The ``writer`` callback receives the same binary or text file handle
        `open_atomic` provides. ``payload`` is a convenience for callers that
        already have the complete manifest bytes. A previously verified
        result for this operation identity returns before a new staging file
        or publication primitive is used.
        """
        with self._operation_lock():
            recovery, resumable = self._recover_locked(credential)
            if recovery is not None:
                return recovery
            if resumable is not None:
                return self._resume_staged(resumable)

            record = self._start_record()
            try:
                self._write_staged(record, writer, payload)
            except Exception as error:
                return self._handle_publish_error(error, record)
            return self._confirm_published(record)


def publish_atomic(
    filename: Filename,
    *,
    operation_id: str | None = None,
    record_directory: Filename | None = None,
    binary: bool = True,
    lock_timeout: float = 5.0,
    writer: Callable[[typing.IO[typing.Any]], None] | None = None,
    payload: bytes | str | bytearray | memoryview | None = None,
    credential: typing.Any = None,
) -> PublishResult:
    """Convenience wrapper around `AtomicPublishCoordinator.publish`."""
    coordinator = AtomicPublishCoordinator(
        filename,
        operation_id=operation_id,
        record_directory=record_directory,
        binary=binary,
        lock_timeout=lock_timeout,
        credential=credential,
    )
    return coordinator.publish(writer=writer, payload=payload)


def recover_publish(
    filename: Filename,
    *,
    operation_id: str,
    record_directory: Filename | None = None,
    binary: bool = True,
    credential: typing.Any = None,
) -> PublishResult:
    """Recover the recorded conclusion for one operation identity."""
    coordinator = AtomicPublishCoordinator(
        filename,
        operation_id=operation_id,
        record_directory=record_directory,
        binary=binary,
        credential=credential,
    )
    return coordinator.recover(credential)
