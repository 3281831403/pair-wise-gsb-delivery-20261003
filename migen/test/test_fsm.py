import unittest
from itertools import count

from migen import *
from migen.genlib.fsm import FSM, FSMError

from migen.test.support import SimCase


class FSMCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.ctrl   = Signal()
            self.data   = Signal()
            self.status = Signal(8)

            self.submodules.dut = FSM()
            self.dut.act("IDLE",
                If(self.ctrl,
                    NextState("START")
                )
            )
            self.dut.act("START",
                If(self.data,
                    NextState("SET-STATUS-LOW")
                ).Else(
                    NextState("SET-STATUS")
                )
            )
            self.dut.act("SET-STATUS",
                NextValue(self.status, 0xaa),
                NextState("IDLE")
            )
            self.dut.act("SET-STATUS-LOW",
                NextValue(self.status[:4], 0xb),
                NextState("IDLE")
            )

    def assertState(self, fsm, state):
        self.assertEqual(fsm.decoding[(yield fsm.state)], state)

    def test_next_state(self):
        def gen():
            yield from self.assertState(self.tb.dut, "IDLE")
            yield
            yield from self.assertState(self.tb.dut, "IDLE")
            yield self.tb.ctrl.eq(1)
            yield
            yield from self.assertState(self.tb.dut, "IDLE")
            yield self.tb.ctrl.eq(0)
            yield
            yield from self.assertState(self.tb.dut, "START")
            yield
            yield from self.assertState(self.tb.dut, "SET-STATUS")
            yield self.tb.ctrl.eq(1)
            yield
            yield from self.assertState(self.tb.dut, "IDLE")
            yield self.tb.ctrl.eq(0)
            yield self.tb.data.eq(1)
            yield
            yield from self.assertState(self.tb.dut, "START")
            yield self.tb.data.eq(0)
            yield
            yield from self.assertState(self.tb.dut, "SET-STATUS-LOW")
        self.run_with(gen())

    def test_next_value(self):
        def gen():
            self.assertEqual((yield self.tb.status), 0x00)
            yield self.tb.ctrl.eq(1)
            yield
            yield self.tb.ctrl.eq(0)
            yield
            yield
            yield from self.assertState(self.tb.dut, "SET-STATUS")
            yield self.tb.ctrl.eq(1)
            yield
            self.assertEqual((yield self.tb.status), 0xaa)
            yield self.tb.ctrl.eq(0)
            yield self.tb.data.eq(1)
            yield
            yield self.tb.data.eq(0)
            yield
            yield from self.assertState(self.tb.dut, "SET-STATUS-LOW")
            yield
            self.assertEqual((yield self.tb.status), 0xab)
        self.run_with(gen())


class ZeroWaitEntryBench(Module):
    """Three routes into the same WORK state:

    * a direct transition,
    * a shallow zero-wait entry ``A`` (alias),
    * a nested zero-wait entry ``B`` going through ``A``.
    """
    def __init__(self):
        self.go_work = Signal()
        self.go_a = Signal()
        self.go_b = Signal()

        self.submodules.dut = FSM(reset_state="IDLE")
        self.dut.act("IDLE",
            If(self.go_work, NextState("WORK")).
            Elif(self.go_a, NextState("A")).
            Elif(self.go_b, NextState("B")).
            Else(NextState("IDLE"))
        )
        self.dut.act("WORK", NextState("IDLE"))
        self.dut.delayed_enter("A", "WORK", 0)
        self.dut.delayed_enter("B", "A", 0)

        self.enter_work = self.dut.before_entering("WORK")
        self.enter_a = self.dut.entering("A")
        self.enter_b = self.dut.entering("B")


class ZeroWaitEntryCase(SimCase, unittest.TestCase):
    TestBench = ZeroWaitEntryBench

    def assertState(self, fsm, state):
        self.assertEqual(fsm.decoding[(yield fsm.state)], state)

    def test_aliases_are_not_physical_states(self):
        # Only IDLE and WORK are synthesized; the zero-wait entries add no
        # physical state, and therefore no extra state flip-flops.
        self.run_with(iter(()))
        self.assertEqual(set(self.tb.dut.actions), {"IDLE", "WORK"})
        self.assertEqual(len(self.tb.dut.state), 1)

    def test_nested_alias_resolves(self):
        def gen():
            yield from self.assertState(self.tb.dut, "IDLE")
            # nested entry B -> A -> WORK reaches WORK in a single cycle
            yield self.tb.go_b.eq(1)
            yield
            yield self.tb.go_b.eq(0)
            yield
            yield from self.assertState(self.tb.dut, "WORK")
        self.run_with(gen())

    def test_routes_are_distinguishable(self):
        pulses = []

        def sample():
            pulses.append((
                (yield self.tb.enter_work),
                (yield self.tb.enter_a),
                (yield self.tb.enter_b),
            ))

        def gen():
            # direct route: physical WORK pulse only
            yield self.tb.go_work.eq(1)
            yield
            yield from sample()
            yield self.tb.go_work.eq(0)
            yield

            # shallow zero-wait entry A: A pulses, B does not
            yield self.tb.go_a.eq(1)
            yield
            yield from sample()
            yield self.tb.go_a.eq(0)
            yield

            # nested zero-wait entry B: both B and its route A resolve in the
            # same cycle and WORK is reached on that same cycle
            yield self.tb.go_b.eq(1)
            yield
            yield from sample()
            yield self.tb.go_b.eq(0)
            yield

        self.run_with(gen())
        self.assertEqual(pulses, [
            (1, 0, 0),  # direct
            (1, 1, 0),  # shallow entry A
            (1, 0, 1),  # nested entry B: only B pulses, A is not referenced
        ])


