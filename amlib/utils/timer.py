from amaranth       import *
from amaranth.build import Platform
from ..test       import GatewareTestCase, sync_test_case

class Timer(Elaboratable):
    STATE_IDLE    = 0
    STATE_RUNNING = 1
    STATE_DONE    = 2

    STATUS_EMPTY   = 0
    STATUS_RUNNING = 1
    STATUS_DONE    = 2
    STATUS_PENDING = 3

    def __init__(self, *, width=32, load=None, reload=None, allow_restart=True):
        self._width = width
        self._allow_restart = allow_restart
        self.load_in     = Signal(width, name="load")   if load   is None else load
        self.reload_in   = Signal(width, name="reload") if reload is None else reload
        self.counter_out = Signal(width)
        self.start       = Signal()
        self.done        = Signal()

        self.clear_in             = Signal(name="clear")
        self.fsm_state            = Signal(2, name="fsm_state")
        self.status_out           = Signal(3, name="status")
        self.busy                 = Signal(name="busy")
        self.running              = Signal(name="running")
        self.idle                 = Signal(name="idle")
        self.restart_pending      = Signal(name="restart_pending")
        self.pending_period       = Signal(width, name="pending_period")
        self.pending_generation   = Signal(width, name="pending_generation")
        self.current_period       = Signal(width, name="current_period")
        self.generation_out      = Signal(width, name="generation")
        self.done_generation_out  = Signal(width, name="done_generation")
        self.done_latched         = Signal(name="done_latched")
        self.start_accepted       = Signal(name="start_accepted")
        self.round_started        = Signal(name="round_started")
        self.period_valid         = Signal(name="period_valid")
        self.request_full         = Signal(name="request_full")
        self.request_rejected     = Signal(name="request_rejected")

        self.load              = self.load_in
        self.reload            = self.reload_in
        self.counter           = self.counter_out
        self.clear             = self.clear_in
        self.active            = self.busy
        self.done_flag         = self.done_latched
        self.done_pending      = self.done_latched

        self.ack               = self.clear_in
        self.done_ack          = self.clear_in
        self.clear_done        = self.clear_in
        self.start_in          = self.start
        self.restart           = self.start
        self.restart_in        = self.start
        self.state_out         = self.fsm_state
        self.state             = self.fsm_state
        self.status            = self.status_out
        self.pending           = self.restart_pending
        self.start_pending     = self.restart_pending
        self.request_pending   = self.restart_pending
        self.next_period       = self.pending_period
        self.pending_period_out = self.pending_period
        self.generation        = self.generation_out
        self.round_id          = self.generation_out
        self.epoch             = self.generation_out
        self.done_id           = self.done_generation_out
        self.expired           = self.done_latched
        self.latched_done      = self.done_latched
        self.accepted          = self.start_accepted
        self.start_ack         = self.start_accepted
        self.remaining         = self.counter_out
        self.period_out        = self.current_period

    def elaborate(self, platform: Platform) -> Module:
        m = Module()

        counter           = self.counter_out
        state             = self.fsm_state
        pending           = self.restart_pending
        start_previous    = Signal(name="start_previous")
        start_rise        = self.start & ~start_previous
        restart_enabled   = Const(1 if self._allow_restart else 0)
        period            = Mux(self.load_in > 0, self.load_in, self.reload_in)
        period_positive   = period > 0
        terminal_count    = (state == self.STATE_RUNNING) & (counter == 1)

        idle_start        = (state == self.STATE_IDLE) & self.start & (counter > 0)
        capture_pending   = (state == self.STATE_RUNNING) & start_rise & period_positive & \
                            ~pending & restart_enabled
        pending_launch    = (state == self.STATE_DONE) & pending & restart_enabled
        done_immediate    = (state == self.STATE_DONE) & ~pending & start_rise & \
                            period_positive & restart_enabled
        periodic_launch   = (state == self.STATE_DONE) & (self.reload_in > 0) & \
                            ~pending_launch & ~done_immediate

        accept_event = idle_start | capture_pending | done_immediate
        launch_event = idle_start | pending_launch | done_immediate | periodic_launch

        m.d.sync += start_previous.eq(self.start)

        m.d.comb += self.done.eq(state == self.STATE_DONE)
        m.d.comb += [
            self.busy.eq(state == self.STATE_RUNNING),
            self.running.eq(state == self.STATE_RUNNING),
            self.idle.eq(state == self.STATE_IDLE),
            self.period_valid.eq(period_positive),
            self.request_full.eq(pending),
            self.request_rejected.eq(
                (state == self.STATE_RUNNING) & start_rise & period_positive &
                pending & restart_enabled
            ),
            self.status_out.eq(Mux(
                pending, self.STATUS_PENDING,
                Mux(state == self.STATE_DONE, self.STATUS_DONE,
                    Mux(state == self.STATE_RUNNING, self.STATUS_RUNNING,
                        self.STATUS_EMPTY))
            )),
        ]
        m.d.sync += [
            self.start_accepted.eq(accept_event),
            self.round_started.eq(launch_event),
        ]

        m.d.sync += self.done_latched.eq(Mux(
            terminal_count, 1,
            Mux(self.clear_in, 0, self.done_latched)
        ))
        m.d.sync += self.done_generation_out.eq(
            Mux(terminal_count, self.generation_out, self.done_generation_out)
        )

        next_pending = Mux(
            pending_launch, 0,
            Mux(capture_pending, 1, pending)
        )
        m.d.sync += pending.eq(next_pending)
        with m.If(capture_pending):
            m.d.sync += [
                self.pending_period.eq(period),
                self.pending_generation.eq(self.generation_out + 1),
            ]

        with m.Switch(state):
            with m.Case(self.STATE_IDLE):
                with m.If(idle_start):
                    m.d.sync += [
                        counter.eq(counter - 1),
                        state.eq(self.STATE_RUNNING),
                        self.generation_out.eq(self.generation_out + 1),
                        self.current_period.eq(period),
                    ]
                with m.Else():
                    m.d.sync += [
                        counter.eq(period),
                        self.current_period.eq(period),
                    ]

            with m.Case(self.STATE_RUNNING):
                with m.If(counter == 1):
                    m.d.sync += [
                        counter.eq(0),
                        state.eq(self.STATE_DONE),
                    ]
                with m.Elif(counter == 0):
                    m.d.sync += [
                        counter.eq(0),
                        state.eq(self.STATE_DONE),
                    ]
                with m.Else():
                    m.d.sync += counter.eq(counter - 1)

            with m.Case(self.STATE_DONE):
                with m.If(pending_launch):
                    m.d.sync += [
                        counter.eq(self.pending_period - 1),
                        state.eq(self.STATE_RUNNING),
                        self.generation_out.eq(self.pending_generation),
                        self.current_period.eq(self.pending_period),
                    ]
                with m.Elif(done_immediate):
                    m.d.sync += [
                        counter.eq(period - 1),
                        state.eq(self.STATE_RUNNING),
                        self.generation_out.eq(self.generation_out + 1),
                        self.current_period.eq(period),
                    ]
                with m.Elif(self.reload_in > 0):
                    m.d.sync += [
                        counter.eq(self.reload_in - 1),
                        state.eq(self.STATE_RUNNING),
                        self.generation_out.eq(self.generation_out + 1),
                        self.current_period.eq(self.reload_in),
                    ]
                with m.Elif(restart_enabled):
                    m.d.sync += state.eq(self.STATE_IDLE)

        return m

