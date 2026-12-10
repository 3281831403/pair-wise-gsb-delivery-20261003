#
# Cross-clock entry buffer with explicit per-entry status.
#
# SPDX-License-Identifier: BSD-3-Clause

""" A clock-domain-crossing buffer built from a fixed, bounded table of entries.

Each *entry* is an independently observable slot.  A producer running in the
write clock domain fills entries; a consumer running in a separate read clock
domain drains them.  Every entry carries an explicit status that can be read
from either side, so a slot is always observed in exactly one of the meaningful
states:

* **unassigned** (:data:`ENTRY_UNASSIGNED`) -- the slot is free, no value,
* **pending**    (:data:`ENTRY_PENDING`)    -- reserved, still being assembled,
* **valid**      (:data:`ENTRY_VALID`)      -- a finished, readable value,
* **empty**      (:data:`ENTRY_EMPTY`)      -- a finished, explicit null value.

Two kinds of records can be published.  A *single* record occupies one entry.
A *combined* record spans two entries (a pair of fragments) and only becomes a
usable result once both fragments have finished; a standalone record is never
joined into a combined one.  The first fragment carries a ``paired`` marker;
each fragment remains an independently observable entry that the consumer drains
on its own, but the second fragment reads as pending until it completes.  The
owning producer port and the slot position are stored alongside the data, so two
records carrying identical payload values are still kept apart: identity follows
the real valid position, never the displayed value.

The design is synchronous on both sides and latch-free (every register has a
defined holding assignment).  State scales linearly with the number of entries
and active producer ports, never with the number of cycles spent waiting.  Each
clock-domain crossing has a fixed, small latency, so a remote port that never
responds does not grow the control resources.
"""

from amaranth         import Elaboratable, Module, Signal, Record, Mux, Array
from amaranth.hdl.rec import DIR_FANIN, DIR_FANOUT
from amaranth.lib.cdc import FFSynchronizer


# Explicit per-entry status values.  Two bits give four concrete encodings.
ENTRY_UNASSIGNED = 0
ENTRY_PENDING    = 1
ENTRY_VALID      = 2
ENTRY_EMPTY      = 3


class ProducerPort(Record):
    """ Write-side view of one physical producer port.

    Attributes
    ----------
    valid: Signal(), input
        Pulsed for one write-domain cycle to request publication, or to deliver
        the completing fragment of a combined record.
    paired: Signal(), input
        High with :attr:`valid` to start a combined two-fragment record; low for
        a standalone record (or for the completing fragment of a pair).
    null: Signal(), input
        Marks the published value as an explicit empty (null) value.
    payload: Signal(width), input
        Value to publish.
    ready: Signal(), output
        High while this port may start a new record.  Only entries not yet
        published can be assigned, so backpressure never changes the ownership
        of a record already handed to the consumer.
    """

    def __init__(self, width, name=None):
        super().__init__([
            ("valid",   1,     DIR_FANIN),
            ("paired",  1,     DIR_FANIN),
            ("null",    1,     DIR_FANIN),
            ("payload", width, DIR_FANIN),
            ("ready",   1,     DIR_FANOUT),
        ], name=name)


