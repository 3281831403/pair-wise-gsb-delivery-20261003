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
import threading
from dataclasses import dataclass


class _MappingRecord:
    """Small helper for exposing immutable records as mappings too."""

    _fields = ()

    def __getitem__(self, key):
        if key in self._fields:
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self):
        return self._fields

    def values(self):
        return tuple(self[field] for field in self._fields)

    def items(self):
        return tuple((field, self[field]) for field in self._fields)


@dataclass(frozen=True)
class ConfirmedRange(_MappingRecord):
    """An acknowledged range of an uploaded object.

    ``start_byte`` is inclusive, while ``end_byte`` is exclusive.
    """

    part_number: int
    attempt_number: int | None
    start_byte: int
    end_byte: int

    _fields = (
        'part_number',
        'attempt_number',
        'start_byte',
        'end_byte',
    )

    @property
    def start(self):
        return self.start_byte

    @property
    def end(self):
        return self.end_byte

    @property
    def length(self):
        return self.end_byte - self.start_byte

    @property
    def size(self):
        return self.length

    @property
    def bytes(self):
        return self.length

    @property
    def segment_number(self):
        return self.part_number

    @property
    def attempt_id(self):
        return self.attempt_number

    @property
    def identity(self):
        return (self.part_number, self.attempt_number)

    @property
    def segment_id(self):
        return self.part_number

    @property
    def part(self):
        return self.part_number

    @property
    def segment(self):
        return self.part_number

    @property
    def attempt(self):
        return self.attempt_number

    @property
    def offset(self):
        return self.start_byte

    def __iter__(self):
        return iter((self.start_byte, self.end_byte))

    def __len__(self):
        return 2

    def __getitem__(self, index):
        if isinstance(index, str):
            return super().__getitem__(index)
        return (self.start_byte, self.end_byte)[index]

    def __eq__(self, other):
        if isinstance(other, ConfirmedRange):
            return (
                self.part_number,
                self.attempt_number,
                self.start_byte,
                self.end_byte,
            ) == (
                other.part_number,
                other.attempt_number,
                other.start_byte,
                other.end_byte,
            )
        if isinstance(other, tuple):
            return (self.start_byte, self.end_byte) == other
        return NotImplemented

    def __hash__(self):
        return hash(
            (
                self.part_number,
                self.attempt_number,
                self.start_byte,
                self.end_byte,
            )
        )

    def __repr__(self):
        return (
            f'{self.__class__.__name__}('
            f'part_number={self.part_number!r}, '
            f'attempt_number={self.attempt_number!r}, '
            f'start_byte={self.start_byte!r}, '
            f'end_byte={self.end_byte!r})'
        )

    def to_dict(self):
        return {
            'part_number': self.part_number,
            'attempt_number': self.attempt_number,
            'start_byte': self.start_byte,
            'end_byte': self.end_byte,
        }


@dataclass(frozen=True)
class ReadAttempt(_MappingRecord):
    """The reads made for one attempt at one part."""

    part_number: int
    attempt_number: int
    bytes_read: int
    bytes_rewound: int
    start_byte: int | None = None
    end_byte: int | None = None

    _fields = (
        'part_number',
        'attempt_number',
        'bytes_read',
        'bytes_rewound',
        'start_byte',
        'end_byte',
    )

    @property
    def net_bytes(self):
        return self.bytes_read - self.bytes_rewound

    @property
    def attempt_id(self):
        return self.attempt_number

    @property
    def segment_number(self):
        return self.part_number

    @property
    def part(self):
        return self.part_number

    @property
    def attempt(self):
        return self.attempt_number

    @property
    def identity(self):
        return (self.part_number, self.attempt_number)

    def to_dict(self):
        return {
            'part_number': self.part_number,
            'attempt_number': self.attempt_number,
            'bytes_read': self.bytes_read,
            'bytes_rewound': self.bytes_rewound,
            'start_byte': self.start_byte,
            'end_byte': self.end_byte,
        }


