#
# This file is part of LiteSDCard.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from litex.gen import LiteXModule
from litex.soc.interconnect.csr import CSR, CSRField, CSRStatus, CSRStorage

from litesdcard.common import (
    SDCARD_STREAM_STATUS_CRCERROR,
    SDCARD_STREAM_STATUS_OK,
    SDCARD_STREAM_STATUS_TIMEOUT,
)

READ_DIAGNOSTIC_CAPACITY = 4
READ_DIAG_STATUS_NONE    = 0b111


class ReadDiagnosticRecord:
    def __init__(self, sequence, start_cycle=0, block_length=0):
        self.sequence             = sequence
        self.start_cycle          = start_cycle
        self.block_length         = block_length
        self.end_cycle            = None
        self.total_cycles         = 0
        self.card_wait_cycles     = 0
        self.downstream_wait_cycles = 0
        self.data                 = bytearray()
        self.tail_index           = None
        self.tail_data            = None
        self.status               = READ_DIAG_STATUS_NONE
        self.status_valid         = False
        self.complete             = False
        self.crc_error            = False
        self.timeout              = False
        self.aborted              = False

    def add_data(self, data):
        self.data.append(data & 0xff)
        self.tail_index = len(self.data) - 1
        self.tail_data  = data & 0xff

    def finish(self, end_cycle=None, status=SDCARD_STREAM_STATUS_OK, status_valid=True,
               crc_error=False, timeout=False, aborted=False):
        if end_cycle is not None:
            self.end_cycle    = end_cycle
            self.total_cycles = max(0, end_cycle - self.start_cycle)
        self.status         = status
        self.status_valid   = status_valid
        self.crc_error      = crc_error or (status == SDCARD_STREAM_STATUS_CRCERROR)
        self.timeout        = timeout or (status == SDCARD_STREAM_STATUS_TIMEOUT)
        self.aborted        = aborted
        self.complete       = status_valid and not aborted
        return self

    def as_dict(self):
        return {
            "sequence":                self.sequence,
            "start_cycle":             self.start_cycle,
            "end_cycle":               self.end_cycle,
            "total_cycles":            self.total_cycles,
            "card_wait_cycles":        self.card_wait_cycles,
            "downstream_wait_cycles":  self.downstream_wait_cycles,
            "block_length":            self.block_length,
            "accepted_bytes":          len(self.data),
            "tail_index":              self.tail_index,
            "tail_data":               self.tail_data,
            "status":                  self.status,
            "status_valid":            self.status_valid,
            "complete":                self.complete,
            "crc_error":               self.crc_error,
            "timeout":                 self.timeout,
            "aborted":                 self.aborted,
            "data":                    list(self.data),
        }


class ReadReplay:
    def __init__(self, capacity=READ_DIAGNOSTIC_CAPACITY, record_content=True):
        self.capacity       = capacity
        self.record_content = record_content
        self.records        = []
        self.current        = None
        self._sequence      = 0

    def __len__(self):
        return len(self.records)

    def __getitem__(self, index):
        return self.records[index]

    @property
    def full(self):
        return len(self.records) >= self.capacity

    @property
    def latest(self):
        return self.records[-1] if self.records else None

    def begin(self, start_cycle=0, block_length=0, sequence=None):
        if sequence is None:
            self._sequence += 1
            sequence = self._sequence
        else:
            self._sequence = max(self._sequence, sequence)
        self.current = ReadDiagnosticRecord(sequence, start_cycle, block_length)
        if not self.record_content:
            self.current.data = None
        return self.current

    def add_data(self, data):
        if self.current is not None and self.record_content:
            self.current.add_data(data)

    def finish(self, end_cycle=None, status=SDCARD_STREAM_STATUS_OK, status_valid=True,
               crc_error=False, timeout=False, aborted=False):
        record = self.current
        if record is None:
            return None
        record.finish(end_cycle, status, status_valid, crc_error, timeout, aborted)
        self.records.append(record)
        if len(self.records) > self.capacity:
            del self.records[:len(self.records) - self.capacity]
        self.current = None
        return record

    def clear(self):
        self.records = []
        self.current = None
        self._sequence = 0

    def summary(self):
        records = list(self.records)
        return {
            "capacity":               self.capacity,
            "count":                  len(records),
            "full":                   len(records) == self.capacity,
            "complete":               sum(record.complete for record in records),
            "successful":             sum(
                record.complete and record.status == SDCARD_STREAM_STATUS_OK and not record.crc_error
                for record in records),
            "crc_error":              sum(record.crc_error for record in records),
            "timeout":                sum(record.timeout for record in records),
            "missing_status":         sum(not record.status_valid for record in records),
            "card_wait_cycles":       sum(record.card_wait_cycles for record in records),
            "downstream_wait_cycles": sum(record.downstream_wait_cycles for record in records),
            "accepted_bytes":         sum(len(record.data or ()) for record in records),
            "records":                [record.as_dict() for record in records],
        }


