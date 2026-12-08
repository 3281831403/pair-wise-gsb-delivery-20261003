#
# This file is part of LiteSPI.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

import os

from migen import *
from migen.sim import run_simulation

from litespi import LiteSPI
from litespi.flash_model import LiteSPINORFlashModel
from litespi.ids import SpiNorFlashManufacturerIDs
from litespi.opcodes import SpiNorFlashOpCodes as Codes
from litespi.phy.generic import LiteSPIPHY
from litespi.spi_nor_flash_module import SpiNorFlashModule

from test.test_mmap_write import SIM_SDR_OVERRIDES


# Bounded write-confirmation states (must match LiteSPIMMAP).
STATE_IDLE         = 0
STATE_BUS_ACCEPT   = 1
STATE_CONFIRMED    = 2
STATE_MISMATCH     = 3
STATE_UNDETERMINED = 4


class _ConfirmFlash(SpiNorFlashModule):
    manufacturer_id = SpiNorFlashManufacturerIDs.NONJEDEC
    device_id       = 0x1234
    name            = "confirm"

    # Two 256-byte pages (64 words each). Word 63 ends page 0, word 64 starts page 1.
    total_size  = 512
    page_size   = 256
    total_pages = 2

    supported_opcodes = [
        Codes.READ_1_1_1,
        Codes.PP_1_1_1,
    ]
    dummy_bits = 8


class _ConfirmDUT(Module):
    """MMAP flash writes with bounded confirmation, through the real SDR PHY and flash model.

    ``busy_program_cycles`` schedules the model busy window of each page program command:
    a short program that completes in time, a long one that stays busy past the controller's
    poll limit, then a recovered short one.
    """
    def __init__(self, busy_program_cycles, program_cycles=64):
        self.flash = flash = _ConfirmFlash(Codes.READ_1_1_1, program_cmd=Codes.PP_1_1_1)
        self.pads  = pads  = Record([
            ("clk",  1),
            ("cs_n", 1),
            ("mosi", 1),
            ("miso", 1),
        ])
        self.submodules.phy = LiteSPIPHY(
            pads            = pads,
            flash           = flash,
            device          = "sim",
            default_divisor = 4,
            cs_delay        = 0,
        )
        self.submodules.spi = LiteSPI(
            phy             = self.phy,
            with_master     = False,
            with_csr        = False,
            with_mmap_write = "csr",
        )
        self.submodules.flash_model = LiteSPINORFlashModel(
            pads                = pads,
            flash               = flash,
            init                = [],
            with_program        = True,
            program_cycles      = program_cycles,
            busy_program_cycles = busy_program_cycles,
        )


def _opcode_monitor(mmap, opcodes):
    # Record the first transfer of every command (CS is released between commands).
    yield "passive"
    new_command = True
    while True:
        if (yield mmap.source.valid) and (yield mmap.source.ready):
            if new_command:
                opcodes.append((yield mmap.source.data))
            new_command = False
        if not (yield mmap.request):
            new_command = True
        yield


VCD_PATH = os.path.join(os.path.dirname(__file__), "..", "test_mmap_write_confirm.vcd")


