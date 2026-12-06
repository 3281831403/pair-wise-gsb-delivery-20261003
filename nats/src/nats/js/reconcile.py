# Copyright 2024 The NATS Authors
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""
Reconciliation for multipart Object Store uploads.

A replacement upload first publishes every data chunk and only then publishes
the metadata message that makes the object visible. When that final metadata
request is accepted by the server but its acknowledgement is lost, the client
cannot tell success from failure. Purging the freshly uploaded chunks on the
assumption that the publish failed would corrupt the object that just became
visible.

This module keeps the new chunks and records a PendingUpload instead, so the
outcome can be reconciled later against the actual chunks and the identity of
the published metadata. Seeing an object under the same name is not enough:
the live metadata's ``nuid`` is compared against the identity of this upload,
because the entry may be the previous object or one published by a concurrent
writer.

The reconciliation logic is backend agnostic through ObjectStoreBackend.
InMemoryJetStream is a local, fully in-process JetStream stand-in used to
drive and verify the behaviour without a running nats-server.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from typing import Callable, Dict, List, Optional, Protocol, runtime_checkable

from nats.js import api
from nats.js.errors import APIError
from nats.js.object_store import (
    OBJ_CHUNKS_PRE_TEMPLATE,
    OBJ_DEFAULT_CHUNK_SIZE,
    OBJ_DIGEST_TEMPLATE,
    OBJ_META_PRE_TEMPLATE,
    OBJ_STREAM_TEMPLATE,
)

__all__ = [
    "InMemoryJetStream",
    "MetaPublishOutcome",
    "ObjectStoreBackend",
    "PendingUpload",
    "PurgeRecord",
    "ReconcileOutcome",
    "ReconcileReport",
    "RejectedPublishError",
    "UncertainPublishError",
    "UploadReconciler",
]


class ReconcileError(Exception):
    """Base class for upload reconciliation errors."""


class UncertainPublishError(ReconcileError):
    """
    Raised when the metadata publish cannot be classified as acknowledged or
    rejected (for example a request timeout, a lost connection or a missing
    response). The message may or may not have been accepted by the server.
    """


class RejectedPublishError(ReconcileError):
    """
    Raised when the metadata publish was explicitly rejected by the server.

    The wrapped error is the definite failure reported by the backend; the
    stored state is unchanged.
    """

    def __init__(self, cause: BaseException) -> None:
        super().__init__(f"metadata publish was rejected: {cause}")
        self.cause = cause


class MetaPublishOutcome(str, Enum):
    """How the stand-in should resolve a metadata publish attempt."""

    ACK = "ack"
    UNCERTAIN = "uncertain"
    REJECTED = "rejected"


