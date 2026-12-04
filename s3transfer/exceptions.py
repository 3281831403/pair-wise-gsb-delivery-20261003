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
from concurrent.futures import CancelledError


class RetriesExceededError(Exception):
    def __init__(self, last_exception, msg='Max Retries Exceeded'):
        super().__init__(msg)
        self.last_exception = last_exception


class S3UploadFailedError(Exception):
    pass


class S3DownloadFailedError(Exception):
    pass


class S3CopyFailedError(Exception):
    pass


class InvalidSubscriberMethodError(Exception):
    pass


class TransferNotDoneError(Exception):
    pass


class FatalError(CancelledError):
    """A CancelledError raised from an error in the TransferManager"""

    pass


class S3ValidationError(Exception):
    pass


class DeferQueueError(Exception):
    """Raised when incoming data cannot be reconciled with queued data.

    A non-seekable target can only receive each byte exactly once and in
    order, so two overlapping write requests are only valid when they agree
    on every shared byte.  This error is raised when overlapping requests
    carry different data for the same byte range, which can never be safely
    written to a non-seekable stream.
    """

    def __init__(self, offset, data, existing_offset, existing_data):
        self.offset = offset
        self.data = data
        self.existing_offset = existing_offset
        self.existing_data = existing_data
        overlap_start = max(offset, existing_offset)
        overlap_end = min(
            offset + len(data), existing_offset + len(existing_data)
        )
        self.overlap_start = overlap_start
        self.overlap_end = overlap_end
        super().__init__(
            f"Overlapping write requests disagree on bytes "
            f"{overlap_start}-{overlap_end}: data received at offset "
            f"{offset} does not match the data already queued at offset "
            f"{existing_offset}."
        )