class TestMMAPWriteConfirmation(unittest.TestCase):
    def bounded_sequence(self, vcd_name=None):
        # Page program 1 (word 63, end of page 0) finishes quickly; program 2 (word 64, start of
        # page 1) stays busy far longer than the poll limit; program 3 recovers with a short busy.
        dut  = _ConfirmDUT(busy_program_cycles=[20, 4000, 20])
        mmap = dut.spi.mmap
        model = dut.flash_model

        page0_word = 63                 # Last word of page 0 (programs to byte 252..255).
        page1_word = 64                 # First word of page 1 (programs to byte 256..259).
        neighbor   = 65                 # Adjacent word that must keep its erased 0xff value.
        page0_data = 0x11223344
        page1_data = 0x99aabbcc
        # A NOR program only clears bits, so the second program of the same word uses a value
        # whose set bits are a subset of the first one: a & b == b, hence it programs verbatim.
        page0_recover_data = 0x01021304

        observed = {"opcodes": [], "states": [], "cs_released_after_timeout": None}

        def generator():
            yield mmap.write_poll_limit.storage.eq(2)  # Two RDSR rounds per program command.
            yield mmap.write_config.fields.write_enable.eq(1)
            yield

            # Program 1: completes within the deadline -> confirmed readable.
            yield from mmap.bus.write(page0_word, page0_data)
            for _ in range(1200):
                yield
            observed["states"].append(("page0_confirmed",
                (yield mmap.write_status.fields.state),
                (yield mmap.write_status.fields.pending)))

            # Program 2: device stays busy past the limit -> undetermined, CS released, no ack of
            # landing and no claim that the data changed. The bus write itself was accepted.
            yield from mmap.bus.write(page1_word, page1_data)
            for _ in range(700):
                yield
            observed["states"].append(("page1_undetermined",
                (yield mmap.write_status.fields.state),
                (yield mmap.write_status.fields.pending)))
            observed["pending_address"] = (yield mmap.write_pending_address.status)
            observed["pending_data"]    = (yield mmap.write_pending_data.status)
            observed["cs_released_after_timeout"] = (yield mmap.cs) == 0

            # The device finishes its internal program later, without any controller reprogramming.
            for _ in range(6000):
                if not (yield model.wip):
                    break
                yield
            observed["model_wip_after_recovery"] = (yield model.wip)

            # Re-check the SAME page explicitly: poll WIP then read back, never send WREN/PP.
            yield mmap.write_confirm.fields.recheck.eq(1)
            yield
            yield mmap.write_confirm.fields.recheck.eq(0)
            for _ in range(2000):
                yield
            observed["states"].append(("page1_rechecked",
                (yield mmap.write_status.fields.state),
                (yield mmap.write_status.fields.pending)))

            # Program 3: recovered device, a new bounded write confirms normally.
            yield from mmap.bus.write(page0_word, page0_recover_data)
            for _ in range(1200):
                yield
            observed["states"].append(("page0_reprogram_confirmed",
                (yield mmap.write_status.fields.state),
                (yield mmap.write_status.fields.pending)))

            # Two read-back values and the untouched neighbor.
            observed["readback_page0"] = (yield from mmap.bus.read(page0_word))
            observed["readback_page1"] = (yield from mmap.bus.read(page1_word))
            observed["readback_neighbor"] = (yield from mmap.bus.read(neighbor))
            yield

        generators = [generator(), _opcode_monitor(mmap, observed["opcodes"])]
        run_simulation(dut, generators, special_overrides=SIM_SDR_OVERRIDES, vcd_name=vcd_name)
        return observed, page0_word, page1_word, neighbor

    def test_bounded_sequence_states_and_diagnostics(self):
        observed, page0_word, page1_word, neighbor = self.bounded_sequence(
            vcd_name=VCD_PATH)

        # State trajectory: every reported state maps back to its originating page.
        states = dict((name, (state, pending)) for name, state, pending in observed["states"])
        self.assertEqual(states["page0_confirmed"], (STATE_CONFIRMED, 0))
        self.assertEqual(states["page1_undetermined"], (STATE_UNDETERMINED, 1))
        self.assertEqual(states["page1_rechecked"], (STATE_CONFIRMED, 0))
        self.assertEqual(states["page0_reprogram_confirmed"], (STATE_CONFIRMED, 0))

        # The undetermined write keeps an explicit, traceable single-word context back to its page.
        self.assertEqual(observed["pending_address"], page1_word)
        self.assertEqual(observed["pending_data"], 0x99aabbcc)
        self.assertTrue(observed["cs_released_after_timeout"])
        self.assertEqual(observed["model_wip_after_recovery"], 0)

        # Read-back values: page 0 holds the latest (bit-compatible) confirmed data, page 1 the
        # program that was first reported undetermined and then re-confirmed.
        self.assertEqual(hex(observed["readback_page0"]), hex(0x01021304))
        self.assertEqual(hex(observed["readback_page1"]), hex(0x99aabbcc))
        # The adjacent word is never touched: cross-page handling does not overrun into it.
        self.assertEqual(hex(observed["readback_neighbor"]), hex(0xffffffff))

    def test_undetermined_write_is_never_reprogrammed(self):
        observed, _, _, _ = self.bounded_sequence()
        names = {
            Codes.WREN.code:     "WREN",
            Codes.PP_1_1_1.code: "PP",
            Codes.RDSR.code:     "RDSR",
            Codes.READ_1_1_1.code: "READ",
        }
        sequence = [names.get(op, hex(op)) for op in observed["opcodes"]]
        # Exactly three page programs: page 0, the undetermined page 1, and the recovered page 0.
        self.assertEqual(sequence.count("PP"), 3)
        self.assertEqual(sequence.count("WREN"), 3)
        # The re-check of the undetermined page is the RDSR/READ pair that precedes the final
        # page-0 program. Between the undetermined page-1 program and that final WREN there must
        # be only status polling and a read-back: never another WREN/PP (no auto reprogramming).
        page1_pp = [i for i, op in enumerate(sequence) if op == "PP"][1]
        final_wren = len(sequence) - 1 - sequence[::-1].index("WREN")
        recheck_window = sequence[page1_pp + 1:final_wren]
        # The undetermined page is only polled (RDSR) and read back (READ): the trailing RDSR of
        # the timed-out attempt and the RDSR of the explicit re-check may sit back to back, but no
        # WREN/PP is allowed in this window.
        self.assertTrue(recheck_window)
        self.assertIn("READ", recheck_window)
        self.assertTrue(all(op in ("RDSR", "READ") for op in recheck_window))


if __name__ == "__main__":
    unittest.main()
