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

import asyncio
import base64
import hashlib
import json
import unittest

from nats.js import api
from nats.js.object_store import OBJ_CHUNKS_PRE_TEMPLATE, OBJ_META_PRE_TEMPLATE, OBJ_STREAM_TEMPLATE
from nats.js.reconcile import (
    InMemoryJetStream,
    MetaPublishOutcome,
    ReconcileOutcome,
    RejectedPublishError,
    UncertainPublishError,
    UploadReconciler,
    UploadState,
)

BUCKET = "BUCKET"
NAME = "docs/report.txt"


def chunk_subject(nuid):
    return OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=BUCKET, obj=nuid)


def meta_subject(name=NAME):
    encoded = base64.urlsafe_b64encode(name.encode()).decode()
    return OBJ_META_PRE_TEMPLATE.format(bucket=BUCKET, obj=encoded)


def seed_object(backend, name, nuid, chunks, prior_nuid=None):
    """Publish a fully visible object directly through the stand-in."""
    stream = OBJ_STREAM_TEMPLATE.format(bucket=BUCKET)
    subject = chunk_subject(nuid)

    async def run():
        for payload in chunks:
            await backend.publish_chunk(stream, subject, payload)
        info = api.ObjectInfo(
            name=name,
            bucket=BUCKET,
            nuid=nuid,
            size=sum(len(payload) for payload in chunks),
            chunks=len(chunks),
            digest="SHA-256=seed",
            options=api.ObjectMetaOptions(),
        )
        await backend.publish_meta(stream, meta_subject(name), json.dumps(info.as_dict()).encode())

    asyncio.run(run())


