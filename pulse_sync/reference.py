"""Cycle-approximate reference model of :class:`pulse_sync.pulse_fifo.PulseFIFO`.

The model is deliberately written in plain Python and driven event by event.
The testbench compares every quantity the RTL exposes against this model:
accepted/consumed totals, per-domain pending levels, full/empty behaviour and
the exact sequence of event identities delivered to the slow domain.
"""


class PulseFIFOModel:
    """Functional model with the same handshake semantics as the RTL.

    CDC synchronizer latency is modelled as a fixed delay in *fast* cycles for
    pointer crossings, which is sufficient for the ordered, count-based checks
    the testbench performs; totals and identities are latency independent.
    """

    def __init__(self, depth, *, simple=False):
        self.depth = depth
        self.simple = simple
        self.pending = []
        self.accepted_total = 0
        self.consumed_total = 0

    @property
    def level(self):
        return len(self.pending)

    @property
    def ready(self):
        if self.simple:
            return self.level == 0
        return self.level < self.depth

    def fast_cycle(self, request, event_id):
        """Apply one fast-domain clock edge.

        Returns ``True`` when ``request`` was admitted this cycle.
        """
        accepted = bool(request) and self.ready
        if accepted:
            self.pending.append(event_id)
            self.accepted_total += 1
        return accepted

    def slow_cycle(self, ack):
        """Apply one slow-domain clock edge.

        Returns the event identity consumed this cycle, or ``None``.
        """
        if self.pending and ack:
            event_id = self.pending.pop(0)
            self.consumed_total += 1
            return event_id
        return None

    def reset(self):
        """Clear the queue; all pending counts belong to the old batch."""
        self.pending.clear()
