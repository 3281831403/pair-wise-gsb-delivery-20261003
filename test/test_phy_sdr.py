#
# This file is part of LiteSPI.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *
from migen.fhdl.specials import Instance
from migen.sim import run_simulation

from litespi.clkgen import LiteSPIClkGen
from litespi.phy.generic_sdr import LiteSPISDRPHYCore
from litespi.phy.lattice import LiteSPIECP5USRMCLK


class _SPIPads:
    def __init__(self):
        self.cs_n = Signal(reset=1)
        self.mosi = Signal()
        self.miso = Signal()


class _ClockPads:
    def __init__(self):
        self.clk = Signal()


class _LiteSPISDRPHYDUT(Module):
    def __init__(self):
        self.pads = _SPIPads()
        self.submodules.phy = LiteSPISDRPHYCore(
            pads            = self.pads,
            flash           = None,
            device          = "xc7a35t",
            clock_domain    = "sys",
            default_divisor = 8,
            cs_delay        = 10,
        )


class _LiteSPISDRModePads:
    def __init__(self):
        self.clk  = Signal()
        self.cs_n = Signal(reset=1)
        self.mosi = Signal()
        self.miso = Signal()


class _LiteSPISDRModeDUT(Module):
    def __init__(self, default_divisor=4):
        self.pads = pads = _LiteSPISDRModePads()
        self.submodules.phy = LiteSPISDRPHYCore(
            pads            = pads,
            flash           = None,
            device          = None,
            clock_domain    = "sys",
            default_divisor = default_divisor,
            cs_delay        = 0,
        )


class _IgnoreInstance:
    @staticmethod
    def lower(instance):
        return Module()


