import unittest

from amaranth import *
from amaranth.sim import Simulator
from amaranth.lib.fifo import SyncFIFOBuffered

from ..stream import StreamInterface
from ..test import GatewareTestCase, sync_test_case


class PeriodicBoundaryRecorder(Elaboratable):
    """Record periodic boundaries with explicit active-time ranges.

    The prescaler counter is the live divider state. ``slow_tick`` is the
    divided time flag, while ``boundary`` is the completed period event that
    creates a retained record. A zero phase counter after a configuration
    update therefore cannot be confused with a completed period: completion
    is only signalled by ``boundary`` and a queued record.

    Records have a fixed layout and are stored in a synchronous FIFO. Pausing
    freezes the active time base and counters; it neither changes record width
    nor inserts additional records. The FIFO head remains stable until the
    consumer asserts ``report_ready`` together with ``report_valid``.
    """

    def __init__(self, *, period=16, prescaler=1, value_width=8,
                 time_width=32, sequence_width=16, fifo_depth=8):
        if not isinstance(period, int) or period < 1:
            raise ValueError("period must be a positive integer")
        if not isinstance(prescaler, int) or prescaler < 1:
            raise ValueError("prescaler must be a positive integer")
        if not isinstance(value_width, int) or value_width < 1:
            raise ValueError("value_width must be a positive integer")
        if not isinstance(time_width, int) or time_width < 2:
            raise ValueError("time_width must be at least 2")
        if period >= (1 << time_width):
            raise ValueError("period does not fit in time_width")
        if prescaler >= (1 << time_width):
            raise ValueError("prescaler does not fit in time_width")
        if not isinstance(sequence_width, int) or sequence_width < 1:
            raise ValueError("sequence_width must be a positive integer")
        if not isinstance(fifo_depth, int) or fifo_depth < 2:
            raise ValueError("fifo_depth must be at least 2")

        self._default_period = period
        self._default_prescaler = prescaler
        self.value_width = value_width
        self.time_width = time_width
        self.sequence_width = sequence_width
        self.fifo_depth = fifo_depth

        self.sequence_shift = 0
        self.value_shift = self.sequence_shift + sequence_width
        self.start_shift = self.value_shift + value_width
        self.end_shift = self.start_shift + time_width
        self.record_width = self.end_shift + time_width

        self.reset_in = Signal()
        self.enable_in = Signal()
        self.pause_in = Signal()
        self.config_update = Signal()
        self.period_in = Signal(time_width, reset=period)
        self.prescaler_in = Signal(time_width, reset=prescaler)
        self.value_in = Signal(value_width)

        self.config_valid = Signal()
        self.paused_out = Signal()
        self.config_applied = Signal()
        self.slow_tick = Signal()
        self.boundary = Signal()
        self.overflow = Signal()

        self.prescaler_count = Signal(time_width)
        self.tick_count = Signal(time_width)
        self.time_count = Signal(time_width)
        self.interval_start = Signal(time_width)
        self.record_sequence = Signal(sequence_width)

        self.report_valid = Signal()
        self.report_data = Signal(self.record_width)
        self.report_record = Record([
            ("sequence", sequence_width),
            ("value", value_width),
            ("start_time", time_width),
            ("end_time", time_width),
        ])
        self.report = self.report_record
        self.report_level = Signal(range(fifo_depth + 1))
        self.report_empty = Signal()
        self.report_full = Signal()
        self.report_accepted = Signal()
        self.report_stream = StreamInterface(payload_width=self.record_width)
        self.stream = self.report_stream
        self.report_ready = self.report_stream.ready

        self.read = self.report_ready
        self.pop = self.report_ready
        self.valid = self.report_valid

    def elaborate(self, platform):
        m = Module()

        active_period = Signal(self.time_width, reset=self._default_period)
        active_prescaler = Signal(self.time_width,
                                  reset=self._default_prescaler)
        prescaler_count = Signal(self.time_width)
        tick_count = Signal(self.time_width)

        report_fifo = SyncFIFOBuffered(width=self.record_width,
                                       depth=self.fifo_depth)
        m.submodules.report_fifo = report_fifo

        prescaler_terminal = prescaler_count == (active_prescaler - 1)
        period_terminal = tick_count == (active_period - 1)
        can_run = self.enable_in & ~self.pause_in & self.config_valid
        slow_fire = can_run & prescaler_terminal & ~self.config_update
        boundary_fire = slow_fire & period_terminal
        record_end_time = (self.time_count + 1)[:self.time_width]
        record_packed = Cat(
            self.record_sequence,
            self.value_in,
            self.interval_start,
            record_end_time,
        )

        m.d.comb += [
            self.config_valid.eq((active_period != 0) &
                                 (active_prescaler != 0)),
            self.paused_out.eq(self.pause_in),
            self.prescaler_count.eq(prescaler_count),
            self.tick_count.eq(tick_count),
            report_fifo.w_data.eq(record_packed),
            report_fifo.w_en.eq(boundary_fire & report_fifo.w_rdy),
            report_fifo.r_en.eq(self.report_ready),
            self.report_valid.eq(report_fifo.r_rdy),
            self.report_data.eq(report_fifo.r_data),
            self.report_level.eq(report_fifo.level),
            self.report_empty.eq(~report_fifo.r_rdy),
            self.report_full.eq(~report_fifo.w_rdy),
            self.report_accepted.eq(report_fifo.r_rdy & self.report_ready),
            self.report_stream.valid.eq(self.report_valid),
            self.report_stream.payload.eq(self.report_data),
            self.report_stream.first.eq(self.report_valid),
            self.report_stream.last.eq(self.report_valid),
            self.report_record.sequence.eq(
                report_fifo.r_data[self.sequence_shift:
                                   self.sequence_shift + self.sequence_width]),
            self.report_record.value.eq(
                report_fifo.r_data[self.value_shift:
                                   self.value_shift + self.value_width]),
            self.report_record.start_time.eq(
                report_fifo.r_data[self.start_shift:
                                   self.start_shift + self.time_width]),
            self.report_record.end_time.eq(
                report_fifo.r_data[self.end_shift:
                                   self.end_shift + self.time_width]),
        ]

        m.d.sync += [
            self.slow_tick.eq(0),
            self.boundary.eq(0),
            self.config_applied.eq(0),
        ]

        with m.If(self.reset_in):
            m.d.sync += [
                active_period.eq(self._default_period),
                active_prescaler.eq(self._default_prescaler),
                prescaler_count.eq(0),
                tick_count.eq(0),
                self.time_count.eq(0),
                self.interval_start.eq(0),
                self.record_sequence.eq(0),
                self.overflow.eq(0),
            ]
        with m.Elif(self.config_update):
            m.d.sync += [
                active_period.eq(self.period_in),
                active_prescaler.eq(self.prescaler_in),
                prescaler_count.eq(0),
                tick_count.eq(0),
                self.interval_start.eq(self.time_count),
                self.config_applied.eq(1),
            ]
        with m.Elif(can_run):
            m.d.sync += self.time_count.eq(self.time_count + 1)
            m.d.sync += [
                self.slow_tick.eq(slow_fire),
                self.boundary.eq(boundary_fire),
            ]

            with m.If(slow_fire):
                m.d.sync += prescaler_count.eq(0)
                with m.If(boundary_fire):
                    m.d.sync += [
                        tick_count.eq(0),
                        self.record_sequence.eq(self.record_sequence + 1),
                        self.interval_start.eq(record_end_time),
                    ]
                    with m.If(~report_fifo.w_rdy):
                        m.d.sync += self.overflow.eq(1)
                with m.Else():
                    m.d.sync += tick_count.eq(tick_count + 1)
            with m.Else():
                m.d.sync += prescaler_count.eq(prescaler_count + 1)

        return m


