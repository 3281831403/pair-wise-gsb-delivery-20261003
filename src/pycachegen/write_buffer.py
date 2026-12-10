from amaranth import Array, Module, Mux, Signal, unsigned
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

from .interfaces import MemoryBusSignature, MemoryRequestLayout
from .utils import one_hot_encode


def _incr(signal, modulo):
    if modulo == 2 ** len(signal):
        return signal + 1
    else:
        return Mux(signal == modulo - 1, 0, signal + 1)


class WriteBuffer(wiring.Component):
    def __init__(self, *, signature: MemoryBusSignature, depth: int):
        """A write buffer with configurable depth.

        Writes to the same address will be merged. Reads that can be fulfilled
        by the data in the buffer will be answered in 1 cycle. Reads with
        addresses for which there are no writes in the buffer will have priority
        over writes from the buffer. Reads for which there is a write with partial
        write strobe will be delayed.

        Args:
            signature (MemoryBusSignature): The signature of the memory bus.
            depth (int): The number of write requests that can be buffered.
        """
        self.mem_signature = signature
        self.depth = depth
        self.request_layout = MemoryRequestLayout(signature)
        self.width = self.request_layout.size
        self.byte_size = signature.data_width // signature.bytes_per_word
        super().__init__({"fe": In(signature), "be": Out(signature)})

    def elaborate(self, platform):
        m = Module()

        level = Signal(range(self.depth + 1))
        write_ptr = Signal(range(self.depth))
        read_ptr = Signal(range(self.depth))

        storage = Array([Signal(self.request_layout, name=f"storage[{i}]") for i in range(self.depth)])

        # A bit per storage entry that tells whether the FE address is
        # currently buffered in that entry. Only valid entries are considered.
        addr_match_vec = Signal(unsigned(self.depth))
        for idx, el in enumerate(storage):
            m.d.comb += addr_match_vec[idx].eq(
                (el.address == self.fe.address)
                & (
                    (level == self.depth)
                    | Mux(
                        read_ptr <= write_ptr,
                        (idx >= read_ptr) & (idx < write_ptr),
                        (idx >= read_ptr) | (idx < write_ptr),
                    )
                )
            )
        addr_match_any = Signal()
        m.d.comb += addr_match_any.eq(addr_match_vec.any())
        addr_match_idx = Signal(range(self.depth))
        m.d.comb += addr_match_idx.eq(one_hot_encode(m, addr_match_vec))

        # Data returned by the backend is buffered so that it stays stable if
        # the FE needs a few cycles to pick it up.
        read_data_buffer = Signal(unsigned(self.mem_signature.data_width))
        read_data_valid_buffer = Signal()
        # Whether we're awaiting the response to a read request from the BE.
        outstanding_be_read_response = Signal()

        with m.If(self.be.read_data_valid):
            m.d.sync += [
                outstanding_be_read_response.eq(0),
                read_data_buffer.eq(self.be.read_data),
                read_data_valid_buffer.eq(1),
            ]

        with m.If(outstanding_be_read_response):
            m.d.comb += [
                self.fe.read_data.eq(self.be.read_data),
                self.fe.read_data_valid.eq(self.be.read_data_valid),
            ]
        with m.Else():
            m.d.comb += [
                self.fe.read_data.eq(read_data_buffer),
                self.fe.read_data_valid.eq(read_data_valid_buffer),
            ]

        # Flush handling. The buffer itself must be empty before a flush may
        # reach the backend. Otherwise data could still be left behind after
        # the flush completed.
        flush_active = Signal()
        flush_requested = Signal()
        flush_done = Signal()
        with m.If(self.fe.flush & ~flush_active):
            m.d.sync += [
                flush_active.eq(1),
                flush_requested.eq(0),
                flush_done.eq(0),
            ]
        with m.If(flush_active):
            with m.If((level == 0) & ~outstanding_be_read_response):
                with m.If(flush_done | self.be.flush_done):
                    m.d.sync += [
                        flush_active.eq(0),
                        flush_requested.eq(0),
                        flush_done.eq(1),
                    ]
                with m.Elif(~flush_requested):
                    m.d.comb += self.be.flush.eq(1)
                    with m.If(self.be.port_ready):
                        m.d.sync += flush_requested.eq(1)
        with m.Elif(self.fe.request_valid):
            # A new data request supersedes an older flush completion.
            m.d.sync += flush_done.eq(0)
        m.d.comb += self.fe.flush_done.eq(
            flush_done
            | (
                self.be.flush_done
                & (level == 0)
                & ~outstanding_be_read_response
                & ~flush_active
            )
        )

        fe_read = self.fe.request_valid & ~self.fe.write_strobe.any()
        fe_write = self.fe.request_valid & self.fe.write_strobe.any()
        fifo_read = Signal()
        fifo_write = Signal()

        with m.If(~outstanding_be_read_response | self.be.read_data_valid):
            # Accept new requests when we're not awaiting a response from the BE.
            with m.If(fe_read & ~addr_match_any & ~flush_active):
                # Send FE read request directly to BE, the requested address is not in the FIFO
                m.d.comb += [
                    self.be.address.eq(self.fe.address),
                    self.be.write_strobe.eq(0),
                    self.be.request_valid.eq(1),
                    self.fe.port_ready.eq(self.be.port_ready),
                ]
                with m.If(self.be.port_ready):
                    m.d.sync += [
                        outstanding_be_read_response.eq(1),
                        read_data_valid_buffer.eq(0),
                    ]
            with m.Else():
                with m.If(level > 0):
                    # Send buffered request to BE. This request may only be
                    # removed from the buffer when the BE actually accepts it.
                    req = storage[read_ptr]
                    m.d.comb += [
                        self.be.address.eq(req.address),
                        self.be.write_strobe.eq(req.write_strobe),
                        self.be.write_data.eq(req.write_data),
                        self.be.request_valid.eq(1),
                        fifo_read.eq(self.be.port_ready),
                    ]

                with m.If(
                    fe_read
                    & addr_match_any
                    & storage[addr_match_idx].write_strobe.all()
                    & ~flush_active
                ):
                    # The read can be answered by the buffer because the
                    # addressed buffered write covers the complete word.
                    # Partial writes have to leave the buffer first.
                    m.d.comb += self.fe.port_ready.eq(1)
                    m.d.sync += [
                        read_data_buffer.eq(storage[addr_match_idx].write_data),
                        read_data_valid_buffer.eq(1),
                    ]
                with m.Elif(self.fe.request_valid & ~flush_active):
                    # Any new request invalidates the previously buffered
                    # read response. The FE has acknowledged that response by
                    # issuing a new request.
                    m.d.sync += read_data_valid_buffer.eq(0)

                    with m.If(fe_write):
                        # A matching entry that is currently being presented
                        # to the BE must not be modified. Doing so would
                        # change the request while the BE has not accepted it
                        # yet. If the head is accepted in this cycle, the new
                        # write can instead use the freed slot.
                        head_is_matching = addr_match_any & (addr_match_idx == read_ptr)
                        with m.If(addr_match_any & (~head_is_matching | fifo_read)):
                            # Merge into an entry that is not visible on the
                            # BE interface (or into a head that is accepted
                            # this cycle but must not be modified). If the
                            # matching entry is the accepted head, insert a
                            # fresh entry instead.
                            with m.If(~head_is_matching):
                                fifo_req = storage[addr_match_idx]
                                m.d.sync += fifo_req.write_strobe.eq(
                                    fifo_req.write_strobe | self.fe.write_strobe
                                )
                                for idx, new_strobe_bit in enumerate(self.fe.write_strobe):
                                    new_byte = self.fe.write_data.word_select(idx, self.byte_size)
                                    data_byte_in_fifo = fifo_req.write_data.word_select(idx, self.byte_size)
                                    with m.If(new_strobe_bit):
                                        m.d.sync += data_byte_in_fifo.eq(new_byte)
                                m.d.comb += self.fe.port_ready.eq(1)
                            with m.Else():
                                m.d.comb += [self.fe.port_ready.eq(1), fifo_write.eq(1)]
                                m.d.sync += [
                                    storage[write_ptr].address.eq(self.fe.address),
                                    storage[write_ptr].write_data.eq(self.fe.write_data),
                                    storage[write_ptr].write_strobe.eq(self.fe.write_strobe),
                                ]
                        with m.Elif(~addr_match_any & ((level != self.depth) | fifo_read)):
                            # Write to an address that is not already in the
                            # buffer and the buffer is not full (or a slot is
                            # freed in this cycle).
                            m.d.comb += [self.fe.port_ready.eq(1), fifo_write.eq(1)]
                            m.d.sync += [
                                storage[write_ptr].address.eq(self.fe.address),
                                storage[write_ptr].write_data.eq(self.fe.write_data),
                                storage[write_ptr].write_strobe.eq(self.fe.write_strobe),
                            ]

            # Update pointers based on the actual handshakes.
            with m.If(fifo_write):
                m.d.sync += write_ptr.eq(_incr(write_ptr, self.depth))
            with m.If(fifo_read):
                m.d.sync += read_ptr.eq(_incr(read_ptr, self.depth))

            with m.If(fifo_write & ~fifo_read):
                m.d.sync += level.eq(level + 1)
            with m.If(~fifo_write & fifo_read):
                m.d.sync += level.eq(level - 1)

        return m
