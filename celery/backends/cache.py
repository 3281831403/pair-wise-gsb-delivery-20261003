"""Memcached and in-memory cache result backend."""
from kombu.utils.encoding import bytes_to_str, ensure_bytes
from kombu.utils.objects import cached_property

from celery.exceptions import ImproperlyConfigured
from celery.utils import deprecated
from celery.utils.functional import LRUCache
from celery.utils.log import get_logger

from .base import KeyValueStoreBackend

__all__ = ('CacheBackend', 'ReleaseReceipt')

logger = get_logger(__name__)

# Memcached reads a longer expiry as an absolute Unix time.
MAX_RELATIVE_EXPIRES = 30 * 24 * 60 * 60

W_CHORD_EXPIRES_TOO_LONG = """\
result_chord_expires is over 30 days, which memcached reads as an absolute \
time, so chord keys will expire at once.\
"""

REQUIRES_BACKEND = """\
The Memcached backend requires the 'pymemcache' library. \
The 'pylibmc' and 'python-memcached' libraries are no longer used.\
"""

UNKNOWN_BACKEND = """\
The cache backend {0!r} is unknown,
Please use one of the following backends instead: {1}\
"""

# Options only supported by pylibmc, dropped before creating the client.
PYLIBMC_ONLY_OPTIONS = ('behaviors', 'binary')

# Defaults applied to the pymemcache client unless set in
# cache_backend_options: wait for the server reply so that failed
# writes raise, and don't block forever on an unresponsive server.
DEFAULT_CLIENT_OPTIONS = {
    'default_noreply': False,
    'connect_timeout': 5.0,
    'timeout': 5.0,
}

# Global shared in-memory cache for in-memory cache client
# This is to share cache between threads
_DUMMY_CLIENT_CACHE = LRUCache(limit=5000)


def get_memcache_client():
    """Get pymemcache client factory."""
    try:
        from pymemcache.client.base import Client
        from pymemcache.client.hash import HashClient
        from pymemcache.client.retrying import RetryingClient
    except ImportError:
        raise ImproperlyConfigured(REQUIRES_BACKEND)

    def ClientFactory(servers=None, **kwargs):
        """Create a pymemcache client with optional retry support.

        Args:
            servers: List of server addresses
            **kwargs: Additional options including:
                - retry_attempts: Number of retry attempts (enables RetryingClient)
                - retry_delay: Delay between retries in seconds
                - retry_for: List of exceptions to retry for
                - do_not_retry_for: List of exceptions to not retry for
                - behaviors, binary: Ignored for backward compatibility
                  with pylibmc
        """
        # Remove pylibmc-specific options for backward compatibility
        for option in PYLIBMC_ONLY_OPTIONS:
            if option in kwargs:
                kwargs.pop(option)
                deprecated.warn(
                    description=f'The {option!r} cache backend option',
                    removal='6.0',
                    alternative='It is only supported by pylibmc and is ignored.',
                    stacklevel=3,
                )
        kwargs = {**DEFAULT_CLIENT_OPTIONS, **kwargs}

        # Extract retry-related options
        retry_attempts = kwargs.pop('retry_attempts', None)
        retry_delay = kwargs.pop('retry_delay', None)
        retry_for = kwargs.pop('retry_for', None)
        do_not_retry_for = kwargs.pop('do_not_retry_for', None)

        # Normalize/validate servers (CacheBackend passes a list, but guard other callers)
        if servers is None:
            servers = []
        elif isinstance(servers, str):
            servers = [servers]
        elif (
            isinstance(servers, tuple)
            and len(servers) == 2
            and isinstance(servers[0], str)
            and isinstance(servers[1], int)
        ):
            # Allow passing a single server address as (host, port)
            servers = [servers]
        elif not isinstance(servers, (list, tuple)):
            raise ImproperlyConfigured(
                f"Memcache servers must be a sequence of server addresses, got {type(servers)}: {servers!r}"
            )

        # Filter out empty entries (e.g. memcache:// or trailing ';')
        servers = [s for s in servers if s]
        if not servers:
            raise ImproperlyConfigured("No memcache servers provided")

        # Use HashClient for multiple servers, base Client for single server
        if len(servers) > 1:
            base_client = HashClient(servers, **kwargs)
        else:
            server = servers[0]
            if isinstance(server, (str, tuple)):
                base_client = Client(server, **kwargs)
            else:
                raise ImproperlyConfigured(
                    f"Memcache server address must be a string or tuple, got {type(server)}: {server!r}"
                )

        # Wrap with RetryingClient if retry options are specified
        if retry_attempts is not None:
            retry_kwargs = {'attempts': retry_attempts}
            if retry_delay is not None:
                retry_kwargs['retry_delay'] = retry_delay
            if retry_for is not None:
                retry_kwargs['retry_for'] = retry_for
            if do_not_retry_for is not None:
                retry_kwargs['do_not_retry_for'] = do_not_retry_for
            return RetryingClient(base_client, **retry_kwargs)

        return base_client

    return ClientFactory, bytes_to_str