class WaitAndAliasBench(Module):
    """A zero-wait entry and a real (one-cycle) wait placed next to each other."""
    def __init__(self):
        self.go_fast = Signal()
        self.go_slow = Signal()

        self.submodules.dut = FSM(reset_state="IDLE")
        self.dut.act("IDLE",
            If(self.go_fast, NextState("FAST")).
            Elif(self.go_slow, NextState("SLOW0")).
            Else(NextState("IDLE"))
        )
        self.dut.act("WORK", NextState("IDLE"))
        self.dut.delayed_enter("FAST", "WORK", 0)
        self.dut.delayed_enter("SLOW0", "WORK", 1)

        self.enter_fast = self.dut.entering("FAST")
        self.enter_work = self.dut.before_entering("WORK")


class WaitAndAliasCase(SimCase, unittest.TestCase):
    TestBench = WaitAndAliasBench

    def test_state_usage(self):
        self.run_with(iter(()))
        # IDLE, WORK and the real wait state SLOW0; FAST adds no state.
        self.assertEqual(set(self.tb.dut.actions), {"IDLE", "WORK", "SLOW0"})
        self.assertEqual(len(self.tb.dut.state), 2)

    def test_distinct_events_and_arrival(self):
        log = []

        def sample(tag):
            log.append((tag, (yield self.tb.enter_fast),
                        (yield self.tb.enter_work)))

        def gen():
            # fast route reaches WORK after one clock edge
            yield self.tb.go_fast.eq(1)
            yield
            yield from sample("fast")
            yield self.tb.go_fast.eq(0)
            yield
            # slow route spends a full cycle in SLOW0 before reaching WORK
            yield self.tb.go_slow.eq(1)
            yield
            yield from sample("slow0")
            yield self.tb.go_slow.eq(0)
            yield
            yield from sample("slow1")
            yield
            yield

        self.run_with(gen())
        self.assertEqual(log[0], ("fast", 1, 1))
        # entering the real wait state produces no alias pulse
        self.assertEqual(log[1], ("slow0", 0, 0))
        # WORK is entered one full cycle later than the fast route
        self.assertEqual(log[2], ("slow1", 0, 1))


class ReentryBench(Module):
    def __init__(self):
        self.strobe = Signal()

        self.submodules.dut = FSM(reset_state="IDLE")
        self.dut.act("IDLE", If(self.strobe, NextState("S")))
        self.dut.act("S",
            If(self.strobe, NextState("S")).Else(NextState("IDLE")))

        self.before_entering = self.dut.before_entering("S")
        self.before_leaving = self.dut.before_leaving("S")


class ReentryCase(SimCase, unittest.TestCase):
    TestBench = ReentryBench

    def test_withdraw_and_reentry(self):
        log = []

        def gen():
            yield
            # strobe withdrawn before the clock edge: stay in IDLE, no event
            yield self.tb.strobe.eq(1)
            yield self.tb.strobe.eq(0)
            log.append((yield self.tb.before_entering))
            yield
            # IDLE -> S: entering pulse
            yield self.tb.strobe.eq(1)
            yield
            log.append((yield self.tb.before_entering))
            # S -> S re-entry: neither entering nor leaving
            yield
            log.append(((yield self.tb.before_entering),
                        (yield self.tb.before_leaving)))
            # S -> IDLE: leaving pulse
            yield self.tb.strobe.eq(0)
            yield
            log.append((yield self.tb.before_leaving))

        self.run_with(gen())
        self.assertEqual(log[0], 0)
        self.assertEqual(log[1], 1)
        self.assertEqual(log[2], (0, 0))
        self.assertEqual(log[3], 1)


class FSMValidationCase(unittest.TestCase):
    def _convert(self, fsm):
        from migen.fhdl import verilog
        return verilog.convert(fsm)

    def test_dangling_alias(self):
        fsm = FSM(reset_state="S0")
        fsm.act("S0", NextState("X"))
        fsm.delayed_enter("X", "GHOST", 0)
        with self.assertRaises(FSMError):
            self._convert(fsm)

    def test_alias_cycle(self):
        fsm = FSM(reset_state="S0")
        fsm.act("S0", NextState("X"))
        fsm.delayed_enter("X", "Y", 0)
        fsm.delayed_enter("Y", "X", 0)
        with self.assertRaises(FSMError):
            self._convert(fsm)

    def test_unknown_target(self):
        fsm = FSM(reset_state="S0")
        fsm.act("S0", NextState("NOPE"))
        with self.assertRaises(FSMError):
            self._convert(fsm)

    def test_alias_cannot_be_reset_state(self):
        fsm = FSM(reset_state="R")
        fsm.act("S0")
        fsm.delayed_enter("R", "S0", 0)
        with self.assertRaises(FSMError):
            self._convert(fsm)

    def test_physical_state_signal_on_alias_rejected(self):
        fsm = FSM(reset_state="S0")
        fsm.act("S0")
        fsm.delayed_enter("A", "S0", 0)
        with self.assertRaises(FSMError):
            fsm.before_entering("A")

    def test_alias_name_colliding_with_state(self):
        fsm = FSM(reset_state="S0")
        fsm.act("S0", NextState("X"))
        fsm.act("X", NextState("S0"))
        fsm.delayed_enter("X", "S0", 0)
        with self.assertRaises(FSMError):
            self._convert(fsm)

    def test_observation_of_undeclared_entry(self):
        fsm = FSM(reset_state="S0")
        fsm.act("S0", NextState("S1"))
        fsm.act("S1", NextState("S0"))
        fsm.entering("UNDECLARED")
        with self.assertRaises(FSMError):
            self._convert(fsm)