@dataclass(frozen=True)
class PartProgress(_MappingRecord):
    """The observed progress for one part or segment."""

    part_number: int
    start_byte: int | None
    end_byte: int | None
    size: int | None
    read_count: int
    bytes_read: int
    bytes_rewound: int
    attempts: tuple[ReadAttempt, ...]
    confirmed: bool
    confirmed_range: ConfirmedRange | None
    failed: bool = False

    _fields = (
        'part_number',
        'start_byte',
        'end_byte',
        'size',
        'read_count',
        'bytes_read',
        'bytes_rewound',
        'attempts',
        'confirmed',
        'confirmed_range',
        'failed',
    )

    @property
    def segment_number(self):
        return self.part_number

    @property
    def segment_id(self):
        return self.part_number

    @property
    def part(self):
        return self.part_number

    @property
    def segment(self):
        return self.part_number

    @property
    def attempt_count(self):
        return self.read_count

    @property
    def times_read(self):
        return self.read_count

    @property
    def length(self):
        if self.start_byte is None or self.end_byte is None:
            return self.size
        return self.end_byte - self.start_byte

    @property
    def acknowledged(self):
        return self.confirmed

    @property
    def acknowledged_range(self):
        return self.confirmed_range

    def to_dict(self):
        return {
            'part_number': self.part_number,
            'start_byte': self.start_byte,
            'end_byte': self.end_byte,
            'size': self.size,
            'read_count': self.read_count,
            'bytes_read': self.bytes_read,
            'bytes_rewound': self.bytes_rewound,
            'attempts': self.attempts,
            'confirmed': self.confirmed,
            'confirmed_range': self.confirmed_range,
            'failed': self.failed,
        }


class ProgressSnapshot(dict):
    """A frozen view of upload progress.

    The snapshot is a dictionary so it can be consumed by callers that
    want to render progress, but its values are also available as
    attributes for convenience.
    """

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as e:
            raise AttributeError(name) from e


class ProgressRanges(tuple):
    """A range collection that compares like a tuple or a list."""

    def __eq__(self, other):
        if isinstance(other, (list, tuple)):
            return tuple(self) == tuple(other)
        return NotImplemented

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    __hash__ = tuple.__hash__


class _AttemptState:
    def __init__(self, part_number, attempt_number, start_byte):
        self.part_number = part_number
        self.attempt_number = attempt_number
        self.start_byte = start_byte
        self.bytes_read = 0
        self.bytes_rewound = 0
        self.max_net_bytes = 0

    def to_record(self):
        end_byte = None
        if self.start_byte is not None:
            end_byte = self.start_byte + max(self.max_net_bytes, 0)
        return ReadAttempt(
            part_number=self.part_number,
            attempt_number=self.attempt_number,
            bytes_read=self.bytes_read,
            bytes_rewound=self.bytes_rewound,
            start_byte=self.start_byte,
            end_byte=end_byte,
        )


class _PartState:
    def __init__(self, part_number, start_byte=None, size=None):
        self.part_number = part_number
        self.start_byte = start_byte
        self.size = size
        self.attempts = []
        self.current_attempt = None
        self.fresh_attempt = True
        self.confirmed_range = None
        self.failed = False

    @property
    def end_byte(self):
        if self.start_byte is None:
            return None
        if self.size is not None:
            return self.start_byte + self.size
        latest = self.current_attempt or (
            self.attempts[-1] if self.attempts else None
        )
        if latest is not None:
            return self.start_byte + max(latest.max_net_bytes, 0)
        return self.start_byte

    def to_record(self):
        return PartProgress(
            part_number=self.part_number,
            start_byte=self.start_byte,
            end_byte=self.end_byte,
            size=self.size,
            read_count=len(self.attempts),
            bytes_read=sum(a.bytes_read for a in self.attempts),
            bytes_rewound=sum(a.bytes_rewound for a in self.attempts),
            attempts=tuple(a.to_record() for a in self.attempts),
            confirmed=self.confirmed_range is not None,
            confirmed_range=self.confirmed_range,
            failed=self.failed,
        )


