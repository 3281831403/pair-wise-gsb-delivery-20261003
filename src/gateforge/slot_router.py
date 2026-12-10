"""Slot router: a hot-pluggable multi-port in-flight transaction tracker.

A table of ``slot_count`` slots tracks transactions across three independent phases. Every slot is
in one of the following states:

- ``S_IDLE``    (0): unallocated.
- ``S_PENDING`` (1): a request owns the slot, no response recorded yet.
- ``S_VALID``   (2): a response value was recorded, waiting to be acknowledged to the owner.

Three handshakes operate independently, each one cycle wide:

- *request*  : selects an active requesting port and a free slot, moving the slot to ``PENDING``;
- *response* : the downstream side fills in the value of a pending slot, moving it to ``VALID``;
- *ack*      : a filled slot is delivered to its original port and, when that port accepts it,
  returned to ``IDLE``.

Ports may leave at any time by clearing the corresponding ``present`` bit. The mask only affects
arbitration of requests that have not been accepted yet. Once a slot is published it keeps the
owner recorded at allocation time, so a completion can never be reported on another port's
acknowledgement path and the absent port's in-flight results simply wait until it comes back.
"""

from math import ceil, log2

from gateforge.dsl import _else, _elseif, _if, always, cond, const, namespace, reg, wire


S_IDLE = 0
S_PENDING = 1
S_VALID = 2


def bits_for(count: int) -> int:
    """Minimum number of bits encoding ``count`` distinct values, never below one."""
    return max(1, ceil(log2(max(2, count))))


def _is_power_of_two(value: int) -> bool:
    return value >= 1 and (value & (value - 1)) == 0


