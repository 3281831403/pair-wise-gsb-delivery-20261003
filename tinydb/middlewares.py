"""
Contains the :class:`base class <tinydb.middlewares.Middleware>` for
middlewares and implementations.
"""
from copy import deepcopy
from typing import Optional

from tinydb import Storage


class _Sentinel:
    """Marker for a table that is absent from the current state."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self):
        return '<DROPPED>'

    def __deepcopy__(self, memo):
        return self


_DROPPED = _Sentinel()


class Middleware:
    """
    The base class for all Middlewares.

    Middlewares hook into the read/write process of TinyDB allowing you to
    extend the behaviour by adding caching, logging, ...

    Your middleware's ``__init__`` method has to call the parent class
    constructor so the middleware chain can be configured properly.
    """

    def __init__(self, storage_cls) -> None:
        self._storage_cls = storage_cls
        self.storage: Storage = None  # type: ignore

    def __call__(self, *args, **kwargs):
        """
        Create the storage instance and store it as self.storage.

        Usually a user creates a new TinyDB instance like this::

            TinyDB(storage=StorageClass)

        The storage keyword argument is used by TinyDB this way::

            self.storage = storage(*args, **kwargs)

        As we can see, ``storage(...)`` runs the constructor and returns the
        new storage instance.


        Using Middlewares, the user will call::

                                       The 'real' storage class
                                       v
            TinyDB(storage=Middleware(StorageClass))
                       ^
                       Already an instance!

        So, when running ``self.storage = storage(*args, **kwargs)`` Python
        now will call ``__call__`` and TinyDB will expect the return value to
        be the storage (or Middleware) instance. Returning the instance is
        simple, but we also got the underlying (*real*) StorageClass as an
        __init__ argument that still is not an instance.
        So, we initialize it in __call__ forwarding any arguments we receive
        from TinyDB (``TinyDB(arg1, kwarg1=value, storage=...)``).

        In case of nested Middlewares, calling the instance as if it was a
        class results in calling ``__call__`` what initializes the next
        nested Middleware that itself will initialize the next Middleware and
        so on.
        """

        self.storage = self._storage_cls(*args, **kwargs)

        return self

    def __getattr__(self, name):
        """
        Forward all unknown attribute calls to the underlying storage, so we
        remain as transparent as possible.
        """

        return getattr(self.__dict__['storage'], name)


class CachingMiddleware(Middleware):
    """
    Add some caching to TinyDB.

    This Middleware aims to improve the performance of TinyDB by reading
    always from the cache and deferring write operations until either
    :attr:`WRITE_CACHE_SIZE` writes have been collected, :meth:`flush` is
    called or the storage is closed.

    Only tables that this middleware instance actually modified are written
    back. On :meth:`flush`, the current storage state is read and every
    modified table is compared against the snapshot this cache last saw.
    Tables that were changed both locally and in the underlying storage are a
    conflict: the flush is aborted atomically (nothing is written, no local
    change is discarded) and a :class:`CachingMiddlewareConflictError` is
    raised. Tables modified only in the storage are merged into the write, so
    multiple caches can share one storage as long as they touch different
    tables.
    """

    #: The number of write operations to cache before writing to disc
    WRITE_CACHE_SIZE = 1000

    def __init__(self, storage_cls):
        # Initialize the parent constructor
        super().__init__(storage_cls)

        # Prepare the cache
        self.cache = None
        self._cache_modified_count = 0
        self._closed = False
        # Snapshot of every table as it was when this cache last observed the
        # storage. Values may be the internal ``_DROPPED`` sentinel to record
        # a table that existed in the snapshot but has since been removed.
        self._table_bases: Optional[dict] = None

    @property
    def dirty_tables(self) -> frozenset[str]:
        """
        Names of the tables that have uncommitted local changes.

        A table counts as dirty when it was created, updated or removed after
        the last successful flush.
        """

        if self._table_bases is None or self.cache is None:
            return frozenset()

        return frozenset(
            name
            for name in set(self._table_bases) | set(self.cache)
            if not self._matches_base(name)
        )

    def read(self):
        if self._closed:
            raise ValueError('I/O operation on closed storage')

        if self.cache is None:
            # Empty cache: read from the storage
            self.cache = self.storage.read()
            if self.cache is not None and self._table_bases is None:
                # Remember the storage state so later flushes can tell which
                # tables this cache has modified and whether the storage was
                # changed in the meantime.
                self._table_bases = deepcopy(self.cache)

        # Return the cached data
        return self.cache

    def write(self, data):
        if self._closed:
            raise ValueError('I/O operation on closed storage')

        if self._table_bases is None:
            # The cache was populated without a prior read (e.g. a brand-new
            # database): take a snapshot of the current storage state first.
            self._table_bases = deepcopy(self.storage.read() or {})

        # Store data in cache
        self.cache = data
        self._cache_modified_count += 1

        # Check if we need to flush the cache
        if self._cache_modified_count >= self.WRITE_CACHE_SIZE:
            self.flush()

    def flush(self):
        """
        Flush the tables modified by this cache to the underlying storage.

        The flush is atomic: conflicts on any modified table are detected
        *before* anything is written. When a conflict is found, no table is
        written and all local changes remain cached, so retrying after
        resolving the conflict does not lose track of what was changed.

        :raises CachingMiddlewareConflictError: if a table modified by this
            cache was also modified in the underlying storage since this
            cache last observed it.
        """
        if self._closed:
            raise ValueError('I/O operation on closed storage')

        if self._cache_modified_count == 0:
            return

        dirty = self.dirty_tables
        if not dirty:
            self._cache_modified_count = 0
            return

        remote = self.storage.read() or {}

        conflicts = self._detect_conflicts(remote)
        if conflicts:
            raise CachingMiddlewareConflictError(conflicts)

        # No conflicts: merge the locally modified tables into the current
        # storage state and write the combined result in one operation.
        merged = dict(remote)
        for name in dirty:
            local = self.cache.get(name, _DROPPED)
            if local is _DROPPED:
                merged.pop(name, None)
            else:
                merged[name] = local

        self.storage.write(merged)

        # Adopt the written state as the new snapshot. The cached view is kept
        # in sync, including tables that another cache may have added.
        self.cache = merged
        self._table_bases = deepcopy(merged)
        self._cache_modified_count = 0

    def resolve_conflict(self, table_name: str, value=None):
        """
        Rebase a conflicting table onto the current storage state.

        This marks the table's local change as handled after a
        :class:`CachingMiddlewareConflictError`. By default the table is
        replaced with whatever the underlying storage currently holds (use
        ``None`` when the table was removed remotely). Pass ``value`` to
        instead record a merged table state as the new local pending change.

        After resolving every conflicting table, :meth:`flush` can be called
        again. The remaining local changes of all other tables are preserved.

        :param table_name: Name of the conflicting table.
        :param value: Merged table data, or ``None`` to accept the remote
                      state (including a remotely removed table).
        """
        if self._closed:
            raise ValueError('I/O operation on closed storage')

        remote = self.storage.read() or {}
        remote_value = remote.get(table_name, _DROPPED)

        if value is None:
            new_value = remote_value
        else:
            new_value = value

        if self.cache is None:
            self.cache = {}

        if new_value is _DROPPED:
            self.cache.pop(table_name, None)
        else:
            self.cache[table_name] = new_value

        if self._table_bases is None:
            self._table_bases = {}
        self._table_bases[table_name] = deepcopy(remote_value)

    def _detect_conflicts(self, remote: dict) -> dict:
        conflicts = {}
        for name in self.dirty_tables:
            local = self.cache.get(name, _DROPPED)
            remote_value = remote.get(name, _DROPPED)
            base = self._table_bases.get(name, _DROPPED)

            if remote_value != base:
                # The storage changed a table this cache also touched.
                conflicts[name] = {
                    'local': None if local is _DROPPED else local,
                    'remote': None if remote_value is _DROPPED
                    else remote_value,
                }

        return conflicts

    def _matches_base(self, name: str) -> bool:
        base = self._table_bases.get(name, _DROPPED)
        current = self.cache.get(name, _DROPPED)

        if current is _DROPPED:
            return base is _DROPPED

        return base is not _DROPPED and base == current

    def close(self):
        if self._closed:
            return

        # Flush potentially unwritten data
        self.flush()

        # Let the storage clean up too
        self.storage.close()
        self._closed = True
        self.cache = None
        self._table_bases = None


class CachingMiddlewareConflictError(Exception):
    """
    Raised when a :class:`CachingMiddleware` flush hits a table conflict.

    A conflict means that a table with uncommitted local changes was also
    modified in the underlying storage since the cache last observed it. The
    failed flush writes nothing and keeps every local change cached, so the
    caller can inspect the conflicting states, resolve them with
    :meth:`CachingMiddleware.resolve_conflict` and flush again.

    ``None`` is used in :attr:`conflicts` (and :attr:`local`/:attr:`remote`)
    to represent a table that has been removed on the respective side.
    """

    def __init__(self, conflicts: dict):
        self.conflicts = conflicts
        table_names = ', '.join(sorted(conflicts))
        super().__init__(
            f'Conflict while flushing CachingMiddleware on table(s): '
            f'{table_names}'
        )

    @property
    def table_name(self) -> str:
        """
        Name of the conflicting table. Only valid for a single-table conflict.
        """

        (name,) = self.conflicts
        return name

    @property
    def local(self):
        """Local pending state of the conflicting table (single conflict)."""

        return self.conflicts[self.table_name]['local']

    @property
    def remote(self):
        """Storage state of the conflicting table (single conflict)."""

        return self.conflicts[self.table_name]['remote']
