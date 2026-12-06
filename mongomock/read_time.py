"""Optional point-in-time (read time) support for queries.

A read time is a *logical observation anchor* for one query.  Every stage of
the query (the outer collection scan and every cross-collection stage such as
``$lookup`` / ``$graphLookup``) evaluates TTL visibility against this single
anchor, so a clock that advances while the query is running cannot make one
stage observe a different version of the data.

Physical TTL cleanup is a separate operation: it always uses the clock supplied
to the cleanup path (or ``mongomock.utcnow()`` by default) and records a
receipt per TTL index.  A snapshot read never deletes documents and never
changes the default TTL trigger path.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from datetime import timezone


# Supported keyword names for the optional read point.  ``read_time`` and
# ``read_at`` are the primary spellings; the aliases keep the feature usable
# with the naming used by different callers/probes.
READ_TIME_KWARG_NAMES = (
    'read_time',
    'read_at',
    'at_time',
    'snapshot_time',
    'snapshot_at',
    'as_of',
    'point_in_time',
    'readPoint',
    'pointInTime',
    'readTime',
    'readAt',
    'atTime',
    'snapshotTime',
    'asOf',
)

_CURRENT_READ_TIME = ContextVar('mongomock_current_read_time', default=None)


def normalize_read_time(read_time):
    """Normalize a read anchor to a comparable value.

    ``datetime`` values are compared the same way as ``mongomock.utcnow()``
    (naive UTC).  Numeric clocks (seconds since an arbitrary epoch used by
    simulated clocks) are preserved as numbers so they can be compared against
    numeric TTL field values.
    """
    if read_time is None:
        return None
    if isinstance(read_time, datetime):
        if read_time.tzinfo is not None:
            read_time = read_time.astimezone(timezone.utc).replace(tzinfo=None)
        return read_time
    if isinstance(read_time, bool):
        raise TypeError('read_time must be a datetime, number, or None')
    if isinstance(read_time, (int, float)):
        return read_time
    raise TypeError('read_time must be a datetime, number, or None')


def pop_read_time_kwargs(kwargs):
    """Remove any read-time alias from ``kwargs`` and return the anchor.

    All alias keys are consumed; the first non-``None`` value (in
    :data:`READ_TIME_KWARG_NAMES` order) wins.
    """
    read_time = None
    for name in READ_TIME_KWARG_NAMES:
        if name not in kwargs:
            continue
        value = normalize_read_time(kwargs.pop(name))
        if value is not None and read_time is None:
            read_time = value
    return read_time


def current_read_time():
    return _CURRENT_READ_TIME.get()


def set_current_read_time(read_time):
    return _CURRENT_READ_TIME.set(normalize_read_time(read_time))


def reset_current_read_time(token):
    _CURRENT_READ_TIME.reset(token)


@contextmanager
def read_time_scope(read_time):
    """Bind a read anchor for the duration of a block (e.g. a whole query)."""
    anchor = normalize_read_time(read_time)
    token = set_current_read_time(anchor)
    try:
        yield anchor
    finally:
        reset_current_read_time(token)