class SlotRouter:
    """Configurable slot table with independent request, response and acknowledgement paths."""

    slot_count: int
    port_count: int
    data_width: int
    slot_bits: int
    port_bits: int

    def __init__(self, slot_count: int = 4, port_count: int = 4, data_width: int = 8):
        assert _is_power_of_two(slot_count), "slot_count must be a power of two"
        assert _is_power_of_two(port_count), "port_count must be a power of two"
        assert data_width >= 1
        self.slot_count = slot_count
        self.port_count = port_count
        self.data_width = data_width
        self.slot_bits = bits_for(slot_count)
        self.port_bits = bits_for(port_count)
        self.slot_mask = slot_count - 1
        self.port_mask = port_count - 1

        with namespace("SlotRouter"):
            self.clk = wire("CLK")
            self.rst = wire("RST")

            # Per-port request side.
            self.present = [wire(f"PRESENT_{i}") for i in range(port_count)]
            self.req_valid = [wire(f"REQ_VALID_{i}") for i in range(port_count)]
            self.req_data = [wire(f"REQ_DATA_{i}", data_width) for i in range(port_count)]
            self.req_ready = [wire(f"REQ_READY_{i}") for i in range(port_count)]

            # Downstream response injection side, indexed by slot.
            self.resp_slot = wire("RESP_SLOT", self.slot_bits)
            self.resp_valid = wire("RESP_VALID")
            self.resp_data = wire("RESP_DATA", data_width)
            self.resp_ready = wire("RESP_READY")

            # Per-port acknowledgement side.
            self.ack_valid = [wire(f"ACK_VALID_{i}") for i in range(port_count)]
            self.ack_data = [wire(f"ACK_DATA_{i}", data_width) for i in range(port_count)]
            self.ack_status = [wire(f"ACK_STATUS_{i}", 2) for i in range(port_count)]
            self.ack_ready = [wire(f"ACK_READY_{i}") for i in range(port_count)]

            # Observable per-slot status: unallocated / pending / valid read back directly.
            self.slot_status = [wire(f"SLOT_STATUS_{i}", 2) for i in range(slot_count)]

            # Slot table storage.
            self.state = reg("STATE", 2).array(slot_count)
            self.owner = reg("OWNER", self.port_bits).array(slot_count)
            self.value = reg("VALUE", data_width).array(slot_count)

            self.req_port_ptr = reg("REQ_PORT_PTR", self.port_bits)
            self.req_slot_ptr = reg("REQ_SLOT_PTR", self.slot_bits)
            self.ack_ptr = reg("ACK_PTR", self.slot_bits)

    def __call__(self):
        self._build_request_path()
        self._build_response_path()
        self._build_ack_path()
        self._build_slot_updates()

    # Helpers -------------------------------------------------------------------------------------

    def _reduce_or(self, items):
        result = items[0]
        for item in items[1:]:
            result = result | item
        return result

    def _mux_data(self, select, sources):
        result = wire(self.data_width)
        expression = 0
        for index in range(len(sources) - 1, -1, -1):
            expression = cond(select == const(index, self.port_bits), sources[index], expression)
        result <<= expression
        return result

    def _wrap_slot(self, expression):
        return expression & self.slot_mask

    def _wrap_port(self, expression):
        return expression & self.port_mask

    def _slot_zero(self):
        return const(0, self.slot_bits)

    def _port_zero(self):
        return const(0, self.port_bits)

    def _state_const(self, value):
        return const(value, 2)

    # Request path --------------------------------------------------------------------------------

    def _build_request_path(self):
        # Round-robin scan over free slots, starting at the current slot pointer.
        free_flags = [wire() for _ in range(self.slot_count)]
        alloc_slot = wire(self.slot_bits)
        slot_avail = wire()
        for step in range(self.slot_count):
            slot = self._wrap_slot(self.req_slot_ptr + step)
            free_flags[step] <<= self.state[slot] == self._state_const(S_IDLE)
        slot_avail <<= self._reduce_or(free_flags)
        slot_select = self._slot_zero()
        for step in range(self.slot_count - 1, -1, -1):
            slot = self._wrap_slot(self.req_slot_ptr + step)
            slot_select = cond(free_flags[step], slot, slot_select)
        alloc_slot <<= slot_select

        # Round-robin scan over active requesting ports; absent ports are never selected.
        # Physical-port request flags (constant indices). The round-robin rotation is applied by
        # scanning physical ports in the order (pointer, pointer+1, ...) and picking the first
        # requesting one; each flag keeps its own present gating so an absent port never wins.
        request_flags = [self.present[port] & self.req_valid[port]
                         for port in range(self.port_count)]
        alloc_port = wire(self.port_bits)
        port_avail = wire()
        port_avail <<= self._reduce_or(request_flags)
        # Materialize the flags into an unpacked wire array so the rotated physical port number
        # reads its own present-gated flag through a constant-cost dynamic index (O(N), no decode).
        request_table = wire("REQUEST_FLAG", 1).array(self.port_count)
        for port in range(self.port_count):
            request_table[port] <<= request_flags[port]
        # Priority chain over scan positions; the dynamic index keeps present/valid attached to the
        # physical port reached after the rotation.
        port_select = self._port_zero()
        for step in range(self.port_count - 1, -1, -1):
            rotated_port = self._wrap_port(self.req_port_ptr + step)
            port_select = cond(request_table[rotated_port], rotated_port, port_select)
        alloc_port <<= port_select

        accept = wire()
        accept <<= slot_avail & port_avail
        for port in range(self.port_count):
            self.req_ready[port] <<= accept & (alloc_port == const(port, self.port_bits))

        self.alloc_slot = alloc_slot
        self.alloc_port = alloc_port
        self.accept = accept
        self.alloc_data = self._mux_data(alloc_port, self.req_data)

        with always(self.clk.posedge):
            with _if(self.rst):
                self.req_port_ptr <<= self._port_zero()
                self.req_slot_ptr <<= self._slot_zero()
            with _else():
                with _if(accept):
                    self.req_port_ptr <<= self._wrap_port(alloc_port + 1)
                    self.req_slot_ptr <<= self._wrap_slot(alloc_slot + 1)

    # Response injection path ---------------------------------------------------------------------

    def _build_response_path(self):
        # A response is accepted only for a slot that is actually waiting for one.
        slot_pending = wire()
        slot_pending <<= self.state[self.resp_slot] == self._state_const(S_PENDING)
        self.resp_ready <<= self.resp_valid & slot_pending

    # Acknowledgement path ------------------------------------------------------------------------

    def _build_ack_path(self):
        # Round-robin scan over slots carrying a value ready to be delivered.
        valid_flags = [wire() for _ in range(self.slot_count)]
        ack_slot = wire(self.slot_bits)
        ack_avail = wire()
        for step in range(self.slot_count):
            slot = self._wrap_slot(self.ack_ptr + step)
            valid_flags[step] <<= self.state[slot] == self._state_const(S_VALID)
        ack_avail <<= self._reduce_or(valid_flags)
        ack_select = self._slot_zero()
        for step in range(self.slot_count - 1, -1, -1):
            slot = self._wrap_slot(self.ack_ptr + step)
            ack_select = cond(valid_flags[step], slot, ack_select)
        ack_slot <<= ack_select

        ack_owner = wire(self.port_bits)
        ack_owner <<= self.owner[ack_slot]
        ack_value = wire(self.data_width)
        ack_value <<= self.value[ack_slot]

        # Only the recorded owner may consume this completion.
        owner_ready = wire()
        ready_terms = [
            self.ack_ready[port] & (ack_owner == const(port, self.port_bits))
            for port in range(self.port_count)]
        owner_ready <<= self._reduce_or(ready_terms)

        complete = wire()
        complete <<= ack_avail & owner_ready
        self.ack_slot = ack_slot
        self.complete = complete

        for port in range(self.port_count):
            selected = ack_avail & (ack_owner == const(port, self.port_bits))
            self.ack_valid[port] <<= selected
            self.ack_data[port] <<= cond(selected, ack_value, 0)
            # Non-selected ports read an explicit unallocated status rather than a fake success.
            self.ack_status[port] <<= cond(selected, const(S_VALID, 2), const(S_IDLE, 2))

        with always(self.clk.posedge):
            with _if(self.rst):
                self.ack_ptr <<= self._slot_zero()
            with _elseif(complete):
                self.ack_ptr <<= self._wrap_slot(ack_slot + 1)

    # Slot table updates --------------------------------------------------------------------------

    def _build_slot_updates(self):
        for slot in range(self.slot_count):
            do_alloc = wire()
            do_fill = wire()
            do_complete = wire()
            slot_const = const(slot, self.slot_bits)
            do_alloc <<= self.accept & (self.alloc_slot == slot_const)
            do_fill <<= self.resp_ready & (self.resp_slot == slot_const)
            do_complete <<= self.complete & (self.ack_slot == slot_const)

            with always(self.clk.posedge):
                with _if(self.rst):
                    self.state[slot] <<= const(S_IDLE, 2)
                with _elseif(do_complete):
                    self.state[slot] <<= const(S_IDLE, 2)
                with _elseif(do_fill):
                    self.state[slot] <<= const(S_VALID, 2)
                    self.value[slot] <<= self.resp_data
                with _elseif(do_alloc):
                    self.state[slot] <<= const(S_PENDING, 2)
                    self.owner[slot] <<= self.alloc_port
                    self.value[slot] <<= self.alloc_data

            self.slot_status[slot] <<= self.state[slot]