ReadDiagnosticReplay = ReadReplay


class ReadDiagnosticMonitor(LiteXModule):
    def __init__(self, datar=None, capacity=READ_DIAGNOSTIC_CAPACITY):
        self.capacity = capacity

        self.enable   = Signal(reset=1)
        self.clear    = Signal()
        self.selected = Signal(2)

        self.active                  = Signal()
        self.full                    = Signal()
        self.empty                   = Signal()
        self.count                   = Signal(3)
        self.write_pointer           = Signal(2)
        self.completed               = Signal(32)
        self.current_sequence        = Signal(32)
        self.total_cycles            = Signal(32)
        self.card_wait_cycles        = Signal(32)
        self.downstream_wait_cycles  = Signal(32)
        self.accepted_bytes          = Signal(16)
        self.tail_index              = Signal(16)
        self.tail_data               = Signal(8)
        self.last_sequence           = Signal(32)
        self.last_status             = Signal(3, reset=READ_DIAG_STATUS_NONE)
        self.last_status_valid       = Signal()
        self.last_timeout            = Signal()
        self.last_crc_error          = Signal()
        self.last_missing_status      = Signal()
        self.card_waiting            = Signal()
        self.downstream_blocked       = Signal()

        self.slot_valid            = Array(Signal() for _ in range(capacity))
        self.slot_sequence          = Array(Signal(32) for _ in range(capacity))
        self.slot_total            = Array(Signal(32) for _ in range(capacity))
        self.slot_card_wait         = Array(Signal(32) for _ in range(capacity))
        self.slot_downstream_wait   = Array(Signal(32) for _ in range(capacity))
        self.slot_accepted          = Array(Signal(16) for _ in range(capacity))
        self.slot_tail_index       = Array(Signal(16) for _ in range(capacity))
        self.slot_tail_data        = Array(Signal(8) for _ in range(capacity))
        self.slot_status            = Array(Signal(3, reset=READ_DIAG_STATUS_NONE) for _ in range(capacity))
        self.slot_status_valid      = Array(Signal() for _ in range(capacity))
        self.slot_crc_error        = Array(Signal() for _ in range(capacity))
        self.slot_timeout           = Array(Signal() for _ in range(capacity))
        self.slot_aborted           = Array(Signal() for _ in range(capacity))

        self.slot_selected_valid           = Signal()
        self.slot_selected_sequence         = Signal(32)
        self.slot_selected_total            = Signal(32)
        self.slot_selected_card_wait        = Signal(32)
        self.slot_selected_downstream_wait = Signal(32)
        self.slot_selected_accepted        = Signal(16)
        self.slot_selected_tail_index       = Signal(16)
        self.slot_selected_tail_data        = Signal(8)
        self.slot_selected_status          = Signal(3, reset=READ_DIAG_STATUS_NONE)
        self.slot_selected_status_valid    = Signal()
        self.slot_selected_crc_error       = Signal()
        self.slot_selected_timeout        = Signal()
        self.slot_selected_aborted         = Signal()

        cycle        = Signal(32)
        start_cycle  = Signal(32)
        sequence_next = Signal(32, reset=1)

        self.comb += [
            self.full.eq(self.count == capacity),
            self.empty.eq(self.count == 0),
            self.slot_selected_valid.eq(self.slot_valid[self.selected]),
            self.slot_selected_sequence.eq(self.slot_sequence[self.selected]),
            self.slot_selected_total.eq(self.slot_total[self.selected]),
            self.slot_selected_card_wait.eq(self.slot_card_wait[self.selected]),
            self.slot_selected_downstream_wait.eq(self.slot_downstream_wait[self.selected]),
            self.slot_selected_accepted.eq(self.slot_accepted[self.selected]),
            self.slot_selected_tail_index.eq(self.slot_tail_index[self.selected]),
            self.slot_selected_tail_data.eq(self.slot_tail_data[self.selected]),
            self.slot_selected_status.eq(self.slot_status[self.selected]),
            self.slot_selected_status_valid.eq(self.slot_status_valid[self.selected]),
            self.slot_selected_crc_error.eq(self.slot_crc_error[self.selected]),
            self.slot_selected_timeout.eq(self.slot_timeout[self.selected]),
            self.slot_selected_aborted.eq(self.slot_aborted[self.selected]),
        ]

        if datar is not None:
            wait_state    = datar.fsm.ongoing("WAIT")
            data_state    = datar.fsm.ongoing("DATA")
            timeout_state = datar.fsm.ongoing("TIMEOUT")
            idle_state    = datar.fsm.ongoing("IDLE")

            start = idle_state & datar.sink.valid & datar.pads_out.ready

            data_stall    = data_state & datar.source.valid & ~datar.source.ready
            status_stall  = timeout_state & datar.source.valid & ~datar.source.ready
            downstream    = data_stall | status_stall

            data_handshake = data_state & datar.source.valid & datar.source.ready
            card_wait = wait_state | (
                data_state & ~data_stall & ~data_handshake
            )

            payload_accept = data_handshake & ~datar.source.drop
            frame_accept   = data_handshake & datar.source.last
            timeout_accept = timeout_state & datar.source.valid & datar.source.ready
            terminal       = frame_accept | timeout_accept
            abort          = datar.abort
            status         = datar.source.status

            self.comb += [
                self.card_waiting.eq(self.enable & card_wait),
                self.downstream_blocked.eq(self.enable & downstream),
            ]

            clear_stmts = [
                self.active.eq(0),
                self.count.eq(0),
                self.write_pointer.eq(0),
                self.completed.eq(0),
                sequence_next.eq(1),
                self.current_sequence.eq(0),
                self.total_cycles.eq(0),
                self.card_wait_cycles.eq(0),
                self.downstream_wait_cycles.eq(0),
                self.accepted_bytes.eq(0),
                self.tail_index.eq(0),
                self.tail_data.eq(0),
                self.last_sequence.eq(0),
                self.last_status.eq(READ_DIAG_STATUS_NONE),
                self.last_status_valid.eq(0),
                self.last_timeout.eq(0),
                self.last_crc_error.eq(0),
                self.last_missing_status.eq(0),
            ]
            for index in range(capacity):
                clear_stmts += [
                    self.slot_valid[index].eq(0),
                    self.slot_sequence[index].eq(0),
                    self.slot_total[index].eq(0),
                    self.slot_card_wait[index].eq(0),
                    self.slot_downstream_wait[index].eq(0),
                    self.slot_accepted[index].eq(0),
                    self.slot_tail_index[index].eq(0),
                    self.slot_tail_data[index].eq(0),
                    self.slot_status[index].eq(READ_DIAG_STATUS_NONE),
                    self.slot_status_valid[index].eq(0),
                    self.slot_crc_error[index].eq(0),
                    self.slot_timeout[index].eq(0),
                    self.slot_aborted[index].eq(0),
                ]

            write_slot = [
                self.slot_valid[self.write_pointer].eq(1),
                self.slot_sequence[self.write_pointer].eq(self.current_sequence),
                self.slot_total[self.write_pointer].eq(self.total_cycles),
                self.slot_card_wait[self.write_pointer].eq(self.card_wait_cycles),
                self.slot_downstream_wait[self.write_pointer].eq(self.downstream_wait_cycles),
                self.slot_accepted[self.write_pointer].eq(self.accepted_bytes),
                self.slot_tail_index[self.write_pointer].eq(self.tail_index),
                self.slot_tail_data[self.write_pointer].eq(self.tail_data),
                self.slot_status[self.write_pointer].eq(Mux(terminal, status, READ_DIAG_STATUS_NONE)),
                self.slot_status_valid[self.write_pointer].eq(terminal),
                self.slot_crc_error[self.write_pointer].eq(
                    terminal & (status == SDCARD_STREAM_STATUS_CRCERROR)),
                self.slot_timeout[self.write_pointer].eq(
                    terminal & (status == SDCARD_STREAM_STATUS_TIMEOUT)),
                self.slot_aborted[self.write_pointer].eq(~terminal),
                self.write_pointer.eq(self.write_pointer + 1),
                self.count.eq(Mux(self.count == capacity, capacity, self.count + 1)),
                self.completed.eq(self.completed + 1),
                sequence_next.eq(sequence_next + 1),
                self.last_sequence.eq(self.current_sequence),
                self.last_status.eq(Mux(terminal, status, READ_DIAG_STATUS_NONE)),
                self.last_status_valid.eq(terminal),
                self.last_timeout.eq(terminal & (status == SDCARD_STREAM_STATUS_TIMEOUT)),
                self.last_crc_error.eq(terminal & (status == SDCARD_STREAM_STATUS_CRCERROR)),
                self.last_missing_status.eq(~terminal),
                self.active.eq(0),
            ]

            self.sync += cycle.eq(cycle + 1)
            self.sync += If(self.clear, *clear_stmts).Elif(
                self.enable & start & ~self.active,
                self.active.eq(1),
                self.current_sequence.eq(sequence_next),
                start_cycle.eq(cycle),
                self.total_cycles.eq(0),
                self.card_wait_cycles.eq(0),
                self.downstream_wait_cycles.eq(0),
                self.accepted_bytes.eq(0),
                self.tail_index.eq(0),
                self.tail_data.eq(0),
            ).Elif(self.active,
                If(terminal | (abort & ~terminal), *write_slot).Else(
                    self.total_cycles.eq(self.total_cycles + 1),
                    If(card_wait,
                        self.card_wait_cycles.eq(self.card_wait_cycles + 1)),
                    If(downstream,
                        self.downstream_wait_cycles.eq(self.downstream_wait_cycles + 1)),
                    If(payload_accept,
                        self.tail_index.eq(self.accepted_bytes),
                        self.tail_data.eq(datar.source.data),
                        self.accepted_bytes.eq(self.accepted_bytes + 1)),
                )
            )


