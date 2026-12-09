#
# This file is part of LiteSPI.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litespi.cscontrol import LiteSPICSControl


class _LiteSPICSControlDUT(Module):
    def __init__(self, cs_delay=4, n_cs=2):
        self.pads = pads = Record([
            ("cs_n", n_cs),
        ])
        self.cs = cs = Signal(n_cs)

        self.submodules.cs_control = LiteSPICSControl(
            pads        = pads,
            cs          = cs,
            cs_delay    = cs_delay,
            with_sdr_cs = False,
        )


class TestLiteSPICSControl(unittest.TestCase):
    def test_first_selection_stays_asserted(self):
        for cs, cs_n in [(0b01, 0b10), (0b10, 0b01)]:
            with self.subTest(cs=cs):
                dut = _LiteSPICSControlDUT()

                def generator():
                    yield dut.cs.eq(cs)
                    for _ in range(8):
                        yield
                        self.assertEqual((yield dut.pads.cs_n), cs_n)

                run_simulation(dut, generator())

    def test_different_selection_stays_asserted(self):
        for first_cs, second_cs, second_cs_n in [
            (0b01, 0b10, 0b01),
            (0b10, 0b01, 0b10),
        ]:
            with self.subTest(first_cs=first_cs, second_cs=second_cs):
                dut = _LiteSPICSControlDUT()

                def generator():
                    # Complete a transfer and start the inter-transfer delay.
                    yield dut.cs.eq(first_cs)
                    for _ in range(8):
                        yield
                    yield dut.cs.eq(0)
                    yield

                    # A different chip can be selected immediately and must remain selected.
                    yield dut.cs.eq(second_cs)
                    for _ in range(8):
                        yield
                        self.assertEqual((yield dut.pads.cs_n), second_cs_n)

                run_simulation(dut, generator())

    def test_same_selection_observes_delay(self):
        dut = _LiteSPICSControlDUT()

        def generator():
            yield dut.cs.eq(0b01)
            for _ in range(8):
                yield
            yield dut.cs.eq(0)
            yield

            yield dut.cs.eq(0b01)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b11)

            for _ in range(8):
                yield
            self.assertEqual((yield dut.pads.cs_n), 0b10)

    def test_overlapping_selection_waits_for_shared_line(self):
        for first_cs, second_cs, second_cs_n in [
            (0b001, 0b011, 0b100),
            (0b010, 0b110, 0b001),
        ]:
            with self.subTest(first_cs=first_cs, second_cs=second_cs):
                dut = _LiteSPICSControlDUT(n_cs=3)

                def generator():
                    yield dut.cs.eq(first_cs)
                    for _ in range(8):
                        yield
                    yield dut.cs.eq(0)
                    yield

                    # The group includes a line that still observes its CS-high delay. None of
                    # its members may assert before the shared line is ready.
                    yield dut.cs.eq(second_cs)
                    yield
                    self.assertEqual((yield dut.pads.cs_n), 0b111)
                    for _ in range(8):
                        yield
                    self.assertEqual((yield dut.pads.cs_n), second_cs_n)

                run_simulation(dut, generator())

    def test_different_selections_sharing_a_member_wait_together(self):
        dut = _LiteSPICSControlDUT(n_cs=3)

        def generator():
            # Complete a command on lines 0 and 1.
            yield dut.cs.eq(0b011)
            for _ in range(8):
                yield
            yield dut.cs.eq(0)
            yield

            # The next command shares line 1 with the previous one, so both its lines start
            # only once line 1 has observed its own delay.
            yield dut.cs.eq(0b110)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b111)
            for _ in range(8):
                yield
            self.assertEqual((yield dut.pads.cs_n), 0b001)

        run_simulation(dut, generator())

    def test_disjoint_selection_is_not_delayed(self):
        dut = _LiteSPICSControlDUT(n_cs=3)

        def generator():
            yield dut.cs.eq(0b001)
            for _ in range(8):
                yield
            yield dut.cs.eq(0)
            yield

            # Lines 1 and 2 were not used, so they do not inherit line 0's delay.
            yield dut.cs.eq(0b010)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b101)

            yield dut.cs.eq(0)
            yield
            yield dut.cs.eq(0b100)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b011)

        run_simulation(dut, generator())

    def test_withdrawn_group_does_not_restart_shared_delay(self):
        dut = _LiteSPICSControlDUT(n_cs=3)

        def generator():
            yield dut.cs.eq(0b001)
            for _ in range(8):
                yield
            yield dut.cs.eq(0)
            yield

            # Wait for a group that shares line 0, then withdraw it.
            yield dut.cs.eq(0b011)
            for _ in range(2):
                yield
                self.assertEqual((yield dut.pads.cs_n), 0b111)
            yield dut.cs.eq(0)
            for _ in range(2):
                yield
                self.assertEqual((yield dut.pads.cs_n), 0b111)

            # Line 0 keeps the deadline measured from its own release, it is not restarted by
            # the withdrawn group or by the later request.
            yield dut.cs.eq(0b001)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b111)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b110)

        run_simulation(dut, generator())

    def test_withdrawn_group_can_be_replaced_by_unused_line(self):
        dut = _LiteSPICSControlDUT(n_cs=3)

        def generator():
            yield dut.cs.eq(0b001)
            for _ in range(8):
                yield
            yield dut.cs.eq(0)
            yield

            yield dut.cs.eq(0b011)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b111)
            yield dut.cs.eq(0)
            yield

            # The replacement only selects an unused line and is accepted immediately.
            yield dut.cs.eq(0b100)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b011)

        run_simulation(dut, generator())

    def test_independent_command_does_not_extend_line_delay(self):
        dut = _LiteSPICSControlDUT(n_cs=3)

        def generator():
            yield dut.cs.eq(0b001)
            for _ in range(8):
                yield
            yield dut.cs.eq(0)
            yield

            # Keep line 1 selected well past line 0's delay.
            yield dut.cs.eq(0b010)
            for _ in range(13):
                yield
                self.assertEqual((yield dut.pads.cs_n), 0b101)
            yield dut.cs.eq(0)
            yield

            # Line 0 has been ready since before line 1 completed, so it is accepted at once.
            yield dut.cs.eq(0b001)
            yield
            self.assertEqual((yield dut.pads.cs_n), 0b110)

        run_simulation(dut, generator())