TimedEventRecorder = PeriodicBoundaryRecorder
BoundaryReportRecorder = PeriodicBoundaryRecorder


class PeriodicBoundaryRecorderTest(GatewareTestCase):
    FRAGMENT_UNDER_TEST = PeriodicBoundaryRecorder
    FRAGMENT_ARGUMENTS = {
        "period": 4,
        "prescaler": 1,
        "value_width": 8,
        "time_width": 16,
        "sequence_width": 8,
        "fifo_depth": 4,
    }

    @sync_test_case
    def test_exact_boundary_and_distinct_records(self):
        dut = self.dut

        yield dut.value_in.eq(0x11)
        yield dut.enable_in.eq(1)
        yield

        yield from self.wait_until(dut.boundary, timeout=20)
        first_boundary_cycle = (yield dut.time_count)
        self.assertEqual(first_boundary_cycle, 4)
        self.assertEqual((yield dut.boundary), 1)

        yield from self.wait_until(dut.report_valid, timeout=10)
        self.assertEqual((yield dut.report_record.value), 0x11)
        self.assertEqual((yield dut.report_record.sequence), 0)
        self.assertEqual((yield dut.report_record.start_time), 0)
        self.assertEqual((yield dut.report_record.end_time), 4)

        yield dut.report_ready.eq(1)
        yield
        yield dut.report_ready.eq(0)

        yield dut.value_in.eq(0x11)
        yield from self.wait_until(dut.boundary, timeout=20)
        yield from self.wait_until(dut.report_valid, timeout=10)
        self.assertEqual((yield dut.report_record.value), 0x11)
        self.assertEqual((yield dut.report_record.sequence), 1)
        self.assertEqual((yield dut.report_record.start_time), 4)
        self.assertEqual((yield dut.report_record.end_time), 8)

    @sync_test_case
    def test_configuration_zero_is_not_an_expiry(self):
        dut = self.dut

        yield dut.enable_in.eq(1)
        yield dut.period_in.eq(0)
        yield dut.config_update.eq(1)
        yield
        yield dut.config_update.eq(0)

        yield from self.advance_cycles(8)
        self.assertEqual((yield dut.config_valid), 0)
        self.assertEqual((yield dut.boundary), 0)
        self.assertEqual((yield dut.report_valid), 0)

        yield dut.period_in.eq(2)
        yield dut.config_update.eq(1)
        yield
        yield dut.config_update.eq(0)

        yield from self.wait_until(dut.boundary, timeout=10)
        self.assertEqual((yield dut.boundary), 1)

    @sync_test_case
    def test_pause_freezes_time_and_holds_report(self):
        dut = self.dut

        yield dut.value_in.eq(0x22)
        yield dut.enable_in.eq(1)
        yield from self.wait_until(dut.boundary, timeout=20)
        yield from self.wait_until(dut.report_valid, timeout=10)

        yield dut.report_ready.eq(0)
        yield dut.pause_in.eq(1)
        yield
        frozen_time = (yield dut.time_count)
        frozen_data = (yield dut.report_data)
        yield from self.advance_cycles(10)

        self.assertEqual((yield dut.time_count), frozen_time)
        self.assertEqual((yield dut.report_data), frozen_data)
        self.assertEqual((yield dut.report_valid), 1)
        self.assertEqual((yield dut.report_level), 1)

        yield dut.pause_in.eq(0)
        yield dut.report_ready.eq(1)
        yield
        yield dut.report_ready.eq(0)
        yield
        self.assertEqual((yield dut.report_empty), 1)

    @sync_test_case
    def test_two_prescaler_configurations_keep_cycle_accuracy(self):
        dut = self.dut

        for prescaler in (2, 3):
            yield dut.reset_in.eq(1)
            yield
            yield dut.reset_in.eq(0)
            yield dut.prescaler_in.eq(prescaler)
            yield dut.period_in.eq(2)
            yield dut.config_update.eq(1)
            yield
            yield dut.config_update.eq(0)
            yield dut.enable_in.eq(1)

            yield from self.wait_until(dut.boundary, timeout=30)
            self.assertEqual((yield dut.time_count), 2 * prescaler)
            self.assertEqual((yield dut.boundary), 1)
            yield dut.enable_in.eq(0)
            yield dut.report_ready.eq(1)
            yield
            yield dut.report_ready.eq(0)