def SlotRouterModule(slot_count: int = 4, port_count: int = 4, data_width: int = 8):
    """Top-level module exposing all signals as flat Verilog ports."""
    router = SlotRouter(slot_count=slot_count, port_count=port_count, data_width=data_width)

    clk = wire("CLK").input.port
    rst = wire("RST").input.port
    router.clk <<= clk
    router.rst <<= rst

    for port in range(port_count):
        present = wire(f"PRESENT_{port}").input.port
        req_valid = wire(f"REQ_VALID_{port}").input.port
        req_data = wire(f"REQ_DATA_{port}", data_width).input.port
        req_ready = wire(f"REQ_READY_{port}").output.port
        ack_valid = wire(f"ACK_VALID_{port}").output.port
        ack_data = wire(f"ACK_DATA_{port}", data_width).output.port
        ack_status = wire(f"ACK_STATUS_{port}", 2).output.port
        ack_ready = wire(f"ACK_READY_{port}").input.port

        router.present[port] <<= present
        router.req_valid[port] <<= req_valid
        router.req_data[port] <<= req_data
        req_ready <<= router.req_ready[port]
        ack_valid <<= router.ack_valid[port]
        ack_data <<= router.ack_data[port]
        ack_status <<= router.ack_status[port]
        router.ack_ready[port] <<= ack_ready

    resp_slot = wire("RESP_SLOT", router.slot_bits).input.port
    resp_valid = wire("RESP_VALID").input.port
    resp_data = wire("RESP_DATA", data_width).input.port
    resp_ready = wire("RESP_READY").output.port
    router.resp_slot <<= resp_slot
    router.resp_valid <<= resp_valid
    router.resp_data <<= resp_data
    resp_ready <<= router.resp_ready

    for slot in range(slot_count):
        slot_status = wire(f"SLOT_STATUS_{slot}", 2).output.port
        slot_status <<= router.slot_status[slot]

    router()
    return router