def import_best_memcache():
    """Deprecated: use :func:`get_memcache_client` instead."""
    deprecated.warn(description='import_best_memcache()', removal='6.0',
                    alternative='Use get_memcache_client() instead.')
    try:
        import pymemcache
    except ImportError:
        raise ImproperlyConfigured(REQUIRES_BACKEND)
    return False, pymemcache, bytes_to_str


def get_best_memcache(*args, **kwargs):
    """Deprecated: use :func:`get_memcache_client` instead."""
    deprecated.warn(description='get_best_memcache()', removal='6.0',
                    alternative='Use get_memcache_client() instead.')
    return get_memcache_client()


class DummyClient:

    def __init__(self, *args, **kwargs):
        self.cache = _DUMMY_CLIENT_CACHE

    def get(self, key, *args, **kwargs):
        return self.cache.get(key)

    def get_multi(self, keys):
        cache = self.cache
        return {k: cache[k] for k in keys if k in cache}

    def set(self, key, value, *args, **kwargs):
        self.cache[key] = value

    def delete(self, key, *args, **kwargs):
        self.cache.pop(key, None)

    def incr(self, key, delta=1):
        return self.cache.incr(key, delta)

    def touch(self, key, expire):
        pass


class ReleaseReceipt:
    """Outcome of one grouped release made through
    :meth:`CacheBackend.release_group_result`.

    A receipt separates the objects that this call actually reclaimed from
    the shared parents that must stay alive because other registered
    readers still hold them, and from objects that had already been
    released by an earlier call. Releasing the same task twice therefore
    never counts twice: the second call reports it in
    :attr:`already_released` instead of :attr:`released`.

    Attributes:
        group_id: The group the release was made in.
        released: Tuple of task ids whose stored result this call deleted.
        retained: Tuple of parent task ids that still have registered
            readers and were therefore left in the backend.
        already_released: Tuple of task ids that were already released
            before this call, so the call was a no-op for them.
    """

    def __init__(self, group_id, released=(), retained=(),
                 already_released=()):
        self.group_id = group_id
        self.released = tuple(released)
        self.retained = tuple(retained)
        self.already_released = tuple(already_released)

    def __repr__(self):
        return (
            f'{type(self).__name__}('
            f'group_id={self.group_id!r}, released={self.released!r}, '
            f'retained={self.retained!r}, '
            f'already_released={self.already_released!r})'
        )

    def __eq__(self, other):
        if not isinstance(other, ReleaseReceipt):
            return NotImplemented
        return (
            self.group_id == other.group_id
            and self.released == other.released
            and self.retained == other.retained
            and self.already_released == other.already_released
        )

    def __hash__(self):
        return hash((
            self.group_id, self.released, self.retained,
            self.already_released,
        ))


backends = {
    'memcache': get_memcache_client,
    'memcached': get_memcache_client,
    'pylibmc': get_memcache_client,  # Backward compatibility
    'pymemcache': get_memcache_client,
    'memory': lambda: (DummyClient, ensure_bytes),
}


