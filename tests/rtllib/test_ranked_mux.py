import unittest

import pyrtl
from pyrtl.rtllib import muxes


SPARSE_MASK = 0b100100010001


def expected_ports(mask, rank, port_count):
    seen = [index for index in range(port_count) if mask & (1 << index)]
    valid = rank < len(seen)
    position = seen[rank] if valid else 0
    return position, int(valid)


class TestRankedPrioritizedMux(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()

    def test_acceptance_sparse_rank_case(self):
        eligible = pyrtl.Input(12, "eligible")
        rank = pyrtl.Input(4, "rank")
        result = muxes.ranked_prioritized_mux(
            [eligible[index] for index in range(12)],
            [pyrtl.Const(index, 4) for index in range(12)],
            rank,
        )
        position = pyrtl.Output(4, "position")
        valid = pyrtl.Output(1, "valid")
        status = pyrtl.Output(2, "status")
        position <<= result.position
        valid <<= result.valid
        status <<= result.status

        sim = pyrtl.Simulation()
        observed = []
        vectors = [
            (SPARSE_MASK, 0),
            (SPARSE_MASK, 1),
            (SPARSE_MASK, 2),
            (SPARSE_MASK, 3),
            (SPARSE_MASK, 4),
            (0b010000100100, 1),
            (0, 0),
        ]
        for mask, requested_rank in vectors:
            sim.step({"eligible": mask, "rank": requested_rank})
            observed.append(
                (
                    sim.inspect("position"),
                    sim.inspect("valid"),
                    sim.inspect("status"),
                )
            )

        self.assertEqual(
            observed,
            [
                (0, 1, muxes.RANKED_PORT_VALID),
                (4, 1, muxes.RANKED_PORT_VALID),
                (8, 1, muxes.RANKED_PORT_VALID),
                (11, 1, muxes.RANKED_PORT_VALID),
                (0, 0, muxes.RANKED_PORT_OUT_OF_RANGE),
                (5, 1, muxes.RANKED_PORT_VALID),
                (0, 0, muxes.RANKED_PORT_OUT_OF_RANGE),
            ],
        )

    def test_out_of_range_differs_from_zero_valued_port(self):
        eligible = pyrtl.Input(4, "eligible")
        rank = pyrtl.Input(2, "rank")
        values = [
            pyrtl.Const(7, 4),
            pyrtl.Const(9, 4),
            pyrtl.Const(0, 4),
            pyrtl.Const(12, 4),
        ]
        result = muxes.ranked_prioritized_mux(
            [eligible[index] for index in range(4)], values, rank
        )
        value = pyrtl.Output(4, "value")
        position = pyrtl.Output(2, "position")
        valid = pyrtl.Output(1, "valid")
        status = pyrtl.Output(2, "status")
        zero_value = pyrtl.Output(1, "zero_value")
        value <<= result.value
        position <<= result.position
        valid <<= result.valid
        status <<= result.status
        zero_value <<= result.valid & (result.value == 0)

        sim = pyrtl.Simulation()
        sim.step({"eligible": 0b0100, "rank": 0})
        self.assertEqual(sim.inspect("value"), 0)
        self.assertEqual(sim.inspect("position"), 2)
        self.assertEqual(sim.inspect("valid"), 1)
        self.assertEqual(sim.inspect("status"), muxes.RANKED_PORT_VALID)
        self.assertEqual(sim.inspect("zero_value"), 1)

        sim.step({"eligible": 0b0100, "rank": 1})
        self.assertEqual(sim.inspect("value"), 0)
        self.assertEqual(sim.inspect("position"), 0)
        self.assertEqual(sim.inspect("valid"), 0)
        self.assertEqual(sim.inspect("status"), muxes.RANKED_PORT_OUT_OF_RANGE)
        self.assertEqual(sim.inspect("zero_value"), 0)

    def test_exhaustive_small_bitmaps(self):
        for port_count in range(1, 7):
            pyrtl.reset_working_block()
            eligible = pyrtl.Input(port_count, "eligible")
            rank_width = max(1, port_count.bit_length())
            rank = pyrtl.Input(rank_width, "rank")
            position_bits = max(1, (port_count - 1).bit_length())
            result = muxes.ranked_prioritized_mux(
                [eligible[index] for index in range(port_count)],
                [pyrtl.Const(index, position_bits) for index in range(port_count)],
                rank,
            )
            position = pyrtl.Output(position_bits, "position")
            valid = pyrtl.Output(1, "valid")
            position <<= result.position
            valid <<= result.valid

            sim = pyrtl.Simulation()
            for mask in range(1 << port_count):
                for requested_rank in range(1 << rank_width):
                    sim.step(
                        {"eligible": mask, "rank": requested_rank},
                    )
                    expected_position, expected_valid = expected_ports(
                        mask, requested_rank, port_count
                    )
                    self.assertEqual(sim.inspect("position"), expected_position)
                    self.assertEqual(sim.inspect("valid"), expected_valid)

    def test_sparse_high_end_clusters_and_wide_widths(self):
        for port_count, mask, ranks in [
            (16, 0b1100_0000_0000_0000, [0, 1, 2]),
            (32, 0xFF00_0000, [0, 7, 8]),
            (64, 0xFFFF_0000_0000_0000, [0, 15, 16]),
        ]:
            pyrtl.reset_working_block()
            eligible = pyrtl.Input(port_count, "eligible")
            rank = pyrtl.Input(max(1, port_count.bit_length()), "rank")
            position_bits = max(1, (port_count - 1).bit_length())
            result = muxes.ranked_prioritized_mux(
                [eligible[index] for index in range(port_count)],
                [pyrtl.Const(index, position_bits) for index in range(port_count)],
                rank,
            )
            position = pyrtl.Output(position_bits, "position")
            valid = pyrtl.Output(1, "valid")
            position <<= result.position
            valid <<= result.valid

            sim = pyrtl.Simulation()
            for requested_rank in ranks:
                sim.step({"eligible": mask, "rank": requested_rank})
                expected_position, expected_valid = expected_ports(
                    mask, requested_rank, port_count
                )
                self.assertEqual(sim.inspect("position"), expected_position)
                self.assertEqual(sim.inspect("valid"), expected_valid)

    def test_prioritized_mux_rank_dispatch_keeps_first_call_compatible(self):
        eligible = pyrtl.Input(12, "eligible")
        rank = pyrtl.Input(4, "rank")
        output = pyrtl.Output(4, "output")
        output <<= muxes.prioritized_mux(
            [eligible[index] for index in range(12)],
            [pyrtl.Const(index, 4) for index in range(12)],
            rank,
        )

        sim = pyrtl.Simulation()
        sim.step({"eligible": SPARSE_MASK, "rank": 0})
        self.assertEqual(sim.inspect("output"), 0)
        sim.step({"eligible": SPARSE_MASK, "rank": 2})
        self.assertEqual(sim.inspect("output"), 8)
        sim.step({"eligible": SPARSE_MASK, "rank": 4})
        self.assertEqual(sim.inspect("output"), 0)


class TestRankedPortSnapshot(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()

    def make_engine(self, query_count=4):
        return muxes.RankedPortSnapshot(
            port_count=12,
            query_count=query_count,
            name_prefix="board",
        )

    def step_engine(self, engine, mask, capture, ranks):
        inputs = {
            "board_eligible": mask,
            "board_capture": int(capture),
        }
        for query_index, rank in enumerate(ranks):
            inputs[f"board_rank_{query_index}"] = rank
        self.sim.step(inputs)
        return {
            name: self.sim.inspect(wire)
            for name, wire in engine.outputs.items()
        }

    def test_two_queries_share_published_snapshot(self):
        engine = self.make_engine()
        self.sim = pyrtl.Simulation()
        ranks = [0, 1, 2, 3]
        first_mask = SPARSE_MASK
        changed_mask = SPARSE_MASK & ~(1 << 8)

        self.step_engine(engine, first_mask, True, ranks)
        snapshot = self.step_engine(engine, changed_mask, False, ranks)

        self.assertEqual(snapshot["snapshot_mask"], first_mask)
        self.assertEqual(snapshot["snapshot_sequence"], 1)
        self.assertEqual(
            [(snapshot[f"position_{q}"], snapshot[f"valid_{q}"]) for q in range(4)],
            [(0, 1), (4, 1), (8, 1), (11, 1)],
        )
        self.assertEqual(snapshot["zero_value_0"], 1)
        self.assertEqual(snapshot["zero_value_2"], 0)

        self.step_engine(engine, changed_mask, True, ranks)
        latest = self.step_engine(engine, 0, False, ranks)
        self.assertEqual(latest["snapshot_mask"], changed_mask)
        self.assertEqual(latest["snapshot_sequence"], 2)
        self.assertEqual(
            [(latest[f"position_{q}"], latest[f"valid_{q}"]) for q in range(4)],
            [(0, 1), (4, 1), (11, 1), (0, 0)],
        )
        self.assertEqual(latest["status_3"], muxes.RANKED_PORT_OUT_OF_RANGE)

    def test_every_cycle_query_stream_keeps_throughput(self):
        engine = muxes.RankedPortSnapshot(
            port_count=8,
            query_count=2,
            name_prefix="stream",
        )
        masks = [
            0b0000_0001,
            0b0000_1010,
            0b1010_0000,
            0b0101_0101,
            0b1111_1111,
            0b0000_0000,
        ]
        ranks = [0, 1]
        sim = pyrtl.Simulation()
        observed = []
        for cycle, mask in enumerate(masks):
            sim.step(
                {
                    "stream_eligible": mask,
                    "stream_capture": 1,
                    "stream_rank_0": ranks[0],
                    "stream_rank_1": ranks[1],
                }
            )
            observed.append(
                (
                    sim.inspect("stream_position_0"),
                    sim.inspect("stream_valid_0"),
                    sim.inspect("stream_position_1"),
                    sim.inspect("stream_valid_1"),
                )
            )

        expected = [(0, 0, 0, 0)]
        for previous_mask in masks[:-1]:
            p0, v0 = expected_ports(previous_mask, 0, 8)
            p1, v1 = expected_ports(previous_mask, 1, 8)
            expected.append((p0, v0, p1, v1))
        self.assertEqual(observed, expected)

    def test_snapshot_preserves_labels_with_mask_and_distinguishes_zero(self):
        pyrtl.reset_working_block()
        label_inputs = [pyrtl.Input(4, f"label_{index}") for index in range(4)]
        engine = muxes.RankedPortSnapshot(
            port_count=4,
            query_count=2,
            port_values=label_inputs,
            name_prefix="label_board",
        )
        sim = pyrtl.Simulation()
        captured_labels = [1, 2, 0, 4]

        sim.step(
            {
                "label_board_eligible": 0b0100,
                "label_board_capture": 1,
                "label_board_rank_0": 0,
                "label_board_rank_1": 1,
                **{
                    f"label_{index}": value
                    for index, value in enumerate(captured_labels)
                },
            }
        )

        sim.step(
            {
                "label_board_eligible": 0,
                "label_board_capture": 0,
                "label_board_rank_0": 0,
                "label_board_rank_1": 1,
                **{f"label_{index}": 9 for index in range(4)},
            }
        )

        self.assertEqual(sim.inspect("label_board_position_0"), 2)
        self.assertEqual(sim.inspect("label_board_value_0"), 0)
        self.assertEqual(sim.inspect("label_board_valid_0"), 1)
        self.assertEqual(sim.inspect("label_board_status_0"), 0)
        self.assertEqual(sim.inspect("label_board_zero_value_0"), 1)
        self.assertEqual(sim.inspect("label_board_position_1"), 0)
        self.assertEqual(sim.inspect("label_board_value_1"), 0)
        self.assertEqual(sim.inspect("label_board_valid_1"), 0)
        self.assertEqual(sim.inspect("label_board_status_1"), 1)

    def test_shared_count_tree_resource_scales_with_ports_and_queries(self):
        for port_count in (16, 32, 64):
            pyrtl.reset_working_block()
            bits = [pyrtl.Input(1, f"eligible_{index}") for index in range(port_count)]
            network = muxes.RankedPortNetwork(bits)
            addition_nets_after_tree = sum(
                net.op == "+" for net in pyrtl.working_block().logic
            )
            rank_width = max(1, port_count.bit_length())
            network.query(pyrtl.Input(rank_width, "rank_0"))
            network.query(pyrtl.Input(rank_width, "rank_1"))
            addition_nets_after_queries = sum(
                net.op == "+" for net in pyrtl.working_block().logic
            )
            total_nets = len(pyrtl.working_block().logic)

            self.assertEqual(addition_nets_after_tree, port_count - 1)
            self.assertEqual(addition_nets_after_queries, port_count - 1)
            self.assertLess(total_nets, 40 * port_count)


if __name__ == "__main__":
    unittest.main()