class TestLiteSPISDRPHY(unittest.TestCase):
    def test_startup_cycles_validation(self):
        for startup_cycles in [-1, 0.5]:
            with self.subTest(startup_cycles=startup_cycles):
                with self.assertRaisesRegex(ValueError, "non-negative integer"):
                    LiteSPIClkGen(
                        pads           = _ClockPads(),
                        device         = None,
                        startup_cycles = startup_cycles,
                    )

    def test_startup_ready_without_backend(self):
        for device in ["xc7a35t", "LFE5U-45F"]:
            with self.subTest(device=device):
                dut = Module()
                dut.submodules.clkgen = LiteSPIClkGen(
                    pads   = _ClockPads(),
                    device = device,
                )

                def generator():
                    self.assertEqual((yield dut.clkgen.ready), 1)
                    yield
                    self.assertEqual((yield dut.clkgen.ready), 1)

                run_simulation(
                    dut,
                    generator(),
                    special_overrides = {Instance : _IgnoreInstance},
                )

    def test_clock_period_up_to_max_divisor(self):
        for div in [2, 8, 1022, 1023]:
            with self.subTest(div=div):
                dut = Module()
                dut.submodules.clkgen = clkgen = LiteSPIClkGen(
                    pads      = _ClockPads(),
                    device    = None,
                    div_width = 10,
                )
                posedges = []

                def generator():
                    yield clkgen.div.eq(div)
                    yield clkgen.en.eq(1)
                    for cycle in range(4*1024):
                        if (yield clkgen.posedge):
                            posedges.append(cycle)
                        yield

                run_simulation(dut, generator())
                periods = {b - a for a, b in zip(posedges, posedges[1:])}
                self.assertEqual(periods, {2*((div + 1)//2)})

    def test_ecp5_clock_backend_selection(self):
        dut = Module()
        dut.submodules.phy = LiteSPISDRPHYCore(
            pads         = _SPIPads(),
            flash        = None,
            device       = "LFE5U-45F",
            clock_domain = "sys",
            cs_delay     = 0,
        )
        fragment = dut.get_fragment()

        self.assertIsInstance(dut.phy.clk_io, LiteSPIECP5USRMCLK)
        instances = [
            special for special in fragment.specials
            if isinstance(special, Instance) and special.of == "USRMCLK"
        ]
        self.assertEqual(len(instances), 1)

        ports = {
            item.name: item.expr
            for item in instances[0].items
            if hasattr(item, "expr")
        }
        self.assertIs(ports["USRMCLKI"], dut.phy.clk_io.clk)

    @staticmethod
    def _run_first_transfer(idle_cycles):
        dut       = _LiteSPISDRPHYDUT()
        completed = []

        def generator():
            yield dut.phy.clk_divisor.storage.eq(8)
            yield dut.phy.source.ready.eq(1)
            for _ in range(idle_cycles):
                yield

            yield dut.phy.cs.eq(1)
            yield dut.phy.sink.data.eq(0x9f)
            yield dut.phy.sink.len.eq(8)
            yield dut.phy.sink.width.eq(1)
            yield dut.phy.sink.mask.eq(1)
            yield dut.phy.sink.valid.eq(1)

            accepted = False
            for cycle in range(200):
                if (yield dut.phy.sink.ready):
                    accepted = True
                    yield dut.phy.sink.valid.eq(0)

                if (yield dut.phy.source.valid):
                    completed.append((accepted, cycle))
                    break
                yield

        run_simulation(
            dut,
            generator(),
            special_overrides = {Instance : _IgnoreInstance},
        )
        return completed

    def test_first_transfer_waits_for_startup(self):
        # Sweep the first request across startup and an entire SCK period. This includes the
        # boundary where transfer start previously coincided with the last STARTUPE2 edge.
        for idle_cycles in range(64):
            with self.subTest(idle_cycles=idle_cycles):
                completed = self._run_first_transfer(idle_cycles)
                self.assertTrue(completed)
                self.assertTrue(completed[0][0])

    def test_cs_stays_inactive_during_startup(self):
        dut          = _LiteSPISDRPHYDUT()
        accepted     = []
        cs_errors    = []
        ready_errors = []

        def generator():
            yield dut.phy.clk_divisor.storage.eq(8)
            yield dut.phy.cs.eq(1)
            yield dut.phy.sink.data.eq(0x9f)
            yield dut.phy.sink.len.eq(8)
            yield dut.phy.sink.width.eq(1)
            yield dut.phy.sink.mask.eq(1)
            yield dut.phy.sink.valid.eq(1)

            for cycle in range(64):
                startup_ready = yield dut.phy.clkgen.ready
                if not startup_ready and not (yield dut.pads.cs_n):
                    cs_errors.append(cycle)
                if (yield dut.phy.sink.ready):
                    accepted.append(cycle)
                    if not startup_ready:
                        ready_errors.append(cycle)
                    break
                yield

        run_simulation(
            dut,
            generator(),
            special_overrides = {Instance : _IgnoreInstance},
        )
        self.assertTrue(accepted)
        self.assertEqual(cs_errors, [])
        self.assertEqual(ready_errors, [])

    def test_no_clock_events_while_idle_high(self):
        dut    = Module()
        dut.submodules.clkgen = clkgen = LiteSPIClkGen(
            pads      = _ClockPads(),
            device    = None,
            div_width = 10,
        )

        def generator():
            yield clkgen.mode.eq(3)
            yield clkgen.div.eq(1)
            for _ in range(8):
                self.assertEqual((yield clkgen.posedge), 0)
                self.assertEqual((yield clkgen.negedge), 0)
                self.assertEqual((yield clkgen.posedge_raw), 0)
                self.assertEqual((yield clkgen.negedge_raw), 0)
                yield

        run_simulation(dut, generator())

    def test_all_modes_sample_on_protocol_edge(self):
        for mode in range(4):
            with self.subTest(mode=mode):
                dut    = _LiteSPISDRModeDUT()
                phy    = dut.phy
                pads   = dut.pads
                values = []
                idle   = []
                active = [False]

                def monitor():
                    yield "passive"
                    previous = (yield pads.clk)
                    while True:
                        yield
                        clk = (yield pads.clk)
                        if active[0] and ((yield pads.cs_n) == 0) and (clk != previous):
                            sample_rising = (mode & 1) == (mode >> 1)
                            if (clk and sample_rising) or (not clk and not sample_rising):
                                values.append((yield pads.mosi))
                        previous = clk

                def generator():
                    yield phy.mode.storage.eq(mode)
                    yield phy.clk_divisor.storage.eq(4)
                    yield phy.source.ready.eq(1)
                    for _ in range(3):
                        yield
                    idle.append((yield pads.clk))
                    yield phy.cs.eq(1)
                    yield phy.sink.data.eq(0xb)
                    yield phy.sink.len.eq(4)
                    yield phy.sink.width.eq(1)
                    yield phy.sink.mask.eq(1)
                    yield phy.sink.valid.eq(1)
                    while not (yield phy.sink.ready):
                        yield
                    active[0] = True
                    yield phy.sink.valid.eq(0)
                    while not (yield phy.source.valid):
                        yield
                    yield phy.cs.eq(0)
                    for _ in range(4):
                        yield
                    self.assertEqual((yield pads.cs_n), 1)
                    idle.append((yield pads.clk))

                run_simulation(dut, [generator(), monitor()])
                self.assertEqual(idle, [mode >> 1, mode >> 1])
                self.assertEqual(values, [1, 0, 1, 1])

    def test_all_modes_receive_first_and_last_bits(self):
        for mode in range(4):
            for length in [8, 1]:
                with self.subTest(mode=mode, length=length):
                    dut      = _LiteSPISDRModeDUT()
                    phy      = dut.phy
                    pads     = dut.pads
                    data     = 0xa5 & ((1 << length) - 1)
                    bits     = [(data >> shift) & 1 for shift in range(length - 1, -1, -1)]
                    result   = []
                    active   = [False]

                    def flash_model():
                        yield "passive"
                        cpha          = mode & 1
                        sample_rising = cpha == (mode >> 1)
                        previous      = (yield pads.clk)
                        index         = 0
                        launched      = False
                        while (yield pads.cs_n):
                            yield
                        yield pads.miso.eq(bits[0])
                        while True:
                            yield
                            clk = (yield pads.clk)
                            if (yield pads.cs_n) == 0:
                                rising  = (not previous) and clk
                                falling = previous and not clk
                                launch  = falling if sample_rising else rising
                                if launch and active[0]:
                                    if cpha:
                                        if launched:
                                            index += 1
                                            if index < len(bits):
                                                yield pads.miso.eq(bits[index])
                                        launched = True
                                    else:
                                        index += 1
                                        if index < len(bits):
                                            yield pads.miso.eq(bits[index])
                                previous = clk
                            else:
                                launched = False
                                yield pads.miso.eq(0)

                    def generator():
                        yield phy.mode.storage.eq(mode)
                        yield phy.clk_divisor.storage.eq(4)
                        yield phy.source.ready.eq(1)
                        for _ in range(3):
                            yield
                        yield phy.cs.eq(1)
                        yield phy.sink.data.eq(0)
                        yield phy.sink.len.eq(length)
                        yield phy.sink.width.eq(1)
                        yield phy.sink.mask.eq(0)
                        yield phy.sink.valid.eq(1)
                        while not (yield phy.sink.ready):
                            yield
                        active[0] = True
                        yield phy.sink.valid.eq(0)
                        while not (yield phy.source.valid):
                            yield
                        result.append((yield phy.source.data))
                        yield phy.cs.eq(0)
                        for _ in range(4):
                            yield

                    run_simulation(dut, [generator(), flash_model()])
                    self.assertEqual(result, [data])

    def test_mode_latched_while_output_waits(self):
        dut    = _LiteSPISDRModeDUT()
        phy    = dut.phy
        pads   = dut.pads
        states = []

        def generator():
            yield phy.mode.storage.eq(3)
            yield phy.clk_divisor.storage.eq(4)
            yield phy.source.ready.eq(0)
            for _ in range(3):
                yield
            yield phy.cs.eq(1)
            yield phy.sink.data.eq(0xa5)
            yield phy.sink.len.eq(8)
            yield phy.sink.width.eq(1)
            yield phy.sink.mask.eq(1)
            yield phy.sink.valid.eq(1)
            while not (yield phy.sink.ready):
                yield
            yield phy.sink.valid.eq(0)
            while not (yield phy.source.valid):
                yield

            result = (yield phy.source.data)
            idle   = (yield pads.clk)
            yield phy.mode.storage.eq(0)
            for _ in range(8):
                yield
            self.assertEqual((yield phy.source.valid), 1)
            self.assertEqual((yield phy.source.data), result)
            self.assertEqual((yield pads.clk), idle)

            yield phy.source.ready.eq(1)
            while (yield phy.fsm.state) != 0:
                yield
            for _ in range(4):
                yield
            self.assertEqual((yield pads.clk), 0)

            yield phy.sink.data.eq(0)
            yield phy.sink.len.eq(1)
            yield phy.sink.width.eq(1)
            yield phy.sink.mask.eq(0)
            yield phy.sink.valid.eq(1)
            while not (yield phy.sink.ready):
                yield
            yield phy.sink.valid.eq(0)
            while not (yield phy.source.valid):
                yield
            states.append((yield phy.source.data))
            yield phy.cs.eq(0)
            for _ in range(4):
                yield
            self.assertEqual((yield pads.cs_n), 1)
            self.assertEqual((yield pads.clk), 0)

        run_simulation(dut, generator())
        self.assertEqual(states, [0])