class PeriodicBoundaryRecorderCycleTest(unittest.TestCase):
    def test_same_cycle_pause_update_and_accepted_report(self):
        dut = PeriodicBoundaryRecorder(period=4, prescaler=1,
                                       value_width=8, time_width=16,
                                       sequence_width=8, fifo_depth=4)
        sim = Simulator(dut)
        sim.add_clock(1e-8)

        async def testbench(ctx):
            ctx.set(dut.reset_in, 1)
            await ctx.tick()
            ctx.set(dut.reset_in, 0)
            ctx.set(dut.period_in, 4)
            ctx.set(dut.prescaler_in, 1)
            ctx.set(dut.value_in, 0x3A)
            ctx.set(dut.enable_in, 1)

            for _ in range(3):
                await ctx.tick()
            self.assertEqual(ctx.get(dut.time_count), 3)
            self.assertEqual(ctx.get(dut.boundary), 0)

            ctx.set(dut.pause_in, 1)
            ctx.set(dut.period_in, 2)
            ctx.set(dut.config_update, 1)
            await ctx.tick()

            self.assertEqual(ctx.get(dut.config_applied), 1)
            self.assertEqual(ctx.get(dut.pause_in), 1)
            self.assertEqual(ctx.get(dut.tick_count), 0)
            self.assertEqual(ctx.get(dut.prescaler_count), 0)
            self.assertEqual(ctx.get(dut.time_count), 3)
            self.assertEqual(ctx.get(dut.boundary), 0)

            ctx.set(dut.config_update, 0)
            frozen_time = ctx.get(dut.time_count)
            for _ in range(4):
                await ctx.tick()
            self.assertEqual(ctx.get(dut.time_count), frozen_time)
            self.assertEqual(ctx.get(dut.boundary), 0)

            ctx.set(dut.pause_in, 0)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.time_count), frozen_time + 1)
            self.assertEqual(ctx.get(dut.boundary), 0)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.time_count), frozen_time + 2)
            self.assertEqual(ctx.get(dut.boundary), 1)
            ctx.set(dut.enable_in, 0)

            while not ctx.get(dut.report_valid):
                await ctx.tick()
            self.assertEqual(ctx.get(dut.report_record.sequence), 0)
            self.assertEqual(ctx.get(dut.report_record.value), 0x3A)
            self.assertEqual(ctx.get(dut.report_record.start_time), frozen_time)
            self.assertEqual(ctx.get(dut.report_record.end_time),
                             frozen_time + 2)

            held_data = ctx.get(dut.report_data)
            for _ in range(3):
                await ctx.tick()
            self.assertEqual(ctx.get(dut.report_data), held_data)
            self.assertEqual(ctx.get(dut.report_valid), 1)

            ctx.set(dut.report_ready, 1)
            await ctx.tick()
            ctx.set(dut.report_ready, 0)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.report_empty), 1)

        sim.add_testbench(testbench)
        sim.run()

    def test_back_to_back_equal_values_keep_separate_ranges(self):
        record_count = 6
        dut = PeriodicBoundaryRecorder(period=1, prescaler=1,
                                       value_width=8, time_width=16,
                                       sequence_width=8, fifo_depth=8)
        sim = Simulator(dut)
        sim.add_clock(1e-8)

        async def testbench(ctx):
            ctx.set(dut.reset_in, 1)
            await ctx.tick()
            ctx.set(dut.reset_in, 0)
            ctx.set(dut.value_in, 0x5A)
            ctx.set(dut.enable_in, 1)

            for _ in range(record_count):
                await ctx.tick()
            ctx.set(dut.enable_in, 0)

            collected = []
            for expected_sequence in range(record_count):
                while not ctx.get(dut.report_valid):
                    await ctx.tick()
                self.assertEqual(ctx.get(dut.stream.valid), 1)
                self.assertEqual(ctx.get(dut.stream.payload),
                                 ctx.get(dut.report_data))
                collected.append((
                    ctx.get(dut.report_record.sequence),
                    ctx.get(dut.report_record.value),
                    ctx.get(dut.report_record.start_time),
                    ctx.get(dut.report_record.end_time),
                ))
                ctx.set(dut.stream.ready, 1)
                await ctx.tick()
                ctx.set(dut.stream.ready, 0)
                await ctx.tick()

            self.assertEqual([item[0] for item in collected],
                             list(range(record_count)))
            self.assertTrue(all(item[1] == 0x5A for item in collected))
            self.assertEqual([(item[2], item[3]) for item in collected],
                             [(cycle, cycle + 1) for cycle in range(record_count)])
            self.assertEqual(ctx.get(dut.report_empty), 1)

        sim.add_testbench(testbench)
        sim.run()