class ReconcileTestCase(unittest.TestCase):
    def setUp(self):
        self.backend = InMemoryJetStream()
        self.nuids = iter(["nuid-new-1", "nuid-new-2", "nuid-writer-3"])
        self.reconciler = UploadReconciler(self.backend, nuid_provider=lambda: next(self.nuids).encode())

    def run_async(self, coro):
        return asyncio.run(coro)

    def live_info(self):
        raw = self.run_async(self.backend.get_last_meta(OBJ_STREAM_TEMPLATE.format(bucket=BUCKET), meta_subject()))
        self.assertIsNotNone(raw)
        return api.ObjectInfo.from_response(json.loads(raw))

    def test_uncertain_ack_reconciles_as_confirmed_and_keeps_new_chunks(self):
        # A previous object exists under the same name.
        seed_object(self.backend, NAME, "nuid-old", [b"old-data"])
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.UNCERTAIN])

        # The metadata write landed, but the client never got the response.
        record = self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"hello", b"world"]))
        self.assertEqual(record.state, UploadState.PENDING)
        self.assertEqual(record.prior_nuid, "nuid-old")
        self.assertEqual(record.chunk_count, 2)

        # Nothing was purged on the uncertain failure, and the new chunks stay.
        self.assertEqual(self.reconciler.purge_log(), [])
        self.assertEqual(self.backend.subject_message_count(record.chunk_subject), 2)

        # An operator can see the unfinished upload without a re-upload.
        pending = self.reconciler.pending_report()
        self.assertEqual([item.upload_id for item in pending], [record.upload_id])
        self.assertEqual(pending[0].chunk_subject, chunk_subject("nuid-new-1"))

        report = self.run_async(self.reconciler.reconcile(record.upload_id))
        self.assertEqual(report.decision, ReconcileOutcome.CONFIRMED)
        self.assertEqual(report.state, UploadState.CONFIRMED)

        # The live object really is this upload, identified by nuid.
        self.assertEqual(self.live_info().nuid, "nuid-new-1")
        self.assertTrue(self.backend.has_subject(chunk_subject("nuid-new-1")))

        # Only the previous object's chunks are cleaned, by the old identity.
        self.assertFalse(self.backend.has_subject(chunk_subject("nuid-old")))
        reasons = [(entry.subject, entry.reason) for entry in self.reconciler.purge_log()]
        self.assertEqual(reasons, [(chunk_subject("nuid-old"), "previous-chunks")])
        self.assertEqual(self.reconciler.pending_report(), [])

    def test_uncertain_failure_does_not_corrupt_visible_object(self):
        seed_object(self.backend, NAME, "nuid-old", [b"old-data"])
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.UNCERTAIN])

        record = self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"fresh"]))

        # Even before reconciliation, the just-visible object and its chunks
        # remain intact because the error path never purged them.
        self.assertEqual(self.live_info().nuid, record.nuid)
        self.assertTrue(self.backend.has_subject(record.chunk_subject))
        self.assertEqual(self.reconciler.purge_log(), [])

    def test_explicit_rejection_keeps_old_object_and_cleans_new_chunks(self):
        seed_object(self.backend, NAME, "nuid-old", [b"old-data"])
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.REJECTED])

        with self.assertRaises(RejectedPublishError):
            self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"blocked"]))

        # It stays pending (chunks retained) until reconciliation decides.
        record = self.reconciler.pending_report()[0]
        self.assertEqual(record.state, UploadState.PENDING)
        # The new chunks survive the failed request pending reconciliation.
        self.assertTrue(self.backend.has_subject(record.chunk_subject))
        # The visible object is still the previous one, same identity.
        self.assertEqual(self.live_info().nuid, "nuid-old")
        self.assertTrue(self.backend.has_subject(chunk_subject("nuid-old")))

        report = self.run_async(self.reconciler.reconcile(record.upload_id))
        self.assertEqual(report.decision, ReconcileOutcome.REJECTED)
        self.assertEqual(report.state, UploadState.REJECTED)

        # Reconciliation cleans only this upload's chunks by its identity.
        self.assertFalse(self.backend.has_subject(chunk_subject("nuid-new-1")))
        self.assertTrue(self.backend.has_subject(chunk_subject("nuid-old")))
        reasons = [(entry.subject, entry.reason) for entry in self.reconciler.purge_log()]
        self.assertEqual(reasons, [(chunk_subject("nuid-new-1"), "rejected")])
        self.assertEqual(self.reconciler.pending_report(), [])

    def test_same_name_but_another_writer_is_not_claimed_or_cleared(self):
        seed_object(self.backend, NAME, "nuid-old", [b"old-data"])
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.UNCERTAIN])

        record = self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"ours"]))
        meta_publishes_before = self.backend.subject_message_count(meta_subject())

        # Another writer completes an update under the same name before we
        # reconcile, replacing the metadata with its own identity.
        seed_object(self.backend, NAME, "nuid-writer-3", [b"theirs"])

        report = self.run_async(self.reconciler.reconcile(record.upload_id))
        self.assertEqual(report.decision, ReconcileOutcome.SUPERSEDED)
        self.assertEqual(report.state, UploadState.SUPERSEDED)

        # No metadata is republished for our stale upload.
        self.assertEqual(self.backend.subject_message_count(meta_subject()), meta_publishes_before + 1)
        self.assertEqual(self.live_info().nuid, "nuid-writer-3")

        # The winner's chunks are untouched; only our orphan chunks are purged.
        self.assertTrue(self.backend.has_subject(chunk_subject("nuid-writer-3")))
        self.assertTrue(self.backend.has_subject(chunk_subject("nuid-old")))
        self.assertFalse(self.backend.has_subject(chunk_subject("nuid-new-1")))
        reasons = [(entry.subject, entry.reason) for entry in self.reconciler.purge_log()]
        self.assertEqual(reasons, [(chunk_subject("nuid-new-1"), "superseded")])

    def test_reconcile_is_idempotent_and_does_not_repurge(self):
        seed_object(self.backend, NAME, "nuid-old", [b"old-data"])
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.UNCERTAIN])
        record = self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"once"]))

        first = self.run_async(self.reconciler.reconcile(record.upload_id))
        second = self.run_async(self.reconciler.reconcile(record.upload_id))

        self.assertEqual(first.decision, ReconcileOutcome.CONFIRMED)
        self.assertTrue(second.resolved)
        self.assertEqual(second.decision, ReconcileOutcome.CONFIRMED)
        self.assertEqual(second.purges, [])
        self.assertEqual(len(self.reconciler.purge_log()), 1)

    def test_reconcile_all_and_chunk_failure_cleanup(self):
        seed_object(self.backend, NAME, "nuid-old", [b"old-data"])
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.UNCERTAIN])
        uncertain = self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"a"]))

        self.backend.script_meta_publish(meta_subject("other.txt"), [MetaPublishOutcome.REJECTED])
        with self.assertRaises(RejectedPublishError):
            self.run_async(self.reconciler.safe_put(BUCKET, "other.txt", [b"b"]))
        rejected = self.reconciler.get_pending("nuid-new-2")

        reports = self.run_async(self.reconciler.reconcile_all())
        decisions = {report.upload_id: report.decision for report in reports}
        self.assertEqual(decisions[uncertain.upload_id], ReconcileOutcome.CONFIRMED)
        self.assertEqual(decisions[rejected.upload_id], ReconcileOutcome.REJECTED)
        self.assertEqual(self.reconciler.pending_report(), [])

    def test_chunk_failure_purges_new_chunks_and_records_nothing(self):
        class FailingBackend(InMemoryJetStream):
            async def publish_chunk(self, stream, subject, payload):
                raise UncertainPublishError("chunk transport broken")

        backend = FailingBackend()
        reconciler = UploadReconciler(backend, nuid_provider=lambda: b"nuid-fail")
        with self.assertRaises(UncertainPublishError):
            self.run_async(reconciler.safe_put(BUCKET, NAME, [b"x"]))
        self.assertEqual(reconciler.pending_report(), [])
        # The partial chunk subject was purged during the chunk failure.
        self.assertFalse(backend.has_subject(chunk_subject("nuid-fail")))

    def test_rejected_first_upload_with_no_prior_object(self):
        # No object exists yet and the metadata publish is explicitly refused.
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.REJECTED])
        with self.assertRaises(RejectedPublishError):
            self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"brand", b"new"]))

        record = self.reconciler.pending_report()[0]
        self.assertIsNone(record.prior_nuid)
        report = self.run_async(self.reconciler.reconcile(record.upload_id))
        self.assertEqual(report.decision, ReconcileOutcome.REJECTED)
        self.assertFalse(self.backend.has_subject(record.chunk_subject))
        self.assertEqual(
            [(entry.subject, entry.reason) for entry in self.reconciler.purge_log()],
            [(chunk_subject("nuid-new-1"), "rejected")],
        )

    def test_pending_report_tracks_identity_without_reupload(self):
        self.backend.script_meta_publish(meta_subject(), [MetaPublishOutcome.UNCERTAIN])
        record = self.run_async(self.reconciler.safe_put(BUCKET, NAME, [b"abc"]))

        report_entry = self.reconciler.get_pending(record.upload_id)
        self.assertEqual(report_entry.nuid, record.nuid)
        self.assertEqual(report_entry.chunk_count, 1)
        self.assertEqual(report_entry.size, 3)
        self.assertEqual(report_entry.chunk_subject, record.chunk_subject)
        self.assertTrue(report_entry.pending)
        # The recorded info carries the digest over the actual uploaded chunks.
        expected = "SHA-256=" + base64.urlsafe_b64encode(hashlib.sha256(b"abc").digest()).decode()
        self.assertEqual(report_entry.digest, expected)
        self.assertEqual(report_entry.info.digest, expected)

