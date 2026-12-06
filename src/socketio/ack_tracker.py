import asyncio
import collections
import threading

#: Diagnostic information about an acknowledgment that arrived after the
#: recipient reached a final state or after the tracking round was finalized.
LateAck = collections.namedtuple('LateAck', ['sid', 'ack_id', 'data'])


class AckRecord:
    """Acknowledgment state for a single recipient of a tracked emit.

    :ivar sid: the session ID of the recipient.
    :ivar ack_id: the acknowledgment ID that was assigned to this recipient.
    :ivar namespace: the namespace the event was dispatched on.
    :ivar room: the room (or list of rooms) the event was addressed to.
    :ivar status: one of ``'pending'``, ``'acknowledged'``, ``'disconnected'``
                  or ``'timeout'``.
    :ivar data: the arguments provided by the client in its acknowledgment,
                or ``None`` if no acknowledgment was received.
    """
    def __init__(self, sid, ack_id, namespace, room):
        self.sid = sid
        self.ack_id = ack_id
        self.namespace = namespace
        self.room = room
        self.status = 'pending'
        self.data = None

    def __repr__(self):
        return '<AckRecord sid={} ack_id={} status={}>'.format(
            self.sid, self.ack_id, self.status)


class _BaseAckTracker:
    PENDING = 'pending'
    ACKNOWLEDGED = 'acknowledged'
    DISCONNECTED = 'disconnected'
    TIMEOUT = 'timeout'

    def __init__(self, namespace, room):
        self.namespace = namespace
        self.room = room
        self.records = {}
        self.late_acks = []
        self.finalized = False

    @property
    def targets(self):
        """The list of session IDs that were addressed by this emit."""
        return list(self.records.keys())

    def is_target(self, sid):
        """Check if a session ID belongs to the target list of this emit."""
        return sid in self.records

    @property
    def results(self):
        """A dictionary with the acknowledgment record of each recipient,
        keyed by session ID."""
        return dict(self.records)

    @property
    def acknowledged(self):
        """The list of session IDs that acknowledged the event."""
        return [sid for sid, record in self.records.items()
                if record.status == self.ACKNOWLEDGED]

    @property
    def pending(self):
        """The list of session IDs that have not reached a final state."""
        return [sid for sid, record in self.records.items()
                if record.status == self.PENDING]

    @property
    def disconnected(self):
        """The list of session IDs that disconnected before acknowledging."""
        return [sid for sid, record in self.records.items()
                if record.status == self.DISCONNECTED]

    @property
    def timed_out(self):
        """The list of session IDs that did not acknowledge in time."""
        return [sid for sid, record in self.records.items()
                if record.status == self.TIMEOUT]

    @property
    def complete(self):
        """``True`` when all the recipients have reached a final state."""
        return all(record.status != self.PENDING
                   for record in self.records.values())

    def finalize(self):
        """End the tracking round.

        Recipients that are still pending are marked as timed out. Any
        acknowledgment that arrives after this method is called is recorded
        in the ``late_acks`` diagnostic list and does not change the final
        state of the recipient.
        """
        for record in self.records.values():
            if record.status == self.PENDING:
                record.status = self.TIMEOUT
        self.finalized = True
        self._update_complete()

    def _add_target(self, sid, ack_id):
        self.records[sid] = AckRecord(sid, ack_id, self.namespace, self.room)

    def _make_callback(self, sid):
        def callback(*args):
            self._receive_ack(sid, args)
        return callback

    def _receive_ack(self, sid, data):
        record = self.records.get(sid)
        if record is None:  # pragma: no cover
            return
        if self.finalized or record.status != self.PENDING:
            # the round has ended or this recipient already has a final
            # state, so this acknowledgment is only kept as a diagnostic
            self._add_late(sid, record.ack_id, data)
            return
        record.status = self.ACKNOWLEDGED
        record.data = data
        self._update_complete()

    def _record_disconnect(self, sid):
        record = self.records.get(sid)
        if record is not None and record.status == self.PENDING:
            record.status = self.DISCONNECTED
            self._update_complete()

    def _record_late_ack(self, sid, ack_id, data):
        record = self.records.get(sid)
        if record is not None and record.ack_id == ack_id:
            self._add_late(sid, ack_id, tuple(data))

    def _add_late(self, sid, ack_id, data):
        self.late_acks.append(LateAck(sid, ack_id, data))

    def _update_complete(self):
        if self.complete:
            self._set_complete_event()

    def _set_complete_event(self):  # pragma: no cover
        raise NotImplementedError


class AckTracker(_BaseAckTracker):
    """Tracks the acknowledgments of an event emitted to one or more
    clients.

    Instances of this class are returned by :meth:`.Server.emit_and_track`.
    """
    def __init__(self, namespace, room):
        super().__init__(namespace, room)
        self._complete_event = threading.Event()

    def wait(self, timeout=None):
        """Wait until all the recipients reach a final state.

        :param timeout: how many seconds to wait. If omitted, the wait
                        continues indefinitely.

        Returns ``True`` if all the recipients have a final state, or
        ``False`` if the timeout was reached. Recipients that did not
        respond in time remain pending, so this method can be called again
        to continue waiting for them. Use :meth:`finalize` to end the
        tracking round and mark the remaining recipients as timed out.
        """
        if self.complete:
            return True
        return self._complete_event.wait(timeout)

    def _set_complete_event(self):
        self._complete_event.set()


class AsyncAckTracker(_BaseAckTracker):
    """Tracks the acknowledgments of an event emitted to one or more
    clients.

    Instances of this class are returned by
    :meth:`.AsyncServer.emit_and_track`.
    """
    def __init__(self, namespace, room):
        super().__init__(namespace, room)
        self._complete_event = asyncio.Event()

    async def wait(self, timeout=None):
        """Wait until all the recipients reach a final state.

        :param timeout: how many seconds to wait. If omitted, the wait
                        continues indefinitely.

        Returns ``True`` if all the recipients have a final state, or
        ``False`` if the timeout was reached. Recipients that did not
        respond in time remain pending, so this method can be called again
        to continue waiting for them. Use :meth:`finalize` to end the
        tracking round and mark the remaining recipients as timed out.

        Note: this method is a coroutine.
        """
        if self.complete:
            return True
        try:
            await asyncio.wait_for(self._complete_event.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return True

    def _set_complete_event(self):
        self._complete_event.set()