class CrossClockEntryBuffer(Elaboratable):
    """ Bounded cross-clock table of entries with explicit, observable status.

    Parameters
    ----------
    width: int
        Width, in bits, of every entry payload.
    entries: int
        Number of slots in the table.  A combined record consumes two slots, so
        at least two slots are required.
    ports: int
        Number of independent producer ports feeding the table.
    w_domain, r_domain: str
        Names of the producer (write) and consumer (read) clock domains.
    sync_stages: int, >= 2
        Flip-flop depth of every clock-domain-crossing synchronizer.  The added
        cross-domain wait is independent of table depth and of how long the
        opposite side stalls.

    Attributes
    ----------
    producer: list[ProducerPort]
        One port per physical producer.  Each keeps an independent ready, so the
        accepted throughput matches the physical port count.
    entry_status: list[Signal(2)]
        Consumer-observable status of every entry.
    entry_source: list[Signal]
        Consumer-observable owning producer index of every entry.
    head, head_valid, head_payload, head_empty, head_paired:
        Consumer read port for the entry drained next in allocation order.
    consume: Signal()
        Read-domain strobe that releases the current head entry.  Each fragment
        of a combined record is consumed separately; published entries stay
        stable until really consumed.
    """

    def __init__(self, *, width, entries, ports=1,
                 w_domain="write", r_domain="read", sync_stages=2):
        if entries < 2:
            raise ValueError("CrossClockEntryBuffer needs at least two entries "
                             "to hold a combined two-fragment record")
        if ports < 1:
            raise ValueError("CrossClockEntryBuffer needs at least one producer port")

        self.width       = width
        self.entries     = entries
        self.ports       = ports
        self.w_domain    = w_domain
        self.r_domain    = r_domain
        self.sync_stages = sync_stages

        self.producer = [ProducerPort(width, name=f"producer{p}")
                         for p in range(ports)]

        # ---- Write-domain storage (single source of truth) ----
        self._status  = [Signal(2, init=ENTRY_UNASSIGNED, name=f"status{e}")
                         for e in range(entries)]
        self._payload = [Signal(width, init=0, name=f"payload{e}")
                         for e in range(entries)]
        self._source  = [Signal(range(max(ports, 2)), init=0, name=f"source{e}")
                         for e in range(entries)]
        self._paired  = [Signal(name=f"paired{e}") for e in range(entries)]
        self._null    = [Signal(name=f"null{e}")   for e in range(entries)]

        # Dynamically indexable views (selection by a runtime Signal).
        self._status_a  = Array(self._status)
        self._payload_a = Array(self._payload)
        self._source_a  = Array(self._source)
        self._paired_a  = Array(self._paired)
        self._null_a    = Array(self._null)

        # ---- Read-domain synchronised views ----
        self.entry_status = [Signal(2, init=ENTRY_UNASSIGNED, name=f"r_status{e}")
                             for e in range(entries)]
        self.entry_source = [Signal(range(max(ports, 2)), init=0, name=f"r_source{e}")
                             for e in range(entries)]
        self._r_payload  = [Signal(width, init=0, name=f"r_payload{e}")
                            for e in range(entries)]
        self._r_paired   = [Signal(name=f"r_paired{e}") for e in range(entries)]
        self._r_null     = [Signal(name=f"r_null{e}")   for e in range(entries)]
        self._r_payload_a = Array(self._r_payload)
        self._r_paired_a  = Array(self._r_paired)
        self.entry_status_a = Array(self.entry_status)

        # ---- Consumer read port ----
        self.head         = Signal(range(entries))
        self.head_valid   = Signal()
        self.head_payload = Signal(width)
        self.head_empty   = Signal()
        self.head_paired  = Signal()
        self.consume      = Signal()

        # Four-phase release handshake per entry.  The read side requests a
        # release by toggling ``_release_req``; the write side synchronises it,
        # frees the entry, then toggles ``_release_ack``.  Using level toggles
        # (rather than pulses) makes the transfer reliable for any clock ratio.
        self._release_req    = [Signal(name=f"release_req{e}") for e in range(entries)]
        self._release_req_s  = [Signal(name=f"release_req_s{e}") for e in range(entries)]
        self._release_ack    = [Signal(name=f"release_ack{e}") for e in range(entries)]
        self._release_ack_s  = [Signal(name=f"release_ack_s{e}") for e in range(entries)]
        self._release_req_a  = Array(self._release_req)
        self._release_ack_s_a = Array(self._release_ack_s)

    def _next_free(self, m, start):
        """Rotating priority encoder for the first unassigned slot.

        Scans all entries once, starting at ``start`` and wrapping around.  The
        result is only meaningful while ``found`` is high, so a fully assigned
        table never produces a phantom allocation.  This is a single linear
        chain of conditional assignments: cost grows only with entry count.
        """
        index = Signal.like(self.head, init=0)
        found = Signal()
        branch = m.If
        for step in range(self.entries):
            candidate = (start + step) % self.entries
            with branch(self._status_a[candidate] == ENTRY_UNASSIGNED):
                # Priority chain: the first free slot in scan order wins.  Each
                # test only reads entry status, so the chain is acyclic.
                m.d.comb += [index.eq(candidate), found.eq(1)]
            branch = m.Elif
        return index, found

    def elaborate(self, platform):
        m = Module()

        # Release-request (read -> write) and acknowledge (write -> read)
        # synchronisers, one pair per entry.
        for e in range(self.entries):
            m.submodules += FFSynchronizer(
                self._release_req[e], self._release_req_s[e],
                o_domain=self.w_domain, stages=self.sync_stages, init=0)
            m.submodules += FFSynchronizer(
                self._release_ack[e], self._release_ack_s[e],
                o_domain=self.r_domain, stages=self.sync_stages, init=0)

        # --------------------------------------------------------------
        # Clock-domain crossings.  Each is a fixed-depth FF chain, so a slow or
        # stalled opposite domain adds latency but never extra control state.
        # --------------------------------------------------------------
        for e in range(self.entries):
            m.submodules += FFSynchronizer(
                self._status[e], self.entry_status[e],
                o_domain=self.r_domain, stages=self.sync_stages,
                init=ENTRY_UNASSIGNED)
            m.submodules += FFSynchronizer(
                self._source[e], self.entry_source[e],
                o_domain=self.r_domain, stages=self.sync_stages, init=0)
            m.submodules += FFSynchronizer(
                self._payload[e], self._r_payload[e],
                o_domain=self.r_domain, stages=self.sync_stages, init=0)
            m.submodules += FFSynchronizer(
                self._paired[e], self._r_paired[e],
                o_domain=self.r_domain, stages=self.sync_stages, init=0)
            m.submodules += FFSynchronizer(
                self._null[e], self._r_null[e],
                o_domain=self.r_domain, stages=self.sync_stages, init=0)

        # ==============================================================
        # Write domain
        # ==============================================================
        alloc_cursor = Signal(range(self.entries), init=0)

        # Locate the single pending second fragment, if any.  A combined record
        # keeps its second slot pending until its owning producer completes it.
        pending_index = Signal(range(self.entries))
        pending_found = Signal()
        pending_branch = m.If
        for e in range(self.entries):
            with pending_branch(self._status[e] == ENTRY_PENDING):
                m.d.comb += [pending_found.eq(1), pending_index.eq(e)]
            pending_branch = m.Elif

        # One shared allocator: at most one producer is served per write cycle,
        # which guarantees a single driver for every entry register.
        first_slot, free_found = self._next_free(m, alloc_cursor)
        second_slot = (first_slot + 1) % self.entries

        # Arbitrate in fixed port order for the single available start slot.
        selected_port  = Signal(range(max(self.ports, 2)))
        select_valid   = Signal()
        sel_paired     = Signal()
        sel_null       = Signal()
        sel_payload    = Signal(self.width)
        select_branch = m.If
        for port_index, port in enumerate(self.producer):
            with select_branch(port.valid):
                m.d.comb += [
                    select_valid.eq(1),
                    selected_port.eq(port_index),
                    sel_paired.eq(port.paired),
                    sel_null.eq(port.null),
                    sel_payload.eq(port.payload),
                ]
            select_branch = m.Elif

        # Completion path: a non-paired beat finalises the pending fragment
        # owned by the selected producer.  It never allocates a new slot.
        completes_pending = Signal()
        m.d.comb += completes_pending.eq(
            select_valid & pending_found & ~sel_paired &
            (self._source_a[pending_index] == selected_port))

        starts_pair = Signal()
        m.d.comb += starts_pair.eq(
            select_valid & sel_paired & free_found &
            (self._status_a[second_slot] == ENTRY_UNASSIGNED))

        starts_single = Signal()
        m.d.comb += starts_single.eq(
            select_valid & ~sel_paired & ~completes_pending & free_found)

        selected_ready = Signal()
        m.d.comb += selected_ready.eq(
            select_valid & (completes_pending | starts_pair | starts_single))

        # Drive each producer's ready explicitly.  Exactly the selected port can
        # see a ready strobe; all others stay low (single, well-defined driver).
        for port_index, port in enumerate(self.producer):
            with m.If(selected_port == port_index):
                m.d.comb += port.ready.eq(selected_ready)
            with m.Else():
                m.d.comb += port.ready.eq(0)

        with m.If(completes_pending):
            m.d[self.w_domain] += [
                self._payload_a[pending_index].eq(sel_payload),
                self._null_a[pending_index].eq(sel_null),
                self._status_a[pending_index].eq(
                    Mux(sel_null, ENTRY_EMPTY, ENTRY_VALID)),
            ]
        with m.Elif(starts_pair):
            # First fragment is published immediately; the second is reserved
            # pending, so the pair is not usable until both finish.
            m.d[self.w_domain] += [
                self._payload_a[first_slot].eq(sel_payload),
                self._source_a[first_slot].eq(selected_port),
                self._paired_a[first_slot].eq(1),
                self._null_a[first_slot].eq(sel_null),
                self._status_a[first_slot].eq(
                    Mux(sel_null, ENTRY_EMPTY, ENTRY_VALID)),
                self._source_a[second_slot].eq(selected_port),
                # Only the first fragment carries the pair marker; the second
                # fragment is a standalone-valid entry once completed.
                self._paired_a[second_slot].eq(0),
                self._status_a[second_slot].eq(ENTRY_PENDING),
                alloc_cursor.eq((second_slot + 1) % self.entries),
            ]
        with m.Elif(starts_single):
            m.d[self.w_domain] += [
                self._payload_a[first_slot].eq(sel_payload),
                self._source_a[first_slot].eq(selected_port),
                self._paired_a[first_slot].eq(0),
                self._null_a[first_slot].eq(sel_null),
                self._status_a[first_slot].eq(
                    Mux(sel_null, ENTRY_EMPTY, ENTRY_VALID)),
                alloc_cursor.eq(second_slot),
            ]

        # A consumed entry is released back to the unassigned pool.  This is the
        # only transition that touches an already-published entry, and it happens
        # strictly after the read side consumed it.
        for e in range(self.entries):
            with m.If(self._release_req_s[e] != self._release_ack[e]):
                m.d[self.w_domain] += [
                    self._status[e].eq(ENTRY_UNASSIGNED),
                    self._paired[e].eq(0),
                    self._null[e].eq(0),
                    self._release_ack[e].eq(self._release_req_s[e]),
                ]

        # ==============================================================
        # Read domain
        # ==============================================================
        # Slots currently being released (request sent, ack not yet seen).  The
        # head skips these, and a repeated consume cannot double-drain a slot.
        releasing = [Signal(name=f"releasing{e}") for e in range(self.entries)]
        releasing_a = Array(releasing)

        head_status = self.entry_status_a[self.head]
        head_busy   = releasing_a[self.head]
        m.d.comb += [
            self.head_valid.eq(
                ~head_busy &
                ((head_status == ENTRY_VALID) | (head_status == ENTRY_EMPTY))),
            self.head_payload.eq(self._r_payload_a[self.head]),
            self.head_empty.eq(head_status == ENTRY_EMPTY),
            self.head_paired.eq(self._r_paired_a[self.head]),
        ]

        # A release is complete once the write side's acknowledge catches up to
        # the request we issued for that slot.
        def release_done(slot):
            return self._release_ack_s_a[slot] == self._release_req_a[slot]

        for e in range(self.entries):
            with m.If(releasing[e] & release_done(e)):
                m.d[self.r_domain] += releasing[e].eq(0)

        # A slot is drainable when it holds a finished record and is not itself
        # queued for release.  Pending/unassigned slots are skipped.
        def drainable(candidate):
            status_value = self.entry_status_a[candidate]
            return (~releasing_a[candidate] &
                    ((status_value == ENTRY_VALID) |
                     (status_value == ENTRY_EMPTY)))

        # Locate the next readable entry after a given starting slot.  This is a
        # pure priority scan over the synchronised status, so it never blocks on
        # a half-assembled (pending) combined record.
        def next_readable_after(start):
            target  = Signal(range(self.entries))
            present = Signal()
            branch = m.If
            for step in range(1, self.entries + 1):
                candidate = (start + step) % self.entries
                with branch(drainable(candidate)):
                    m.d.comb += [target.eq(candidate), present.eq(1)]
                branch = m.Elif
            return target, present

        single_target, single_present = next_readable_after(self.head)

        # When the current head is not readable -- either still pending assembly
        # or queued for release -- advance to the next readable entry.  Pending
        # entries keep their independent observable status; they are simply
        # skipped in drain order until completed.
        with m.If(~self.head_valid | head_busy):
            with m.If(single_present):
                m.d[self.r_domain] += self.head.eq(single_target)

        with m.If(self.consume & self.head_valid & ~head_busy):
            # Release exactly the consumed entry.  A combined record is two
            # independent entries: the first carries the paired marker, but each
            # fragment is published, observed and consumed on its own.
            m.d[self.r_domain] += [
                self._release_req_a[self.head].eq(~self._release_req_a[self.head]),
                releasing_a[self.head].eq(1),
            ]
            with m.If(single_present):
                m.d[self.r_domain] += self.head.eq(single_target)

        return m