class UploadProgressTracker:
    """Tracks raw upload reads separately from server acknowledgements.

    The tracker deliberately does not replace the existing
    ``on_progress`` callback. Positive and negative byte deltas continue
    to be reported exactly as they were before. This object only adds
    the information needed to distinguish attempted reads from ranges
    that the service has acknowledged.

    Reads are associated with a part and an attempt. A negative delta
    records a retry rewind and causes the next positive read to start a
    new attempt. A successful part is acknowledged as an independent
    byte range. The contiguous acknowledgement watermark only advances
    while ranges are adjacent from byte zero.
    """

    def __init__(
        self,
        total_size=None,
        chunk_size=None,
        transfer_future=None,
        **kwargs,
    ):
        if total_size is None:
            total_size = kwargs.pop('size', kwargs.pop('total_bytes', None))
        if chunk_size is None:
            chunk_size = kwargs.pop(
                'chunksize', kwargs.pop('part_size', None)
            )
        self._lock = threading.RLock()
        self._total_size = total_size
        self._chunk_size = chunk_size
        self._parts = {}
        self._bytes_read = 0
        self._bytes_rewound = 0
        self._failure = None
        self._frozen = False
        self._finalized = False
        self._success = None
        self._frozen_snapshot = None
        if transfer_future is not None:
            self.attach(transfer_future)

    def attach(self, transfer_future):
        """Attach this tracker to a transfer future's metadata."""
        meta = transfer_future.meta
        if hasattr(meta, 'set_progress_tracker'):
            meta.set_progress_tracker(self)
        user_context = getattr(meta, 'user_context', None)
        if user_context is not None:
            user_context['progress_tracker'] = self
            user_context['upload_progress'] = self
            user_context['progress'] = self
        return self

    @property
    def total_size(self):
        return self._value('total_size')

    @property
    def chunk_size(self):
        return self._chunk_size

    @property
    def bytes_read(self):
        return self._value('bytes_read')

    @property
    def bytes_attempted(self):
        return self.bytes_read

    @property
    def total_bytes_read(self):
        return self.bytes_read

    @property
    def read_bytes(self):
        return self.bytes_read

    @property
    def bytes_rewound(self):
        return self._value('bytes_rewound')

    @property
    def bytes_confirmed(self):
        return self._value('bytes_confirmed')

    @property
    def confirmed_bytes(self):
        return self.bytes_confirmed

    @property
    def acknowledged_bytes(self):
        return self.bytes_confirmed

    @property
    def total_bytes_confirmed(self):
        return self.bytes_confirmed

    @property
    def confirmed_total(self):
        return self.bytes_confirmed

    @property
    def confirmed_watermark(self):
        return self._value('confirmed_watermark')

    @property
    def acknowledged_watermark(self):
        return self.confirmed_watermark

    @property
    def contiguous_confirmed(self):
        return self.confirmed_watermark

    @property
    def contiguous_bytes_confirmed(self):
        return self.confirmed_watermark

    @property
    def confirmed_ranges(self):
        return self._value('confirmed_ranges')

    @property
    def acknowledged_ranges(self):
        return self.confirmed_ranges

    @property
    def ranges(self):
        return self.confirmed_ranges

    @property
    def parts(self):
        return self._value('parts')

    @property
    def segments(self):
        return self.parts

    @property
    def read_counts(self):
        return self._value('read_counts')

    @property
    def failed(self):
        return self._value('failed')

    @property
    def finalized(self):
        return self._value('finalized')

    @property
    def success(self):
        return self._value('success')

    def configure(self, total_size=None, chunk_size=None, **kwargs):
        """Configure known object and chunk sizes."""
        if total_size is None:
            total_size = kwargs.get('size')
        if chunk_size is None:
            chunk_size = kwargs.get('chunksize', kwargs.get('part_size'))
        with self._lock:
            if self._frozen:
                return self._frozen_snapshot
            if total_size is not None:
                self._total_size = total_size
            if chunk_size is not None:
                self._chunk_size = chunk_size
            if self._total_size is not None and self._chunk_size:
                total_size = self._total_size
                chunk_size = self._chunk_size
                part_number = 1
                start_byte = 0
                while start_byte < total_size:
                    size = min(chunk_size, total_size - start_byte)
                    self._ensure_part(
                        part_number,
                        start_byte=start_byte,
                        size=size,
                    )
                    start_byte += size
                    part_number += 1
        return self.snapshot()

    def register_part(
        self,
        part_number=1,
        start_byte=None,
        size=None,
        end_byte=None,
        **kwargs,
    ):
        """Register the byte range occupied by a part."""
        if 'segment_number' in kwargs:
            part_number = kwargs['segment_number']
        if 'segment_id' in kwargs:
            part_number = kwargs['segment_id']
        if 'bytes' in kwargs:
            size = kwargs['bytes']
        with self._lock:
            if self._frozen:
                return self._frozen_snapshot
            part = self._ensure_part(part_number)
            if start_byte is not None:
                part.start_byte = start_byte
            if end_byte is not None:
                if part.start_byte is None:
                    part.start_byte = 0
                size = max(end_byte - part.start_byte, 0)
            if size is not None:
                part.size = size
        return part.to_record()

    def record_read(
        self,
        bytes_transferred=None,
        part_number=None,
        attempt_number=None,
        **kwargs,
    ):
        """Record one raw read delta for a part.

        ``bytes_transferred`` uses the same sign convention as the
        existing progress callback: positive for a read and negative for
        a rewind.
        """
        if bytes_transferred is None:
            for key in ('amount', 'bytes', 'size', 'delta'):
                if key in kwargs:
                    bytes_transferred = kwargs[key]
                    break
        if bytes_transferred is None:
            return self
        if part_number is None:
            for key in ('part', 'segment', 'segment_number', 'segment_id'):
                if key in kwargs:
                    part_number = kwargs[key]
                    break
        if part_number is None:
            part_number = 1
        if attempt_number is None:
            attempt_number = kwargs.get(
                'attempt', kwargs.get('attempt_id')
            )

        bytes_transferred = int(bytes_transferred)
        with self._lock:
            if self._frozen:
                return self
            part = self._ensure_part(part_number)
            if bytes_transferred < 0:
                self._record_rewind_locked(
                    part, -bytes_transferred, attempt_number
                )
            elif bytes_transferred > 0:
                self._record_positive_locked(
                    part, bytes_transferred, attempt_number
                )
        return self

    record_bytes = record_read

    def record_rewind(
        self, bytes_rewound, part_number=None, attempt_number=None, **kwargs
    ):
        """Record bytes rolled back for the part's current attempt."""
        return self.record_read(
            -abs(bytes_rewound),
            part_number=part_number,
            attempt_number=attempt_number,
            **kwargs,
        )

    record_rollback = record_rewind

    def record_acknowledgement(
        self,
        part_number=None,
        attempt_number=None,
        start_byte=None,
        end_byte=None,
        size=None,
        **kwargs,
    ):
        """Record a part that the service acknowledged successfully."""
        if part_number is None:
            for key in ('part', 'segment', 'segment_number', 'segment_id'):
                if key in kwargs:
                    part_number = kwargs[key]
                    break
        if part_number is None:
            part_number = 1
        if attempt_number is None:
            attempt_number = kwargs.get(
                'attempt', kwargs.get('attempt_id')
            )
        if start_byte is None:
            start_byte = kwargs.get('start')
        if end_byte is None:
            end_byte = kwargs.get('end')
        if size is None:
            for key in ('bytes', 'length', 'byte_count', 'amount'):
                if key in kwargs:
                    size = kwargs[key]
                    break

        with self._lock:
            if self._frozen:
                return self._frozen_snapshot
            part = self._ensure_part(part_number)
            if part.failed and self._failure is None:
                return self.snapshot()
            if start_byte is not None:
                part.start_byte = start_byte
            if end_byte is not None:
                if part.start_byte is None:
                    part.start_byte = 0
                size = max(end_byte - part.start_byte, 0)
            if size is None:
                size = part.size
            if size is None:
                latest = part.current_attempt or (
                    part.attempts[-1] if part.attempts else None
                )
                if latest is not None:
                    size = latest.max_net_bytes
            if part.start_byte is None:
                part.start_byte = self._infer_start_locked(part)
            if size is None:
                size = 0
            part.size = size
            if attempt_number is None:
                if part.current_attempt is not None:
                    attempt_number = part.current_attempt.attempt_number
                elif part.attempts:
                    attempt_number = part.attempts[-1].attempt_number
                else:
                    attempt_number = 1
            part.confirmed_range = ConfirmedRange(
                part_number=part.part_number,
                attempt_number=attempt_number,
                start_byte=part.start_byte,
                end_byte=part.start_byte + size,
            )
        return self.snapshot()

    record_ack = record_acknowledgement
    record_confirmed = record_acknowledgement
    record_confirmed_read = record_acknowledgement
    record_acknowledged_read = record_acknowledgement
    acknowledge = record_acknowledgement
    confirm = record_acknowledgement

    def fail(
        self, part_number=None, exception=None, **kwargs
    ):
        """Freeze progress after a failure, preserving confirmed ranges."""
        if part_number is None:
            part_number = kwargs.get(
                'part', kwargs.get('segment', kwargs.get('segment_id'))
            )
        with self._lock:
            if self._frozen:
                return self._frozen_snapshot
            if part_number is not None:
                self._ensure_part(part_number).failed = True
            self._failure = exception
            self._success = False
            self._finalize_locked(success=False)
            return self._frozen_snapshot

    mark_failed = fail

    def freeze(self, success=None, exception=None):
        """Freeze the tracker and return an immutable snapshot."""
        with self._lock:
            if self._frozen:
                return self._frozen_snapshot
            if exception is not None:
                self._failure = exception
            if success is not None:
                self._success = success
            self._finalize_locked(success=success)
            return self._frozen_snapshot

    def finalize_success(self):
        return self.freeze(success=True)

    def finalize_failure(self, exception=None):
        return self.freeze(success=False, exception=exception)

    def finalize(self, success=True, exception=None):
        return self.freeze(success=success, exception=exception)

    def flush(self):
        """Return a snapshot without changing acknowledged records."""
        return self.snapshot()

    def snapshot(self):
        with self._lock:
            if self._frozen:
                return self._frozen_snapshot
            return self._build_snapshot_locked()

    def _finalize_locked(self, success):
        self._finalized = True
        self._success = success
        self._frozen = True
        self._frozen_snapshot = self._build_snapshot_locked()

    def _value(self, name):
        snapshot = self.snapshot()
        return snapshot[name]

    def _ensure_part(self, part_number, start_byte=None, size=None):
        part_number = int(part_number)
        part = self._parts.get(part_number)
        if part is None:
            part = _PartState(
                part_number,
                start_byte=(
                    start_byte
                    if start_byte is not None
                    else self._infer_start_locked(part_number)
                ),
                size=size,
            )
            self._parts[part_number] = part
        else:
            if start_byte is not None:
                part.start_byte = start_byte
            if size is not None:
                part.size = size
        return part

    def _infer_start_locked(self, part):
        if isinstance(part, _PartState):
            part_number = part.part_number
        else:
            part_number = int(part)
        known_part = self._parts.get(part_number)
        if known_part is not None and known_part.start_byte is not None:
            return known_part.start_byte
        previous_ends = [
            p.end_byte
            for p in self._parts.values()
            if p.part_number < part_number and p.end_byte is not None
        ]
        if previous_ends:
            return max(previous_ends)
        if self._chunk_size is not None:
            return (part_number - 1) * self._chunk_size
        return 0

    def _record_positive_locked(
        self, part, bytes_read, attempt_number
    ):
        if part.fresh_attempt or part.current_attempt is None:
            if attempt_number is None:
                attempt_number = (
                    part.attempts[-1].attempt_number + 1
                    if part.attempts
                    else 1
                )
            attempt = _AttemptState(
                part.part_number,
                int(attempt_number),
                part.start_byte,
            )
            part.attempts.append(attempt)
            part.current_attempt = attempt
            part.fresh_attempt = False
        elif attempt_number is not None:
            attempt_number = int(attempt_number)
            attempt = part.current_attempt
            if attempt.attempt_number != attempt_number:
                attempt = next(
                    (
                        a
                        for a in part.attempts
                        if a.attempt_number == attempt_number
                    ),
                    None,
                )
                if attempt is None:
                    attempt = _AttemptState(
                        part.part_number,
                        attempt_number,
                        part.start_byte,
                    )
                    part.attempts.append(attempt)
                part.current_attempt = attempt

        part.current_attempt.bytes_read += bytes_read
        part.current_attempt.max_net_bytes = max(
            part.current_attempt.max_net_bytes,
            part.current_attempt.bytes_read
            - part.current_attempt.bytes_rewound,
        )
        self._bytes_read += bytes_read

    def _record_rewind_locked(
        self, part, bytes_rewound, attempt_number
    ):
        if part.current_attempt is None:
            if attempt_number is None:
                attempt_number = (
                    part.attempts[-1].attempt_number
                    if part.attempts
                    else 1
                )
            part.current_attempt = _AttemptState(
                part.part_number,
                int(attempt_number),
                part.start_byte,
            )
            part.attempts.append(part.current_attempt)
        part.current_attempt.bytes_rewound += bytes_rewound
        part.fresh_attempt = True
        self._bytes_rewound += bytes_rewound

    def _build_snapshot_locked(self):
        parts = {
            part_number: part.to_record()
            for part_number, part in sorted(self._parts.items())
        }
        ranges = ProgressRanges(
            sorted(
                (
                    part.confirmed_range
                    for part in self._parts.values()
                    if part.confirmed_range is not None
                ),
                key=lambda r: (r.start_byte, r.end_byte, r.part_number),
            )
        )
        confirmed_total = _union_length(ranges)
        watermark = _contiguous_watermark(ranges)
        if (
            self._finalized
            and self._success
            and self._total_size is not None
            and watermark == self._total_size
        ):
            watermark = self._total_size
        snapshot = ProgressSnapshot(
            total_size=self._total_size,
            chunk_size=self._chunk_size,
            bytes_read=self._bytes_read,
            bytes_attempted=self._bytes_read,
            bytes_rewound=self._bytes_rewound,
            net_bytes_transferred=self._bytes_read - self._bytes_rewound,
            bytes_confirmed=confirmed_total,
            confirmed_bytes=confirmed_total,
            acknowledged_bytes=confirmed_total,
            confirmed_total=confirmed_total,
            confirmed_watermark=watermark,
            acknowledged_watermark=watermark,
            contiguous_confirmed=watermark,
            confirmed_ranges=ranges,
            acknowledged_ranges=ranges,
            parts=parts,
            segments=parts,
            read_counts={
                part_number: part.read_count
                for part_number, part in parts.items()
            },
            failed=self._success is False,
            finalized=self._finalized,
            success=self._success,
            failure=self._failure,
        )
        return snapshot

    def __call__(self, bytes_transferred, **kwargs):
        return self.record_read(bytes_transferred, **kwargs)

    def __getitem__(self, key):
        return self.snapshot()[key]

    def get(self, key, default=None):
        return self.snapshot().get(key, default)

    def keys(self):
        return self.snapshot().keys()

    def items(self):
        return self.snapshot().items()

    def get_part(self, part_number):
        part_number = int(part_number)
        if part_number in self.parts:
            return self.parts[part_number]
        return None

    def read_count(self, part_number):
        part = self.get_part(part_number)
        if part is None:
            return 0
        return part.read_count

    def get_read_count(self, part_number):
        return self.read_count(part_number)

    def confirmed_range(self, part_number):
        part = self.get_part(part_number)
        if part is None:
            return None
        return part.confirmed_range

    def __getattr__(self, name):
        aliases = {
            'attempted_bytes': 'bytes_attempted',
            'acknowledged_total': 'bytes_confirmed',
            'watermark': 'confirmed_watermark',
            'confirmed': 'confirmed_ranges',
        }
        if name in aliases:
            return getattr(self, aliases[name])
        raise AttributeError(name)


def _union_length(ranges):
    if not ranges:
        return 0
    total = 0
    current_start = None
    current_end = None
    for range_ in ranges:
        if current_start is None:
            current_start = range_.start_byte
            current_end = range_.end_byte
        elif range_.start_byte <= current_end:
            current_end = max(current_end, range_.end_byte)
        else:
            total += current_end - current_start
            current_start = range_.start_byte
            current_end = range_.end_byte
    return total + current_end - current_start


def _contiguous_watermark(ranges):
    watermark = 0
    for range_ in ranges:
        if range_.start_byte > watermark:
            break
        watermark = max(watermark, range_.end_byte)
    return watermark


# Short aliases for callers that only need the progress abstraction.
ProgressTracker = UploadProgressTracker
TransferProgressTracker = UploadProgressTracker
AcknowledgedProgressTracker = UploadProgressTracker
ConfirmedProgressTracker = UploadProgressTracker
UploadProgress = UploadProgressTracker
AcknowledgedRange = ConfirmedRange
AcknowledgedRead = ConfirmedRange
ConfirmedRead = ConfirmedRange
SegmentProgress = PartProgress
