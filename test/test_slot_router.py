import io
import unittest

from gateforge.compiler import CompileModule
from gateforge.slot_router import S_IDLE, S_PENDING, S_VALID, SlotRouter, SlotRouterModule


def _render(slot_count, port_count, data_width=8):
    output = io.StringIO()
    result = CompileModule(
        SlotRouterModule, output,
        moduleKwargs={"slot_count": slot_count, "port_count": port_count,
                      "data_width": data_width})
    return output.getvalue(), result


class TestSlotRouterConfig(unittest.TestCase):

    def test_requires_power_of_two(self):
        with self.assertRaises(AssertionError):
            SlotRouter(slot_count=3, port_count=4)
        with self.assertRaises(AssertionError):
            SlotRouter(slot_count=4, port_count=5)

    def test_single_port_and_slot(self):
        verilog, _ = _render(1, 1, data_width=4)
        self.assertIn("REQ_VALID_0", verilog)
        self.assertIn("ACK_VALID_0", verilog)
        self.assertNotIn("REQ_VALID_1", verilog)


class TestSlotRouterCompilation(unittest.TestCase):

    def test_compiles_without_warnings(self):
        _, result = _render(4, 4)
        self.assertEqual(result.warnings, [])

    def test_three_states_present(self):
        verilog, _ = _render(4, 4)
        self.assertIn("2'h0", verilog)  # S_IDLE
        self.assertIn("2'h1", verilog)  # S_PENDING
        self.assertIn("2'h2", verilog)  # S_VALID
        self.assertEqual((S_IDLE, S_PENDING, S_VALID), (0, 1, 2))

    def test_present_gates_request_arbitration(self):
        # Every request flag must combine PRESENT with REQ_VALID so an absent port never wins.
        verilog, _ = _render(4, 4)
        for port in range(4):
            self.assertIn(f"SlotRouter_PRESENT_{port} & SlotRouter_REQ_VALID_{port}", verilog)

    def test_ack_uses_recorded_owner(self):
        # Acknowledgement muxing must key off the stored OWNER, never the live present mask.
        verilog, _ = _render(4, 4)
        self.assertIn("SlotRouter_OWNER[", verilog)
        self.assertNotIn("SlotRouter_ACK_VALID_0 = SlotRouter_PRESENT_0", verilog)

    def test_response_requires_pending_slot(self):
        verilog, _ = _render(4, 4)
        # RESP_READY must be gated on the addressed slot being in the PENDING state.
        self.assertIn("== 2'h1", verilog)
        self.assertIn("SlotRouter_RESP_READY", verilog)

    def test_status_probe_per_slot(self):
        verilog, _ = _render(2, 2, data_width=4)
        self.assertIn("SLOT_STATUS_0", verilog)
        self.assertIn("SLOT_STATUS_1", verilog)

    def test_storage_scales_with_slots(self):
        small, _ = _render(2, 2)
        large, _ = _render(4, 2)
        self.assertLess(small.count("SlotRouter_STATE["), large.count("SlotRouter_STATE["))


if __name__ == "__main__":
    unittest.main()