class ReadDiagnostics(LiteXModule):
    def __init__(self, monitor=None, datar=None, capacity=READ_DIAGNOSTIC_CAPACITY):
        if monitor is None:
            self.monitor = ReadDiagnosticMonitor(datar, capacity)
        else:
            object.__setattr__(self, "monitor", monitor)

        self.control = CSRStorage(fields=[
            CSRField("enable", size=1, offset=0, reset=1,
                     description="Enable passive read timing and tail recording."),
            CSRField("select", size=2, offset=4, reset=0,
                     description="Select one of the four retained diagnostic records."),
        ], description="Read diagnostic control: enable recording and select a record slot.")

        self.clear = CSR(1, name="clear")
        self.clear.description = "Write 1 to clear the four diagnostic records and counters."

        self.status = CSRStatus(fields=[
            CSRField("active", size=1, offset=0,
                     description="A read record is currently being accumulated."),
            CSRField("last_valid", size=1, offset=1,
                     description="The latest finished record received a valid terminal status."),
            CSRField("full", size=1, offset=2,
                     description="All four diagnostic record slots are occupied."),
            CSRField("empty", size=1, offset=3,
                     description="No diagnostic record is retained."),
            CSRField("count", size=3, offset=4,
                     description="Number of retained records (0 to 4)."),
            CSRField("enable", size=1, offset=7,
                     description="Passive recording is enabled."),
            CSRField("last_timeout", size=1, offset=8,
                     description="The latest record ended with a card read timeout."),
            CSRField("last_crc_error", size=1, offset=9,
                     description="The latest record reported a CRC error."),
            CSRField("last_missing_status", size=1, offset=10,
                     description="The latest record ended without a valid status segment."),
            CSRField("card_waiting", size=1, offset=11,
                     description="The live read is waiting for valid card input."),
            CSRField("downstream_blocked", size=1, offset=12,
                     description="The live read data is blocked by the downstream consumer."),
        ], description="Live read diagnostic status and four-slot recorder state.")

        self.record_sequence = CSRStatus(32, description="Sequence number of the selected record.")
        self.record_total = CSRStatus(32, description="Total cycles accumulated for the selected record.")
        self.record_card_wait = CSRStatus(32,
            description="Cycles spent waiting for valid input from the card in the selected record.")
        self.record_downstream_wait = CSRStatus(32,
            description="Cycles the selected record was blocked by a non-ready downstream consumer.")
        self.record_accepted = CSRStatus(16,
            description="Number of accepted non-CRC payload bytes in the selected record.")
        self.record_tail = CSRStatus(fields=[
            CSRField("index", size=16, offset=0,
                     description="Index of the last accepted payload byte in the selected record."),
            CSRField("data", size=8, offset=16,
                     description="Value of the last accepted payload byte in the selected record."),
        ], description="Confirmed real payload tail of the selected record.")
        self.record_status = CSRStatus(fields=[
            CSRField("valid", size=1, offset=0,
                     description="The selected record has its own valid terminal status."),
            CSRField("status", size=3, offset=1, values=[
                ("0b000", "ok"),
                ("0b001", "timeout"),
                ("0b101", "crc_error"),
                ("0b111", "missing_status"),
            ], description="Terminal stream status captured for the selected record."),
            CSRField("crc_error", size=1, offset=4,
                     description="The selected record has a CRC error."),
            CSRField("timeout", size=1, offset=5,
                     description="The selected record is a card timeout."),
            CSRField("missing_status", size=1, offset=6,
                     description="The selected record did not receive a valid status."),
            CSRField("aborted", size=1, offset=7,
                     description="The selected record was aborted before its terminal status."),
        ], description="Terminal status and check state of the selected record.")

        self.comb += [
            monitor.enable.eq(self.control.fields.enable),
            monitor.selected.eq(self.control.fields.select),
            monitor.clear.eq(self.clear.wr_stb),

            self.status.fields.active.eq(monitor.active),
            self.status.fields.last_valid.eq(monitor.last_status_valid),
            self.status.fields.full.eq(monitor.full),
            self.status.fields.empty.eq(monitor.empty),
            self.status.fields.count.eq(monitor.count),
            self.status.fields.enable.eq(monitor.enable),
            self.status.fields.last_timeout.eq(monitor.last_timeout),
            self.status.fields.last_crc_error.eq(monitor.last_crc_error),
            self.status.fields.last_missing_status.eq(monitor.last_missing_status),
            self.status.fields.card_waiting.eq(monitor.card_waiting),
            self.status.fields.downstream_blocked.eq(monitor.downstream_blocked),

            self.record_sequence.status.eq(monitor.slot_selected_sequence),
            self.record_total.status.eq(monitor.slot_selected_total),
            self.record_card_wait.status.eq(monitor.slot_selected_card_wait),
            self.record_downstream_wait.status.eq(monitor.slot_selected_downstream_wait),
            self.record_accepted.status.eq(monitor.slot_selected_accepted),
            self.record_tail.fields.index.eq(monitor.slot_selected_tail_index),
            self.record_tail.fields.data.eq(monitor.slot_selected_tail_data),
            self.record_status.fields.valid.eq(monitor.slot_selected_status_valid),
            self.record_status.fields.status.eq(monitor.slot_selected_status),
            self.record_status.fields.crc_error.eq(monitor.slot_selected_crc_error),
            self.record_status.fields.timeout.eq(monitor.slot_selected_timeout),
            self.record_status.fields.missing_status.eq(monitor.slot_selected_aborted & ~monitor.slot_selected_status_valid),
            self.record_status.fields.aborted.eq(monitor.slot_selected_aborted),
        ]