class ReconcileOutcome(str, Enum):
    """Terminal resolution decided during reconciliation."""

    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class UploadState(str, Enum):
    """Lifecycle state of a recorded upload."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


@dataclass
class PurgeRecord:
    """A single chunk purge emitted through the backend."""

    stream: str
    subject: str
    reason: str
    upload_id: str


@dataclass
class PendingUpload:
    """
    A replacement upload whose final metadata result is not yet reconciled.

    The new chunks are deliberately retained until reconciliation decides who
    owns them.
    """

    upload_id: str
    bucket: str
    name: str
    nuid: str
    chunk_subject: str
    chunk_count: int
    size: int
    digest: str
    info: api.ObjectInfo
    state: UploadState = UploadState.PENDING
    prior_nuid: Optional[str] = None
    failure: Optional[str] = None

    @property
    def pending(self) -> bool:
        return self.state == UploadState.PENDING


@dataclass
class ReconcileReport:
    """Result of reconciling a single pending upload."""

    upload_id: str
    name: str
    nuid: str
    state: UploadState
    decision: Optional[ReconcileOutcome]
    purges: List[PurgeRecord] = field(default_factory=list)

    @property
    def resolved(self) -> bool:
        return self.state != UploadState.PENDING


@runtime_checkable
class ObjectStoreBackend(Protocol):
    """
    Minimal JetStream surface required to reconcile an Object Store upload.

    Implementations must be identity aware: ``get_last_meta`` returns the live
    metadata for a name (or ``None`` when absent), ``purge_chunks`` removes one
    chunk subject, and every purge is observable so ownership-based cleanup can
    be audited.
    """

    async def publish_chunk(self, stream: str, subject: str, payload: bytes) -> None: ...

    async def publish_meta(
        self,
        stream: str,
        subject: str,
        payload: bytes,
        headers: Optional[Dict[str, str]] = None,
    ) -> None: ...

    async def get_last_meta(self, stream: str, subject: str) -> Optional[bytes]: ...

    async def purge_chunks(self, stream: str, subject: str) -> None: ...


class InMemoryJetStream:
    """
    Local, in-process JetStream stand-in for an Object Store backing stream.

    It stores chunk and metadata messages keyed by subject and tracks every
    purge operation. Metadata publishes can be scripted per attempt to emulate
    an acknowledged write, an explicit rejection, or an uncertain result where
    the message is stored but the client never receives the response.
    """

    def __init__(self) -> None:
        self._messages: Dict[str, List[bytes]] = {}
        self._meta_script: Dict[str, List[MetaPublishOutcome]] = {}
        self._scripted_attempts: Dict[str, int] = {}

    def script_meta_publish(self, meta_subject: str, outcomes: List[MetaPublishOutcome]) -> None:
        """
        Queue the outcomes for successive publish attempts on ``meta_subject``.

        Outcomes are consumed in order; once exhausted, further publishes are
        acknowledged.
        """
        self._meta_script[meta_subject] = list(outcomes)

    def subject_message_count(self, subject: str) -> int:
        return len(self._messages.get(subject, []))

    def has_subject(self, subject: str) -> bool:
        return bool(self._messages.get(subject))

    async def publish_chunk(self, stream: str, subject: str, payload: bytes) -> None:
        self._messages.setdefault(subject, []).append(payload)

    async def publish_meta(
        self,
        stream: str,
        subject: str,
        payload: bytes,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        outcomes = self._meta_script.get(subject)
        outcome = MetaPublishOutcome.ACK
        if outcomes:
            attempt = self._scripted_attempts.get(subject, 0)
            if attempt < len(outcomes):
                outcome = outcomes[attempt]
                self._scripted_attempts[subject] = attempt + 1

        if outcome == MetaPublishOutcome.REJECTED:
            raise APIError(code=400, description="simulated metadata rejection")
        if outcome == MetaPublishOutcome.UNCERTAIN:
            # The write lands on the stream, but the client never learns of it.
            self._messages.setdefault(subject, []).append(payload)
            raise UncertainPublishError("simulated lost acknowledgement")

        self._messages.setdefault(subject, []).append(payload)

    async def get_last_meta(self, stream: str, subject: str) -> Optional[bytes]:
        messages = self._messages.get(subject)
        if not messages:
            return None
        return messages[-1]

    async def purge_chunks(self, stream: str, subject: str) -> None:
        # Removing only the given subject keeps the operation scoped to the
        # chunks of one identity; other writers' subjects are untouched.
        self._messages.pop(subject, None)


class UploadReconciler:
    """
    Drives safe replacement uploads and reconciles their uncertain metadata
    publishes against the actual stored state.
    """

    def __init__(
        self,
        backend: ObjectStoreBackend,
        nuid_provider: Optional[Callable[[], bytes]] = None,
    ) -> None:
        self._backend = backend
        self._pending: Dict[str, PendingUpload] = {}
        self._purges: List[PurgeRecord] = []
        if nuid_provider is None:
            from nats.nuid import NUID

            generator = NUID()

            def nuid_provider() -> bytes:
                return generator.next()

        self._next_nuid = nuid_provider

    def _chunk_subject(self, bucket: str, nuid: str) -> str:
        return OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=bucket, obj=nuid)

    @staticmethod
    def _meta_subject(bucket: str, name: str) -> str:
        encoded = base64.urlsafe_b64encode(name.encode()).decode()
        return OBJ_META_PRE_TEMPLATE.format(bucket=bucket, obj=encoded)

    async def _purge(self, record: PendingUpload, subject: str, reason: str) -> PurgeRecord:
        stream = OBJ_STREAM_TEMPLATE.format(bucket=record.bucket)
        await self._backend.purge_chunks(stream, subject)
        purge = PurgeRecord(stream=stream, subject=subject, reason=reason, upload_id=record.upload_id)
        self._purges.append(purge)
        return purge

    def purge_log(self) -> List[PurgeRecord]:
        """Every chunk cleanup this reconciler has emitted, in order."""
        return list(self._purges)

    async def safe_put(
        self,
        bucket: str,
        name: str,
        chunks: List[bytes],
        max_chunk_size: int = OBJ_DEFAULT_CHUNK_SIZE,
    ) -> PendingUpload:
        """
        Publish all chunks and then the metadata for a replacement upload.

        Chunk failures purge the new chunks and re-raise. A metadata failure
        never purges: an explicit rejection and an uncertain result both leave
        a PendingUpload behind so the new chunks can be reconciled against the
        real stored identity instead of being discarded blindly.
        """
        stream = OBJ_STREAM_TEMPLATE.format(bucket=bucket)
        nuid = self._next_nuid().decode()
        chunk_subject = self._chunk_subject(bucket, nuid)

        prior_nuid: Optional[str] = None
        live = await self._backend.get_last_meta(stream, self._meta_subject(bucket, name))
        if live is not None:
            prior_nuid = api.ObjectInfo.from_response(json.loads(live)).nuid

        hasher = sha256()
        chunk_count = 0
        total = 0
        try:
            for payload in chunks:
                await self._backend.publish_chunk(stream, chunk_subject, payload)
                hasher.update(payload)
                chunk_count += 1
                total += len(payload)
        except Exception:
            await self._backend.purge_chunks(stream, chunk_subject)
            raise

        info = api.ObjectInfo(
            name=name,
            bucket=bucket,
            nuid=nuid,
            size=total,
            chunks=chunk_count,
            digest=OBJ_DIGEST_TEMPLATE.format(digest=base64.urlsafe_b64encode(hasher.digest()).decode()),
            mtime=datetime.now(timezone.utc).isoformat(),
            options=api.ObjectMetaOptions(max_chunk_size=max_chunk_size),
        )

        meta_subject = self._meta_subject(bucket, name)
        record = PendingUpload(
            upload_id=nuid,
            bucket=bucket,
            name=name,
            nuid=nuid,
            chunk_subject=chunk_subject,
            chunk_count=chunk_count,
            size=total,
            digest=info.digest,
            info=info,
            prior_nuid=prior_nuid,
        )
        self._pending[record.upload_id] = record

        try:
            await self._backend.publish_meta(
                stream,
                meta_subject,
                json.dumps(info.as_dict()).encode(),
                headers={api.Header.ROLLUP: "sub"},
            )
        except UncertainPublishError as err:
            record.failure = str(err)
            return record
        except Exception as err:
            record.failure = str(err)
            raise RejectedPublishError(err) from err

        return record

    async def reconcile(self, upload_id: str) -> ReconcileReport:
        """
        Reconcile one recorded upload against the live metadata identity.

        - Live metadata points at this upload: the publish actually succeeded.
          Keep the new chunks and remove the previous object's chunks.
        - Live metadata still points at the previous object: the publish was
          rejected, so this upload's chunks are purged by their own identity.
        - Live metadata points elsewhere: another writer won the name. Do not
          republish metadata and do not touch the winner's chunks; only this
          upload's own, now-unreferenced chunks are purged.
        - No live metadata: the publish did not take effect either; purge this
          upload's chunks and report the rejection.
        """
        record = self._pending[upload_id]
        stream = OBJ_STREAM_TEMPLATE.format(bucket=record.bucket)
        meta_subject = self._meta_subject(record.bucket, record.name)
        report = ReconcileReport(
            upload_id=record.upload_id,
            name=record.name,
            nuid=record.nuid,
            state=record.state,
            decision=None,
        )
        if not record.pending:
            report.decision = ReconcileOutcome(record.state.value)
            return report

        live = await self._backend.get_last_meta(stream, meta_subject)

        if live is None:
            purge = await self._purge(record, record.chunk_subject, "rejected")
            report.purges.append(purge)
            report.decision = ReconcileOutcome.REJECTED
            record.state = UploadState.REJECTED
        else:
            live_info = api.ObjectInfo.from_response(json.loads(live))
            if live_info.nuid == record.nuid:
                report.decision = ReconcileOutcome.CONFIRMED
                record.state = UploadState.CONFIRMED
                if record.prior_nuid and record.prior_nuid != record.nuid:
                    prior_subject = self._chunk_subject(record.bucket, record.prior_nuid)
                    purge = await self._purge(record, prior_subject, "previous-chunks")
                    report.purges.append(purge)
            elif live_info.nuid == record.prior_nuid:
                purge = await self._purge(record, record.chunk_subject, "rejected")
                report.purges.append(purge)
                report.decision = ReconcileOutcome.REJECTED
                record.state = UploadState.REJECTED
            else:
                purge = await self._purge(record, record.chunk_subject, "superseded")
                report.purges.append(purge)
                report.decision = ReconcileOutcome.SUPERSEDED
                record.state = UploadState.SUPERSEDED

        report.state = record.state
        return report

    async def reconcile_all(self) -> List[ReconcileReport]:
        """Reconcile every still-pending upload."""
        reports = []
        for upload_id in [item.upload_id for item in self._pending.values() if item.pending]:
            reports.append(await self.reconcile(upload_id))
        return reports

    def get_pending(self, upload_id: str) -> PendingUpload:
        return self._pending[upload_id]

    def pending_report(self) -> List[PendingUpload]:
        """
        Return every unfinished upload.

        The report preserves the new chunks' identity and location, so an
        operator can resume reconciliation without asking the user to upload
        the data again.
        """
        return [item for item in self._pending.values() if item.pending]