class TimerTest(GatewareTestCase):
    FRAGMENT_UNDER_TEST = Timer
    FRAGMENT_ARGUMENTS = {'width': 32}

    @sync_test_case
    def test_oneshot(self):
        dut = self.dut
        yield

        # load initial value
        yield dut.load_in.eq(10)
        yield
        yield from self.shouldBeLow(dut.done)
        yield from self.shouldBeZero(dut.counter_out)

        # start timer
        yield dut.load_in.eq(0)
        yield from self.pulse(dut.start, step_after=True)
        self.assertEqual((yield dut.counter_out), 9)
        yield from self.shouldBeLow(dut.done)

        yield from self.advance_cycles(8)
        self.assertEqual((yield dut.counter_out), 1)
        yield from self.shouldBeLow(dut.done)

        # counter is zero, transition to DONE
        yield
        yield from self.shouldBeHigh(dut.done)
        yield from self.shouldBeZero(dut.counter_out)

        for _ in range(5):
            yield
            yield from self.shouldBeLow(dut.done)
            yield from self.shouldBeZero(dut.counter_out)

        yield from self.shouldBeZero(dut.counter_out)

    @sync_test_case
    def test_periodic(self):
        dut = self.dut
        yield

        # load initial value
        yield dut.reload_in.eq(3)
        yield
        yield from self.shouldBeLow(dut.done)
        yield from self.shouldBeZero(dut.counter_out)

        yield
        yield

        # start timer
        yield dut.load_in.eq(0)
        yield from self.pulse(dut.start, step_after=True)
        self.assertEqual((yield dut.counter_out), 2)
        yield from self.shouldBeLow(dut.done)

        yield from self.advance_cycles(1)
        self.assertEqual((yield dut.counter_out), 1)
        yield from self.shouldBeLow(dut.done)

        # counter is zero, transition to DONE
        yield
        yield from self.shouldBeHigh(dut.done)
        yield from self.shouldBeZero(dut.counter_out)

        for _ in range(4):
            for _ in range(2):
                yield
                yield from self.shouldBeLow(dut.done)
                yield from self.shouldBeNonZero(dut.counter_out)

            yield
            yield from self.shouldBeZero(dut.counter_out)
            yield from self.shouldBeHigh(dut.done)


