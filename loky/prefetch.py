"""Bounded prefetching zip iterator with explicit reader error reporting.

This module provides :class:`PrefetchMap`, a pull based iterator that zips
several input iterables ("readers") together and applies a function to each
formed pair.  Unlike a plain ``map`` built on ``zip``, the amount of data
pulled from the readers is bounded by an explicit *window* and the consumer
keeps full control over the input positions:

* the window only grows when the consumer asks for a new result, so a paused
  consumer never makes the readers advance,
* positions are always distinguished between fully paired rows, rows that
  could not be completed and reader failures, both carrying their original
  input position,
* closing the iterator hands back every value that was read but never
  submitted and guarantees that the closed readers are never touched again.
"""


class ReaderError(Exception):
    """Raised when one of the input readers fails while being consumed.

    Attributes:
        reader: zero based index of the reader that failed.
        position: input position the reader was asked to provide.
        cause: the original exception raised by the reader.
        partial: values already read for ``position`` from the readers that
            did not fail, indexed by reader index.
    """

    def __init__(self, reader, position, cause, partial=None):
        self.reader = reader
        self.position = position
        self.cause = cause
        self.partial = {} if partial is None else dict(partial)
        message = (
            f"reader {reader} failed at input position {position}: "
            f"{type(cause).__name__}: {cause}"
        )
        super().__init__(message)

    def __reduce__(self):
        return (
            type(self),
            (self.reader, self.position, self.cause, self.partial),
        )


class PrefetchMap:
    """Iterator mapping a function over zipped readers with a bounded window.

    Args:
        fn: callable applied to every fully paired row.  It receives as many
            arguments as there are readers.
        readers: input iterables consumed in lockstep, one value per row.
        window: maximum number of rows (paired or pending) kept in flight.
            The readers are never asked for more than ``window`` rows ahead
            of the next position to return.

    The iterator yields the successful results in input order, one row at a
    time.  Reader failures are not silently swallowed: they surface through
    :meth:`status` and are re-raised when the consumer reaches the faulty
    position.
    """

    def __init__(self, fn, readers, window):
        readers = list(readers)
        if not readers:
            raise ValueError("at least one reader is required")
        if window < 1:
            raise ValueError("window must be >= 1")
        self.fn = fn
        self._readers = [iter(reader) for reader in readers]
        self._n_readers = len(self._readers)
        self._window = window

        # Position that the next call to ``next`` will return.
        self._next_position = 0
        # Total number of rows fully read and handed to the consumer.
        self._submitted = 0
        # Rows fully paired, keyed by their input position.
        self._paired = {}
        # Positions that cannot be completed anymore, keyed by position and
        # storing the :class:`ReaderError` that blocked them.
        self._blocked = {}
        # Values read for a position that is not complete yet, indexed by
        # position then reader index.
        self._partial = {}
        # Set once a reader is cleanly exhausted: the stream can only stop.
        self._exhausted = False
        self._closed = False

    # -- ------------------------------------------------------------------
    # Iteration protocol
    # -- ------------------------------------------------------------------
    def __iter__(self):
        return self

    def __next__(self):
        if self._closed:
            raise StopIteration
        self._fill()
        position = self._next_position
        if position in self._paired:
            row = self._paired.pop(position)
            self._next_position += 1
            self._submitted += 1
            return self.fn(*row)
        if position in self._blocked:
            # Reaching a blocked position terminates the stream.  Mark the
            # iterator as closed without dropping the already read orphan
            # values, which stay reachable through the error and status.
            self._closed = True
            raise self._blocked[position]
        raise StopIteration

    # -- ------------------------------------------------------------------
    # Introspection
    # -- ------------------------------------------------------------------
    def submitted_count(self):
        """Number of rows already returned to the consumer."""
        return self._submitted

    def status(self):
        """Describe every input position currently held in the window.

        Returns a dict with three keys, each mapping positions to data:

        * ``paired``: fully formed rows, mapped to their tuple of values,
        * ``unpaired``: positions not completable yet, mapped to a dict of
          the values already available indexed by reader index,
        * ``failures``: positions blocked by a reader failure, mapped to the
          corresponding :class:`ReaderError`.
        """
        return {
            "paired": {
                position: list(row) for position, row in self._paired.items()
            },
            "unpaired": {
                position: dict(values)
                for position, values in self._partial.items()
            },
            "failures": dict(self._blocked),
        }

    def pending(self):
        """Rows already fully read but not yet returned to the consumer.

        Returns a list of ``(position, row)`` tuples ordered by position.
        """
        return [
            (position, list(self._paired[position]))
            for position in sorted(self._paired)
        ]

    # -- ------------------------------------------------------------------
    # Lifecycle
    # -- ------------------------------------------------------------------
    def close(self):
        """Stop pulling from the readers and give back unsubmitted values.

        Returns a dict with:

        * ``paired``: ``(position, row)`` tuples read but not yet returned,
        * ``unpaired``: orphan values indexed by position and reader index,
        * ``failures``: reader errors indexed by position.

        After closing, the readers are never accessed again and further
        iteration simply stops.
        """
        if self._closed:
            return {"paired": [], "unpaired": {}, "failures": {}}
        self._closed = True
        leftover = {
            "paired": [
                (position, list(self._paired.pop(position)))
                for position in sorted(self._paired)
            ],
            "unpaired": {
                position: dict(values)
                for position, values in self._partial.items()
            },
            "failures": dict(self._blocked),
        }
        self._paired.clear()
        self._partial.clear()
        return leftover

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    # -- ------------------------------------------------------------------
    # Internal machinery
    # -- ------------------------------------------------------------------
    def _in_flight(self):
        positions = set(self._paired)
        positions.update(self._blocked)
        positions.update(self._partial)
        return len(positions)

    def _fill(self):
        """Pull rows from the readers until the window is saturated.

        The method is strictly pull based: it only advances the readers when
        there is room below ``window`` and stops as soon as the window is
        full or a reader is exhausted / has failed.
        """
        while self._in_flight() < self._window:
            if self._exhausted:
                break
            position = self._next_position + self._in_flight()
            row = []
            partial = {}
            failure = None
            for index in range(self._n_readers):
                try:
                    value = next(self._readers[index])
                except StopIteration:
                    failure = "exhausted"
                    break
                except Exception as cause:
                    failure = ReaderError(index, position, cause, partial)
                    break
                row.append(value)
                partial[index] = value

            if failure is None:
                self._paired[position] = tuple(row)
                continue

            if failure == "exhausted":
                # A clean end of stream: orphan values belong to a row that
                # can never be completed, report them as unpaired only when
                # some readers did provide a value.
                if partial:
                    self._partial[position] = partial
                # Nothing else can be formed past a clean exhaustion.  The
                # readers are simply never consulted again.
                self._exhausted = True
                break

            # A reader failed: the position is blocked forever while the
            # values already read for it remain reachable as orphans.
            self._blocked[position] = failure
            if partial:
                self._partial[position] = partial
            # A failure poisons every reader: they must not be touched again.
            self._exhausted = True
            break


def prefetch_map(fn, *readers, window=1):
    """Build a :class:`PrefetchMap` over zipped readers.

    ``window`` sets the explicit prefetch range, i.e. the maximum number of
    input positions the readers may be asked for ahead of the consumer.
    """
    return PrefetchMap(fn, readers, window)
