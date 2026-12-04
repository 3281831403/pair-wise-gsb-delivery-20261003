# Copyright 2016 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License"). You
# may not use this file except in compliance with the License. A copy of
# the License is located at
#
# http://aws.amazon.com/apache2.0/
#
# or in the "license" file accompanying this file. This file is
# distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF
# ANY KIND, either express or implied. See the License for the specific
# language governing permissions and limitations under the License.
from io import BytesIO

import botocore.session
from botocore.awsrequest import AWSRequest
from botocore.stub import Stubber

from s3transfer.manager import TransferConfig, TransferManager
from s3transfer.progress import UploadProgressTracker
from tests import RecordingSubscriber, unittest


class TestUploadProgressTracker(unittest.TestCase):
    def setUp(self):
        self.tracker = UploadProgressTracker(total_size=10, chunk_size=5)

    def test_retry_reads_are_counted_per_attempt(self):
        self.tracker.record_read(5, part_number=1)
        self.tracker.record_read(-5, part_number=1)
        self.tracker.record_read(5, part_number=1)

        snapshot = self.tracker.snapshot()
        self.assertEqual(snapshot.bytes_read, 10)
        self.assertEqual(snapshot.bytes_rewound, 5)
        self.assertEqual(snapshot.parts[1].read_count, 2)
        self.assertEqual(snapshot.parts[1].attempts[0].bytes_read, 5)
        self.assertEqual(snapshot.parts[1].attempts[0].bytes_rewound, 5)
        self.assertEqual(snapshot.parts[1].attempts[1].bytes_read, 5)

    def test_out_of_order_confirmation_keeps_watermark(self):
        self.tracker.record_read(5, part_number=1)
        self.tracker.record_read(-5, part_number=1)
        self.tracker.record_read(5, part_number=1)
        self.tracker.record_read(5, part_number=2)

        self.tracker.confirm(part_number=2)
        snapshot = self.tracker.snapshot()
        self.assertEqual(snapshot.bytes_read, 15)
        self.assertEqual(snapshot.bytes_confirmed, 5)
        self.assertEqual(snapshot.confirmed_watermark, 0)
        self.assertEqual(snapshot.confirmed_ranges, [(5, 10)])
        self.assertEqual(snapshot.confirmed_ranges[0].part_number, 2)
        self.assertEqual(snapshot.confirmed_ranges[0].attempt_number, 1)

        self.tracker.confirm(part_number=1)
        snapshot = self.tracker.snapshot()
        self.assertEqual(snapshot.bytes_confirmed, 10)
        self.assertEqual(snapshot.confirmed_watermark, 10)
        self.assertEqual(snapshot.confirmed_ranges, [(0, 5), (5, 10)])

    def test_final_success_covers_all_confirmed_ranges(self):
        self.tracker.record_read(5, part_number=1)
        self.tracker.record_read(5, part_number=2)
        self.tracker.confirm(part_number=2)
        self.tracker.confirm(part_number=1)

        snapshot = self.tracker.finalize_success()
        self.assertTrue(snapshot.finalized)
        self.assertTrue(snapshot.success)
        self.assertEqual(snapshot.confirmed_watermark, 10)

    def test_flush_and_failure_keep_frozen_confirmed_records(self):
        self.tracker.record_read(5, part_number=1)
        self.tracker.confirm(part_number=1)
        before = self.tracker.snapshot()

        self.tracker.flush()
        after_flush = self.tracker.snapshot()
        self.assertEqual(before.confirmed_ranges, after_flush.confirmed_ranges)
        self.assertEqual(
            before.confirmed_watermark, after_flush.confirmed_watermark
        )

        after_failure = self.tracker.fail(exception=RuntimeError('failed'))
        self.assertEqual(
            before.confirmed_ranges, after_failure.confirmed_ranges
        )
        self.assertEqual(
            before.confirmed_watermark, after_failure.confirmed_watermark
        )

        self.tracker.record_read(1, part_number=2)
        self.tracker.confirm(part_number=2)
        self.assertEqual(
            self.tracker.snapshot().confirmed_ranges,
            before.confirmed_ranges,
        )

    def test_single_object_result(self):
        tracker = UploadProgressTracker(total_size=5)
        tracker.record_read(5, part_number=1)
        tracker.confirm(part_number=1)

        snapshot = tracker.snapshot()
        self.assertEqual(snapshot.bytes_read, 5)
        self.assertEqual(snapshot.bytes_confirmed, 5)
        self.assertEqual(snapshot.confirmed_watermark, 5)
        self.assertEqual(snapshot.confirmed_ranges, [(0, 5)])
        self.assertEqual(snapshot.read_counts, {1: 1})


class TestUploadProgressIntegration(unittest.TestCase):
    def setUp(self):
        self.session = botocore.session.get_session()
        self.client = self.session.create_client(
            's3',
            region_name='us-west-2',
            aws_access_key_id='foo',
            aws_secret_access_key='bar',
        )
        self.stubber = Stubber(self.client)
        self.stubber.activate()
        self.manager = TransferManager(
            self.client, TransferConfig(multipart_threshold=100)
        )

    def tearDown(self):
        self.manager.shutdown()
        self.stubber.deactivate()

    def _consume_body(self, params, model, **kwargs):
        body = params.get('Body')
        if body is None or not hasattr(body, 'read'):
            return
        request = AWSRequest(
            method='PUT', url='https://s3.amazonaws.com', data=body
        )
        self.client.meta.events.emit(
            f'request-created.s3.{model.name}',
            request=request,
            operation_name=model.name,
        )
        while body.read(64):
            pass

    def test_small_object_upload_has_progress_result(self):
        self.client.meta.events.register(
            'before-parameter-build.s3.*', self._consume_body
        )
        self.stubber.add_response('put_object', {})

        subscriber = RecordingSubscriber()
        future = self.manager.upload(
            BytesIO(b'abcde'),
            'bucket',
            'key',
            subscribers=[subscriber],
        )
        future.result()

        snapshot = future.meta.upload_progress.snapshot()
        self.assertEqual(
            subscriber.on_progress_calls,
            [{'future': future, 'bytes_transferred': 5}],
        )
        self.assertEqual(snapshot.bytes_read, 5)
        self.assertEqual(snapshot.bytes_confirmed, 5)
        self.assertEqual(snapshot.confirmed_watermark, 5)
        self.assertEqual(snapshot.confirmed_ranges, [(0, 5)])


if __name__ == '__main__':
    unittest.main()
