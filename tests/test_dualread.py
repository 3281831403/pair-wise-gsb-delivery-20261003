import unittest

import pyrtl
from pyrtl.rtllib import dualread
from pyrtl.rtllib.dualread import DualReadTable, ReadPortStatus


class DualReadTableBase(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()

    def tearDown(self):
        pyrtl.reset_working_block()

    def _step(self, sim, table, req0, addr0, req1, addr1, **extra):
        inputs = {
            table.port0.req.name: req0,
            table.port0.addr.name: addr0,
            table.port1.req.name: req1,
            table.port1.addr.name: addr1,
        }
        inputs.update(extra)
        sim.step(inputs)

    def _snapshot(self, sim, table):
        return (
            sim.inspect(table.port0.status.name),
            sim.inspect(table.port0.data.name),
            sim.inspect(table.port0.occupancy.name),
            sim.inspect(table.port1.status.name),
            sim.inspect(table.port1.data.name),
            sim.inspect(table.port1.occupancy.name),
        )


class TestPortStateAndAttribution(DualReadTableBase):
    def test_three_states_and_held_request_keeps_reading(self):
        # Addresses 0 and 2 intentionally hold the same value.
        table = DualReadTable(8, 2, initial=[55, 20, 55, 40])
        sim = pyrtl.Simulation()
        rows = []

        script = [
            (0, 0, 0, 0),  # both idle
            (1, 0, 0, 0),  # port0 accepts
            (1, 0, 1, 2),  # port0 holds; port1 accepts
            (1, 0, 1, 2),  # results land, still held
            (0, 0, 0, 2),  # requests drop
            (0, 0, 1, 1),  # port1 new request
            (0, 0, 0, 1),
        ]
        for req0, addr0, req1, addr1 in script:
            self._step(sim, table, req0, addr0, req1, addr1)
            rows.append(self._snapshot(sim, table))

        idle = ReadPortStatus.IDLE
        busy = ReadPortStatus.BUSY
        valid = ReadPortStatus.VALID
        self.assertEqual(rows[0], (idle, 0, 0, idle, 0, 0))
        self.assertEqual(rows[1], (idle, 0, 0, idle, 0, 0))
        self.assertEqual(rows[2], (busy, 55, 1, idle, 0, 0))
        self.assertEqual(rows[3], (valid, 55, 1, busy, 55, 1))
        self.assertEqual(rows[4], (valid, 55, 1, valid, 55, 1))
        self.assertEqual(rows[5], (valid, 55, 1, valid, 55, 1))
        self.assertEqual(rows[6], (valid, 55, 1, busy, 20, 2))

    def test_stationary_port_is_not_credited_with_other_port_reads(self):
        table = DualReadTable(8, 2, initial=[7, 7, 7, 7])
        sim = pyrtl.Simulation()

        # Only port0 ever issues requests; port1 stays parked.
        for addr in range(4):
            self._step(sim, table, 1, addr, 0, 0)
            self._step(sim, table, 0, addr, 0, 0)

        # Each pulse completes its count on the following low-request cycle.
        self.assertEqual(sim.inspect(table.port0.occupancy.name), 4)
        self.assertEqual(sim.inspect(table.port1.occupancy.name), 0)
        self.assertEqual(
            sim.inspect(table.port1.status.name), ReadPortStatus.IDLE
        )
        self.assertEqual(sim.inspect(table.port1.data.name), 0)
        self.assertEqual(sim.inspect(table.port0.data.name), 7)

    def test_equal_values_remain_attributed_to_distinct_ports(self):
        table = DualReadTable(8, 2, initial=[9, 9, 9, 9])
        sim = pyrtl.Simulation()

        self._step(sim, table, 1, 0, 1, 3)  # both accept different addresses
        self._step(sim, table, 0, 0, 0, 3)
        self._step(sim, table, 0, 0, 0, 3)

        self.assertEqual(sim.inspect(table.port0.data.name), 9)
        self.assertEqual(sim.inspect(table.port1.data.name), 9)
        self.assertEqual(sim.inspect(table.port0.occupancy.name), 1)
        self.assertEqual(sim.inspect(table.port1.occupancy.name), 1)
        self.assertEqual(
            sim.inspect(table.port0.status.name), ReadPortStatus.VALID
        )
        self.assertEqual(
            sim.inspect(table.port1.status.name), ReadPortStatus.VALID
        )

    def test_acceptance_starts_only_on_real_request_edge(self):
        table = DualReadTable(8, 3, initial=list(range(8)))
        sim = pyrtl.Simulation()

        # Hold req high at the same address: only the first cycle accepts.
        for _ in range(4):
            self._step(sim, table, 1, 2, 0, 0)
        accepted_while_held = sim.tracer.trace[table.port0.accepted.name]
        self.assertEqual(accepted_while_held, [1, 0, 0, 0])
        self.assertEqual(sim.inspect(table.port0.occupancy.name), 1)
        self._step(sim, table, 0, 2, 0, 0)
        self.assertEqual(sim.inspect(table.port0.occupancy.name), 1)

        # Held-high req with a changing address accepts each new address.
        for addr in range(1, 5):
            self._step(sim, table, 1, addr, 0, 0)
        self._step(sim, table, 0, 4, 0, 0)
        # One initial accept plus four new-address accepts.
        self.assertEqual(sim.inspect(table.port0.occupancy.name), 5)

        accepted = sim.tracer.trace[table.port0.accepted.name]
        self.assertEqual(sum(accepted), 5)


class TestThroughputAndIndependence(DualReadTableBase):
    def test_single_port_sustains_one_accepted_read_per_cycle(self):
        table = DualReadTable(8, 4, initial=list(range(16)))
        sim = pyrtl.Simulation()
        n = 16
        for i in range(n):
            self._step(sim, table, 1, i, 0, 0)

        occupancy = sim.tracer.trace[table.port0.occupancy.name]
        self.assertEqual(occupancy, list(range(n)))
        self.assertEqual(
            sim.tracer.trace[table.port1.occupancy.name], [0] * n
        )

    def test_both_ports_serve_distinct_addresses_every_cycle(self):
        table = DualReadTable(8, 4, initial=list(range(16)))
        sim = pyrtl.Simulation()
        n = 16
        for i in range(n):
            self._step(sim, table, 1, i, 1, 15 - i)

        for port in (table.port0, table.port1):
            occupancy = sim.tracer.trace[port.occupancy.name]
            self.assertEqual(occupancy, list(range(n)))

        data0 = sim.tracer.trace[table.port0.data.name]
        data1 = sim.tracer.trace[table.port1.data.name]
        for i in range(n - 1):
            self.assertEqual(data0[i + 1], i)
            self.assertEqual(data1[i + 1], 15 - i)

    def test_idle_port_consumes_no_service_slots(self):
        table = DualReadTable(8, 3, initial=list(range(8)))
        sim = pyrtl.Simulation()
        # Port0 streams while port1 is idle; no backpressure or stalls appear.
        for i in range(12):
            self._step(sim, table, 1, i % 8, 0, 0)

        accepted0 = sim.tracer.trace[table.port0.accepted.name]
        accepted1 = sim.tracer.trace[table.port1.accepted.name]
        self.assertEqual(sum(accepted1), 0)
        # Every new address on port0 is accepted immediately (no waiting cycles).
        self.assertGreaterEqual(sum(accepted0), 11)


class TestWritesAndConstruction(DualReadTableBase):
    def test_synchronous_write_then_read(self):
        table = DualReadTable(8, 2, writable=True)
        sim = pyrtl.Simulation()

        self._step(
            sim,
            table,
            0,
            0,
            0,
            0,
            **{
                table.write_req.name: 1,
                table.write_addr.name: 2,
                table.write_data.name: 77,
            },
        )
        self._step(
            sim,
            table,
            1,
            2,
            0,
            0,
            **{
                table.write_req.name: 0,
                table.write_addr.name: 0,
                table.write_data.name: 0,
            },
        )
        self._step(
            sim,
            table,
            0,
            2,
            0,
            0,
            **{
                table.write_req.name: 0,
                table.write_addr.name: 0,
                table.write_data.name: 0,
            },
        )
        self.assertEqual(sim.inspect(table.port0.data.name), 77)

    def test_functional_wrapper_matches_class(self):
        table = dualread.dual_read_table(
            8, 2, name="wrap", initial=[1, 2, 3, 4]
        )
        self.assertIsInstance(table, DualReadTable)
        pyrtl.Simulation()  # construction alone must form a valid block

    def test_invalid_construction_raises(self):
        with self.assertRaises(pyrtl.PyrtlError):
            DualReadTable(0, 2)
        with self.assertRaises(pyrtl.PyrtlError):
            DualReadTable(8, 0)
        with self.assertRaises(pyrtl.PyrtlError):
            DualReadTable(8, 2, counter_width=0)
        with self.assertRaises(pyrtl.PyrtlError):
            DualReadTable(8, 1, initial=[1, 2, 3])

    def test_small_design_synthesizes_without_latches(self):
        DualReadTable(8, 2, initial=[1, 2, 3, 4])
        pyrtl.working_block().sanity_check()
        pyrtl.synthesize()
        pyrtl.optimize()
        ops = {net.op for net in pyrtl.working_block().logic}
        self.assertNotIn("latch", ops)


if __name__ == "__main__":
    unittest.main()
