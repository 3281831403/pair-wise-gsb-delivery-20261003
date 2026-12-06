class PingState:
    """Track the lifecycle of the server-side ping flow.

    A ping goes through the following distinct states:

    * ``idle``: no ping is currently in flight.
    * ``pending``: the ping was generated and put in the outgoing queue, but
      has not been delivered to the client yet. The reply deadline does not
      start during this phase, so a slow polling client (or a wall clock
      jump) cannot time out a ping that was never actually sent.
    * ``waiting``: the ping was delivered on the wire, so the peer now needs
      to reply and the timeout window is running.
    * ``timed_out``: the reply deadline elapsed while ``waiting``.

    All timing is based on a monotonic clock so that wall clock adjustments
    never change an already confirmed window. Each ping carries a generation
    counter that survives transport switches and lets late responses from an
    old transport be distinguished from the response to the current ping.
    """

    IDLE = 'idle'
    PENDING = 'pending'
    WAITING = 'waiting'
    TIMED_OUT = 'timed_out'

    def __init__(self, monotonic):
        self._monotonic = monotonic
        self.status = self.IDLE
        self.generation = 0
        self.sent_at = None
        self.scheduled_at = None
        self.transport = None

    def schedule(self, transport=None):
        """Record that a new ping was queued for later delivery."""
        self.generation += 1
        self.status = self.PENDING
        self.scheduled_at = self._monotonic()
        self.sent_at = None
        self.transport = transport

    def mark_sent(self, transport=None):
        """Mark the currently queued ping as actually delivered."""
        if self.status == self.PENDING:
            self.status = self.WAITING
            self.sent_at = self._monotonic()
            if transport is not None:
                self.transport = transport

    def ack(self, generation=None, transport=None):
        """Acknowledge a pong, optionally validating its generation.

        Returns ``True`` only when the pong answers the ping currently in
        flight. A late pong from an older transport (or from a previous
        generation) is ignored and never resets the current window.
        """
        if generation is not None and generation != self.generation:
            return False
        if transport is not None and self.transport is not None and \
                transport != self.transport:
            return False
        if self.status in (self.PENDING, self.WAITING):
            self.status = self.IDLE
            self.sent_at = None
            self.scheduled_at = None
            self.transport = None
            return True
        return False

    def check_timeout(self, timeout):
        """Return ``True`` if the delivered ping has exceeded its deadline."""
        if self.status != self.WAITING or self.sent_at is None:
            return False
        return self._monotonic() - self.sent_at > timeout

    def mark_timed_out(self):
        self.status = self.TIMED_OUT

    def reset(self):
        self.status = self.IDLE
        self.sent_at = None
        self.scheduled_at = None
        self.transport = None


class BaseSocket:
    upgrade_protocols = ['websocket']

    def __init__(self, server, sid):
        self.server = server
        self.sid = sid
        self.queue = self.server.create_queue()
        self.ping = PingState(server.monotonic)
        self.connected = False
        self.upgrading = False
        self.upgraded = False
        self.closing = False
        self.closed = False
        self.session = {}

    @property
    def last_ping(self):
        """Backwards compatible view of the last delivered ping timestamp.

        Returns the monotonic timestamp of the ping currently waiting for a
        pong, or ``None`` when no ping is in flight.
        """
        return self.ping.sent_at if self.ping.status == PingState.WAITING \
            else None

    @last_ping.setter
    def last_ping(self, value):
        # Allow legacy/tests to force a delivered ping timestamp.
        if value is None:
            self.ping.reset()
        else:
            self.ping.status = PingState.WAITING
            self.ping.sent_at = value

    @property
    def ping_status(self):
        """Short operator-facing observation of the ping lifecycle."""
        return self.ping.status

    @property
    def ping_generation(self):
        """Generation of the most recently scheduled ping."""
        return self.ping.generation
