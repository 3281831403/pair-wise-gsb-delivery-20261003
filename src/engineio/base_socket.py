import time
from collections import deque


class PollResult(list):
    """The packets returned by a poll request.

    This is a regular list of packets with a few extra attributes that
    describe the result of the poll operation.
    """
    def __init__(self, packets=None, payload_size=0, oversized=False,
                 has_more=False):
        super().__init__(packets or [])
        self.payload_size = payload_size
        self.size = payload_size
        self.oversized = oversized
        self.exceeded = oversized
        self.payload_exceeded = oversized
        self.has_more = has_more


class BaseSocket:
    upgrade_protocols = ['websocket']
    max_payload = None
    _queue_empty_marker = object()
    _queue_peek_unsupported = object()

    def __init__(self, server, sid, max_payload=None):
        self.server = server
        self.sid = sid
        self.queue = self.server.create_queue()
        self._pending = deque()
        self._inflight_get = None
        self.last_ping = time.time()
        self.connected = False
        self.upgrading = False
        self.upgraded = False
        self.closing = False
        self.closed = False
        self.session = {}
        if max_payload is None:
            for name in ('max_payload', 'max_poll_payload',
                         'poll_payload_limit', 'poll_max_payload',
                         'max_payload_size', 'max_poll_size'):
                value = getattr(server, name, None)
                if isinstance(value, int) and not isinstance(value, bool):
                    max_payload = value
                    break
        self.max_payload = max_payload
        self.poll_payload_size = 0
        self.poll_payload_oversized = False
        self.poll_has_more = False

    def _effective_max_payload(self, max_payload):
        if max_payload is not None:
            return max_payload
        for name in ('max_payload', 'max_poll_payload',
                     'poll_payload_limit', 'poll_max_payload',
                     'max_payload_size', 'max_poll_size',
                     'max_http_buffer_size'):
            value = getattr(self, name, None)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        for name in ('max_payload', 'max_poll_payload',
                     'poll_payload_limit', 'poll_max_payload',
                     'max_payload_size', 'max_poll_size'):
            value = getattr(self.server, name, None)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        return None

    def _peek_queue(self):
        """Return the next queued item without removing it."""
        if self._pending:
            return self._pending[0]

        queue = self.queue
        items = getattr(queue, 'queue', None)
        if items is None or not hasattr(items, '__getitem__'):
            items = getattr(queue, '_queue', None)
        if items is None or not hasattr(items, '__getitem__'):
            return self._queue_peek_unsupported

        mutex = getattr(queue, 'mutex', None)
        if mutex is not None:
            with mutex:
                return items[0] if len(items) else self._queue_empty_marker
        return items[0] if len(items) else self._queue_empty_marker

    def _poll_result(self, packets, payload_size=0, oversized=False,
                     has_more=False):
        self.poll_payload_size = payload_size
        self.poll_payload_oversized = oversized
        self.poll_payload_exceeded = oversized
        self.poll_oversized = oversized
        self.poll_has_more = has_more
        return PollResult(packets, payload_size=payload_size,
                          oversized=oversized, has_more=has_more)