class TimerRestartIdentityTest(GatewareTestCase):
    FRAGMENT_UNDER_TEST = Timer
    FRAGMENT_ARGUMENTS = {'width': 8}
    PERIOD = 5

    @sync_test_case
    def test_near_end_restart_keeps_old_and_new_identities(self):
        dut = self.dut
        yield

        self.assertEqual((yield dut.counter_out), 0)
        self.assertEqual((yield dut.fsm_state), Timer.STATE_IDLE)
        self.assertEqual((yield dut.status_out), Timer.STATUS_EMPTY)

        yield dut.load_in.eq(0)
        yield dut.reload_in.eq(self.PERIOD)
        for _ in range(4):
            if ((yield dut.counter_out) == self.PERIOD and
                    (yield dut.fsm_state) == Timer.STATE_IDLE):
                break
            yield
        self.assertEqual((yield dut.counter_out), self.PERIOD)

        yield from self.pulse(dut.start, step_after=True)
        self.assertEqual((yield dut.counter_out), self.PERIOD - 1)

        for _ in range(self.PERIOD + 2):
            if ((yield dut.fsm_state) == Timer.STATE_RUNNING and
                    (yield dut.counter_out) == 2):
                break
            yield
        else:
            raise AssertionError("timer did not reach its terminal count")
        self.assertEqual((yield dut.done), 0)

        # The period data is intentionally unchanged; only the start control
        # changes near the end of the original countdown.
        yield from self.pulse(dut.start, step_after=True)

        self.assertEqual((yield dut.fsm_state), Timer.STATE_DONE)
        self.assertEqual((yield dut.counter_out), 0)
        self.assertEqual((yield dut.done), 1)
        self.assertEqual((yield dut.restart_pending), 1)
        self.assertEqual((yield dut.pending_period), self.PERIOD)
        self.assertEqual((yield dut.pending_generation), 2)
        self.assertEqual((yield dut.generation_out), 1)
        self.assertEqual((yield dut.done_generation_out), 1)
        self.assertEqual((yield dut.done_latched), 1)
        self.assertEqual((yield dut.start_accepted), 1)
        self.assertEqual((yield dut.status_out), Timer.STATUS_PENDING)

        yield
        self.assertEqual((yield dut.fsm_state), Timer.STATE_RUNNING)
        self.assertEqual((yield dut.counter_out), self.PERIOD - 1)
        self.assertEqual((yield dut.generation_out), 2)
        self.assertEqual((yield dut.restart_pending), 0)
        self.assertEqual((yield dut.round_started), 1)
        self.assertEqual((yield dut.done), 0)
        self.assertEqual((yield dut.done_generation_out), 1)
        self.assertEqual((yield dut.done_latched), 1)

        yield from self.wait_until(dut.done, timeout=self.PERIOD + 2)
        self.assertEqual((yield dut.fsm_state), Timer.STATE_DONE)
        self.assertEqual((yield dut.counter_out), 0)
        self.assertEqual((yield dut.done), 1)
        self.assertEqual((yield dut.done_generation_out), 2)
        self.assertEqual((yield dut.done_latched), 1)

        yield from self.pulse(dut.clear_in, step_after=True)
        self.assertEqual((yield dut.done_latched), 0)
        self.assertEqual((yield dut.done_generation_out), 2)