class CacheBackend(KeyValueStoreBackend):
    """Cache result backend."""

    servers = None
    supports_autoexpire = True
    supports_native_join = True
    implements_incr = True

    def __init__(self, app, expires=None, backend=None,
                 options=None, url=None, **kwargs):
        options = {} if not options else options
        super().__init__(app, **kwargs)
        self.url = url

        self.options = dict(self.app.conf.cache_backend_options,
                            **options)

        self.backend = url or backend or self.app.conf.cache_backend
        if self.backend:
            self.backend, _, servers = self.backend.partition('://')
            self.servers = servers.rstrip('/').split(';')
        self.expires = self.prepare_expires(expires, type=int)
        try:
            self.Client, self.key_t = backends[self.backend]()
        except KeyError:
            raise ImproperlyConfigured(UNKNOWN_BACKEND.format(
                self.backend, ', '.join(backends)))
        self._encode_prefixes()  # rencode the keyprefixes
        if (self._chord_expires is not None
                and self.chord_expires > MAX_RELATIVE_EXPIRES):
            logger.warning(W_CHORD_EXPIRES_TOO_LONG)

        # Explicit grouped release bookkeeping. Only the in-memory client
        # keeps state in this process, so the reference-counting strategy is
        # only available there; memcached has no atomic way to hold it.
        #
        # _release_groups maps a group id to a dict of:
        #   parent:  id of the shared parent result (or None)
        #   readers: set of child ids still holding the parent
        #   all:     every child id ever registered, for lookup
        # _release_tombstones holds ids released through a group so that a
        # late completion message cannot resurrect an already cleaned branch.
        self._release_groups = {}
        self._release_tombstones = set()

    def get(self, key):
        return self.client.get(key)

    def mget(self, keys):
        return self.client.get_multi(keys)

    def set(self, key, value):
        return self.client.set(key, value, self.expires or 0)

    def delete(self, key):
        return self.client.delete(key)

    def _apply_chord_incr(self, header_result_args, body, **kwargs):
        chord_key = self.get_key_for_chord(header_result_args[0])
        self.client.set(chord_key, 0, self.chord_expires or 0)
        return super()._apply_chord_incr(
            header_result_args, body, **kwargs)

    def incr(self, key):
        return self.client.incr(key, 1)

    def expire(self, key, value):
        return self.client.touch(key, value or 0)

    def _supports_grouped_release(self):
        # The reference counts and tombstones live in process memory and the
        # DummyClient shares one in-process LRU cache, so only memory:// can
        # offer the grouped release contract.
        return self.backend == 'memory'

    def register_release_group(self, group_id, child_ids, parent_id=None):
        """Register a result group whose child results share a parent.

        Once registered, :meth:`release_group_result` releases one child at a
        time and only reclaims ``parent_id`` after every registered child has
        been released. Re-registering the same group is idempotent: new child
        ids join the existing set instead of resetting the readers.

        Arguments:
            group_id (str): Identifier of the release group.
            child_ids (Iterable[str]): Ids of the results that read the
                shared parent and must each release it before it is reclaimed.
            parent_id (str): Id of the shared parent result, or :const:`None`
                when the group has no parent to protect.
        """
        if not self._supports_grouped_release():
            raise NotImplementedError(
                'Grouped release is only supported by the in-memory '
                '(memory://) cache backend.'
            )
        children = {child_id for child_id in child_ids if child_id}
        entry = self._release_groups.get(group_id)
        if entry is None:
            self._release_groups[group_id] = {
                'parent': parent_id,
                'readers': set(children),
                'all': set(children),
            }
            return
        if parent_id is not None and entry['parent'] is not None \
                and parent_id != entry['parent']:
            raise ValueError(
                f"Release group {group_id!r} is already registered with "
                f"parent {entry['parent']!r}, cannot rebind it to "
                f"{parent_id!r}."
            )
        if entry['parent'] is None and parent_id is not None:
            entry['parent'] = parent_id
        released_children = entry['all'] - entry['readers']
        # A child registered again after it had been released does not become
        # a live reader: re-registering never resurrects a release.
        new_children = (children - entry['all']) - released_children
        entry['all'].update(children)
        entry['readers'].update(new_children)

    def release_group_result(self, group_id, task_id):
        """Release one result inside a registered release group.

        The task's own result is deleted on its first release. Releasing the
        same task again is a no-op that is reported separately, so a duplicate
        release never counts twice. The shared parent is reclaimed only once
        no registered reader remains; otherwise it is reported as retained.

        Returns:
            ReleaseReceipt: Receipt describing what was released, what was
                retained because readers remain, and what was already
                released before this call.
        """
        if not self._supports_grouped_release():
            raise NotImplementedError(
                'Grouped release is only supported by the in-memory '
                '(memory://) cache backend.'
            )
        try:
            entry = self._release_groups[group_id]
        except KeyError:
            raise KeyError(
                f'No release group registered with id {group_id!r}.'
            )

        released = []
        already_released = []
        retained = []

        if task_id not in entry['all']:
            raise KeyError(
                f"Task {task_id!r} is not part of release group "
                f"{group_id!r}."
            )

        if task_id not in entry['readers']:
            # Idempotent release: do not delete or count it a second time.
            already_released.append(task_id)
        else:
            entry['readers'].discard(task_id)
            self._delete_task_result(task_id)
            self._release_tombstones.add(task_id)
            released.append(task_id)

        parent_id = entry['parent']
        if parent_id is not None:
            if entry['readers']:
                retained.append(parent_id)
            else:
                # Every registered reader has now released the parent, so the
                # shared result can finally be reclaimed.
                self._delete_task_result(parent_id)
                self._release_tombstones.add(parent_id)
                released.append(parent_id)

        return ReleaseReceipt(
            group_id,
            released=released,
            retained=retained,
            already_released=already_released,
        )

    def discard_release_group(self, group_id):
        """Drop the bookkeeping for a release group.

        This only removes the reader tracking (and any tombstones that no
        longer belong to any group); results already deleted by
        :meth:`release_group_result` stay deleted.
        """
        entry = self._release_groups.pop(group_id, None)
        if entry is None:
            return
        live_groups = self._release_groups.values()
        for task_id in entry['all']:
            if not any(task_id in group['all'] for group in live_groups):
                self._release_tombstones.discard(task_id)
        parent_id = entry['parent']
        if parent_id is not None and not any(
                parent_id == group['parent'] for group in live_groups):
            self._release_tombstones.discard(parent_id)

    def _delete_task_result(self, task_id):
        self._cache.pop(task_id, None)
        self.delete(self.get_key_for_task(task_id))

    def store_result(self, task_id, result, state,
                     traceback=None, request=None, **kwargs):
        # A task released through a grouped release is tombstoned: a late
        # completion (or progress) message must not turn the cleaned branch
        # back into a retrievable successful result.
        if task_id in self._release_tombstones:
            logger.debug(
                'Discarding late result for released task %r (state=%r)',
                task_id, state,
            )
            return self.encode_result(result, state)
        return super().store_result(
            task_id, result, state, traceback=traceback,
            request=request, **kwargs)

    @cached_property
    def client(self):
        return self.Client(self.servers, **self.options)

    def __reduce__(self, args=(), kwargs=None):
        kwargs = {} if not kwargs else kwargs
        servers = ';'.join(self.servers)
        backend = f'{self.backend}://{servers}/'
        kwargs.update(
            {'backend': backend,
             'expires': self.expires,
             'options': self.options})
        return super().__reduce__(args, kwargs)

    def as_uri(self, *args, **kwargs):
        """Return the backend as an URI.

        This properly handles the case of multiple servers.
        """
        servers = ';'.join(self.servers)
        return f'{self.backend}://{servers}/'
