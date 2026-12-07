import pytest

from loky.prefetch import PrefetchMap, ReaderError, prefetch_map


class TrackingReader:
    """Small iterator recording every value it produced.

    ``fail_after`` makes the reader raise ``fail_error`` when it is asked for
    the item located at ``fail_after`` (zero based).  It also records every
    read so tests can assert exactly how far the consumer made it advance.
    """

    def __init__(self, values, fail_after=None, fail_error=None):
        self._values = list(values)
        self._fail_after = fail_after
        self._fail_error = fail_error or RuntimeError("boom")
        self.reads = []
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise AssertionError("reader accessed after being closed")
        position = len(self.reads)
        if self._fail_after is not None and position == self._fail_after:
            self.closed = True
            raise self._fail_error
        if position >= len(self._values):
            raise StopIteration
        value = self._values[position]
        self.reads.append(value)
        return value

    def close(self):
        self.closed = True


def add_pair(left, right):
    return left + right


def test_success_order_is_preserved():
    left = TrackingReader([1, 2, 3])
    right = TrackingReader([10, 20, 30])
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    assert list(mapped) == [11, 22, 33]
    assert left.reads == [1, 2, 3]
    assert right.reads == [10, 20, 30]
    assert mapped.submitted_count() == 3


def test_prefetch_window_bounds_reads_when_paused():
    left = TrackingReader([1, 2, 3, 4])
    right = TrackingReader([10, 20, 30, 40])
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    # Merely building the iterator must not touch the readers.
    assert left.reads == []
    assert right.reads == []

    first = next(mapped)
    assert first == 11
    # Window of two rows: the first row is consumed, the second one must be
    # prefetched but the readers cannot run ahead any further.
    assert left.reads == [1, 2]
    assert right.reads == [10, 20]

    second = next(mapped)
    assert second == 22
    assert left.reads == [1, 2, 3]
    assert right.reads == [10, 20, 30]
    assert mapped.submitted_count() == 2


def test_paused_consumer_does_not_advance_readers():
    left = TrackingReader([1, 2, 3])
    right = TrackingReader([10, 20, 30])
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    next(mapped)
    reads_left = list(left.reads)
    reads_right = list(right.reads)

    # While the consumer is paused, nothing else must be pulled.
    assert mapped.status() is not None
    assert left.reads == reads_left
    assert right.reads == reads_right


def test_block_size_two_error_on_second_group_right_side():
    # Block length two: first group (positions 0 and 1) reads fine.  On the
    # next group, the left value is available but the right reader fails.
    left = TrackingReader([1, 2, 3, 4])
    right = TrackingReader([10, 20, 30], fail_after=2)
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    assert next(mapped) == 11
    assert next(mapped) == 22

    status = mapped.status()
    # Position 2 is blocked: its left orphan value is still reachable.
    assert 2 in status["failures"]
    error = status["failures"][2]
    assert isinstance(error, ReaderError)
    assert error.reader == 1
    assert error.position == 2
    assert isinstance(error.cause, RuntimeError)
    assert status["unpaired"][2] == {0: 3}
    assert error.partial == {0: 3}
    assert status["paired"] == {}

    with pytest.raises(ReaderError) as raised:
        next(mapped)
    assert raised.value.position == 2
    assert raised.value.reader == 1

    # Once the failure was delivered, the readers are never touched again.
    left_reads = list(left.reads)
    with pytest.raises(StopIteration):
        next(mapped)
    assert left.reads == left_reads


def test_orphan_value_has_explicit_destination():
    left = TrackingReader([1, 2])
    right = TrackingReader([10], fail_after=1)
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    assert next(mapped) == 11
    status = mapped.status()
    error = status["failures"][1]
    # The already fetched left value is exposed both on the error object and
    # under the unpaired bucket, keyed by its input position.
    assert error.partial == {0: 2}
    assert status["unpaired"][1][0] == 2


def test_submitted_count_matches_next_return_position():
    left = TrackingReader([1, 2, 3, 4])
    right = TrackingReader([10, 20, 30, 40])
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    for expected in (11, 22, 33):
        before = mapped.submitted_count()
        assert next(mapped) == expected
        assert mapped.submitted_count() == before + 1
    assert mapped.submitted_count() == 3

    # The next value actually returned sits at the reported position.
    assert next(mapped) == 44
    assert mapped.submitted_count() == 4


def test_close_returns_unsubmitted_and_stops_readers():
    left = TrackingReader([1, 2, 3, 4])
    right = TrackingReader([10, 20, 30, 40])
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    assert next(mapped) == 11
    leftover = mapped.close()

    # Position 1 was prefetched but never submitted and must be handed back.
    assert leftover["paired"] == [(1, [2, 20])]
    assert leftover["unpaired"] == {}
    assert leftover["failures"] == {}

    # Closed readers are never accessed and iteration stops cleanly.
    left.close()
    right.close()
    with pytest.raises(StopIteration):
        next(mapped)
    # Closing twice is a no-op.
    assert mapped.close() == {
        "paired": [],
        "unpaired": {},
        "failures": {},
    }


def test_close_with_pending_failure_keeps_orphan_and_error():
    left = TrackingReader([1, 2, 3])
    right = TrackingReader([10, 20], fail_after=2)
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    assert next(mapped) == 11
    assert next(mapped) == 22

    # Refilling after position 1 reaches position 2: left value 3 is read,
    # then the right reader fails.
    status = mapped.status()
    assert status["unpaired"][2] == {0: 3}
    assert isinstance(status["failures"][2], ReaderError)

    leftover = mapped.close()
    assert leftover["paired"] == []
    assert leftover["unpaired"][2] == {0: 3}
    assert isinstance(leftover["failures"][2], ReaderError)


def test_clean_exhaustion_reports_unpaired_orphan():
    left = TrackingReader([1, 2, 3])
    right = TrackingReader([10])
    mapped = PrefetchMap(add_pair, [left, right], window=2)

    assert list(mapped) == [11]
    status = mapped.status()
    # Position 1 got a left value but the right reader ended cleanly.
    assert status["unpaired"][1] == {0: 2}
    assert status["failures"] == {}
    assert status["paired"] == {}


def test_context_manager_closes_reader_window():
    left = TrackingReader([1, 2, 3])
    right = TrackingReader([10, 20, 30])
    with PrefetchMap(add_pair, [left, right], window=2) as mapped:
        assert next(mapped) == 11

    with pytest.raises(StopIteration):
        next(mapped)


def test_factory_function_supports_explicit_window():
    left = TrackingReader([1, 2, 3])
    right = TrackingReader([10, 20, 30])
    mapped = prefetch_map(add_pair, left, right, window=3)

    assert next(mapped) == 11
    # Window of three rows means all three rows are read up front.
    assert left.reads == [1, 2, 3]
    assert right.reads == [10, 20, 30]
    assert list(mapped) == [22, 33]


def test_invalid_arguments():
    with pytest.raises(ValueError):
        PrefetchMap(add_pair, [], window=1)
    with pytest.raises(ValueError):
        PrefetchMap(add_pair, [[1]], window=0)


def test_single_reader_maps_values():
    reader = TrackingReader([1, 2, 3])
    mapped = PrefetchMap(lambda value: value * 2, [reader], window=2)
    assert list(mapped) == [2, 4, 6]
    assert reader.reads == [1, 2, 3]