class TimerNoRestartTest(GatewareTestCase):
    FRAGMENT_UNDER_TEST = Timer
    FRAGMENT_ARGUMENTS = {'width': 8, 'load': 4, 'reload': 0, 'allow_restart': False}

    @sync_test_case
    def test_completed_output_remains_observable(self):
        dut = self.dut
        yield

        self.assertEqual((yield dut.counter_out), 4)
        yield from self.pulse(dut.start, step_after=True)
        self.assertEqual((yield dut.counter_out), 3)

        yield from self.advance_cycles(2)
        self.assertEqual((yield dut.counter_out), 1)
        self.assertEqual((yield dut.done), 0)

        yield
        self.assertEqual((yield dut.fsm_state), Timer.STATE_DONE)
        self.assertEqual((yield dut.counter_out), 0)
        self.assertEqual((yield dut.done), 1)
        self.assertEqual((yield dut.generation_out), 1)
        self.assertEqual((yield dut.done_generation_out), 1)
        self.assertEqual((yield dut.done_latched), 1)

        yield from self.pulse(dut.start, step_after=True)
        for _ in range(3):
            yield
            self.assertEqual((yield dut.fsm_state), Timer.STATE_DONE)
            self.assertEqual((yield dut.counter_out), 0)
            self.assertEqual((yield dut.done), 1)
            self.assertEqual((yield dut.restart_pending), 0)
            self.assertEqual((yield dut.generation_out), 1)
            self.assertEqual((yield dut.done_latched), 1)

class TimerConstReloadTest(GatewareTestCase):
    FRAGMENT_UNDER_TEST = Timer
    FRAGMENT_ARGUMENTS = {'width': 32, 'load': 10, 'reload': 0}

    @sync_test_case
    def test_oneshot(self):
        dut = self.dut
        # load initial value
        yield
        yield from self.shouldBeLow(dut.done)
        self.assertEqual((yield dut.counter_out), 10)

        # start timer
        yield from self.pulse(dut.start, step_after=True)
        self.assertEqual((yield dut.counter_out), 9)
        yield from self.shouldBeLow(dut.done)

        yield from self.advance_cycles(8)
        self.assertEqual((yield dut.counter_out), 1)
        yield from self.shouldBeLow(dut.done)

        # counter is zero, transition to DONE
        yield
        yield from self.shouldBeHigh(dut.done)
        yield from self.shouldBeZero(dut.counter_out)

        yield
        yield from self.shouldBeZero(dut.counter_out)

        for _ in range(5):
            yield
            yield from self.shouldBeLow(dut.done)
            self.assertEqual((yield dut.counter_out), 10)

class TimerConstLoadTest(GatewareTestCase):
    FRAGMENT_UNDER_TEST = Timer
    FRAGMENT_ARGUMENTS = {'width': 32, 'load': 5}

    @sync_test_case
    def test_periodic(self):
        dut = self.dut
        yield
        # constant load is automatic
        self.assertEqual((yield dut.counter_out), 5)

        # load initial value
        yield dut.reload_in.eq(3)
        yield
        yield from self.shouldBeLow(dut.done)
        self.assertEqual((yield dut.counter_out), 5)
        yield
        yield

        # start timer
        yield from self.pulse(dut.start, step_after=True)
        self.assertEqual((yield dut.counter_out), 4)
        yield from self.shouldBeLow(dut.done)

        yield from self.advance_cycles(3)
        self.assertEqual((yield dut.counter_out), 1)
        yield from self.shouldBeLow(dut.done)

        # counter is zero, transition to DONE
        yield
        yield from self.shouldBeHigh(dut.done)
        yield from self.shouldBeZero(dut.counter_out)

        for _ in range(4):
            for _ in range(2):
                yield
                yield from self.shouldBeLow(dut.done)
                yield from self.shouldBeNonZero(dut.counter_out)

            yield
            yield from self.shouldBeZero(dut.counter_out)
            yield from self.shouldBeHigh(dut.done)
