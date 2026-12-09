import io
import unittest

import pyrtl
from pyrtl.rtllib.sparse_rom import (
    SOURCE_HOLE,
    SparseCell,
    SparseEntry,
    SparseLayer,
    SparseRange,
    SparseVersionedRom,
    output_readout,
    sparse_versioned_rom,
)


BASE_TABLE = {
    3: 0,
    17: 34,
    1157: 190,
    1788: 167,
}

REVISION_OVERLAY = {
    17: 0,
    1157: None,
    1789: 111,
}

CALIBRATION_VECTORS = [
    (0, 0, 0, False, SOURCE_HOLE),
    (3, 0, 0, True, 1),
    (17, 0, 34, True, 1),
    (17, 1, 0, True, 2),
    (1157, 1, 0, False, 2),
    (1788, 1, 167, True, 1),
    (1789, 1, 111, True, 2),
    (1789, 0, 0, False, SOURCE_HOLE),
    (1157, 0, 190, True, 1),
]


def calibration_rom(**overrides):
    parameters = {
        "bitwidth": 8,
        "addrwidth": 11,
        "base": BASE_TABLE,
        "overlay": REVISION_OVERLAY,
    }
    parameters.update(overrides)
    return SparseVersionedRom.two_version_overlay(**parameters)


def build_single_port_design():
    pyrtl.reset_working_block()
    rom = calibration_rom()
    address = pyrtl.Input(11, "addr")
    version = pyrtl.Input(1, "version")
    readout = rom.read(address, version)
    output_readout(readout, "read")
    return rom, pyrtl.FastSimulation()


def inspect_single_port(simulation, address, version):
    simulation.step({"addr": address, "version": version})
    return (
        simulation.inspect("read_data"),
        simulation.inspect("read_valid"),
        simulation.inspect("read_source"),
    )


class TestSparseReferenceModel(unittest.TestCase):
    def test_calibration_scenario_has_distinct_zero_states(self):
        rom = calibration_rom()
        for address, version, value, present, source in CALIBRATION_VECTORS:
            with self.subTest(address=address, version=version):
                result = rom.lookup(address, version)
                self.assertEqual(result.value, value)
                self.assertIs(result.present, present)
                self.assertEqual(result.source, source)

    def test_explicit_zero_differs_from_never_configured_hole(self):
        rom = SparseVersionedRom(
            bitwidth=8,
            addrwidth=4,
            layers=(SparseLayer("base", {3: SparseCell.zero()}),),
            views={0: (0,)},
        )
        explicit_zero = rom.lookup(3)
        hole = rom.lookup(0)

        self.assertEqual(
            (explicit_zero.value, explicit_zero.present, explicit_zero.source),
            (0, True, 1),
        )
        self.assertEqual(
            (hole.value, hole.present, hole.source),
            (0, False, SOURCE_HOLE),
        )

    def test_revocation_is_a_source_owned_tombstone(self):
        rom = calibration_rom()
        revoked = rom.lookup(1157, 1)
        old_value = rom.lookup(1157, 0)

        self.assertEqual(
            (revoked.value, revoked.present, revoked.source),
            (0, False, 2),
        )
        self.assertEqual(
            (old_value.value, old_value.present, old_value.source),
            (190, True, 1),
        )

    def test_overlapping_ranges_use_declared_precedence_without_covering_holes(self):
        base = SparseLayer(
            "base",
            {10: 7, 11: 9, 12: 8, 13: 5},
            ranges=(SparseRange(20, 22, value=4),),
            source_id=1,
        )
        revision = SparseLayer(
            "revision",
            {
                11: SparseEntry.zero(11),
                12: SparseEntry.revoked(12),
            },
            ranges=(SparseRange(20, 22, value=0, active=False),),
            source_id=2,
        )
        rom = SparseVersionedRom(
            bitwidth=8,
            addrwidth=5,
            layers=(base, revision),
            views={0: (0,), 1: (1, 0)},
        )

        expected_version_zero = {
            10: (7, True, 1),
            11: (9, True, 1),
            12: (8, True, 1),
            13: (5, True, 1),
            20: (4, True, 1),
            21: (4, True, 1),
            22: (4, True, 1),
            23: (0, False, 0),
        }
        expected_version_one = {
            10: (7, True, 1),
            11: (0, True, 2),
            12: (0, False, 2),
            13: (5, True, 1),
            20: (0, False, 2),
            21: (0, False, 2),
            22: (0, False, 2),
            23: (0, False, 0),
        }
        for version, expected in (
            (0, expected_version_zero),
            (1, expected_version_one),
        ):
            for address, result_tuple in expected.items():
                with self.subTest(version=version, address=address):
                    result = rom.lookup(address, version)
                    self.assertEqual(
                        (result.value, result.present, result.source),
                        result_tuple,
                    )

    def test_constructor_rejects_invalid_declarations(self):
        with self.assertRaises(pyrtl.PyrtlError):
            SparseVersionedRom(8, 2, (SparseLayer("bad", {9: 1}),))
        with self.assertRaises(pyrtl.PyrtlError):
            SparseVersionedRom(3, 2, (SparseLayer("bad", {1: 8}),))
        with self.assertRaises(pyrtl.PyrtlError):
            SparseVersionedRom(8, 2, (SparseLayer("base", {1: 1}),), views={0: (2,)})
        with self.assertRaises(pyrtl.PyrtlError):
            SparseVersionedRom(
                8,
                2,
                (SparseLayer("base", {1: 1}, source_id=16),),
                source_width=2,
            )

    def test_function_constructor_returns_same_model(self):
        rom = sparse_versioned_rom(
            8,
            4,
            (SparseLayer("base", {2: 25}),),
            views={0: (0,)},
        )
        self.assertEqual(rom.lookup(2), (25, True, 1, "base"))


class TestSparseHardwareSimulation(unittest.TestCase):
    def test_calibration_waveform_matches_software_reference(self):
        rom, simulation = build_single_port_design()
        for address, version, value, present, source in CALIBRATION_VECTORS:
            with self.subTest(address=address, version=version):
                actual = inspect_single_port(simulation, address, version)
                self.assertEqual(actual, (value, int(present), source))

                reference = rom.lookup(address, version)
                self.assertEqual(
                    actual,
                    (reference.value, int(reference.present), reference.source),
                )

    def test_two_ports_simultaneously_observe_independent_versions(self):
        pyrtl.reset_working_block()
        rom = calibration_rom()
        old_address = pyrtl.Input(11, "old_addr")
        old_version = pyrtl.Input(1, "old_version")
        new_address = pyrtl.Input(11, "new_addr")
        new_version = pyrtl.Input(1, "new_version")
        output_readout(rom.read(old_address, old_version), "old")
        output_readout(rom.read(new_address, new_version), "new")
        simulation = pyrtl.FastSimulation()

        paired_rows = [
            ((3, 0), (17, 1)),
            ((17, 0), (1157, 1)),
            ((1157, 0), (1788, 1)),
            ((1789, 0), (1789, 1)),
            ((0, 0), (17, 1)),
        ]
        for (old_address_value, old_version_value), (
            new_address_value,
            new_version_value,
        ) in paired_rows:
            simulation.step(
                {
                    "old_addr": old_address_value,
                    "old_version": old_version_value,
                    "new_addr": new_address_value,
                    "new_version": new_version_value,
                }
            )
            old_result = rom.lookup(old_address_value, old_version_value)
            new_result = rom.lookup(new_address_value, new_version_value)
            self.assertEqual(
                (
                    simulation.inspect("old_data"),
                    simulation.inspect("old_valid"),
                    simulation.inspect("old_source"),
                ),
                (
                    old_result.value,
                    int(old_result.present),
                    old_result.source,
                ),
            )
            self.assertEqual(
                (
                    simulation.inspect("new_data"),
                    simulation.inspect("new_valid"),
                    simulation.inspect("new_source"),
                ),
                (
                    new_result.value,
                    int(new_result.present),
                    new_result.source,
                ),
            )

    def test_one_stalled_port_does_not_block_other_port(self):
        pyrtl.reset_working_block()
        rom = calibration_rom()
        active_address = pyrtl.Input(11, "active_addr")
        active_version = pyrtl.Input(1, "active_version")
        held_address = pyrtl.Input(11, "held_addr")
        held_version = pyrtl.Input(1, "held_version")
        output_readout(rom.read(active_address, active_version), "active")
        output_readout(rom.read(held_address, held_version), "held")
        simulation = pyrtl.FastSimulation()

        for active_address_value, active_version_value, *_ in CALIBRATION_VECTORS:
            simulation.step(
                {
                    "active_addr": active_address_value,
                    "active_version": active_version_value,
                    "held_addr": 1788,
                    "held_version": 1,
                }
            )
            self.assertEqual(
                (
                    simulation.inspect("held_data"),
                    simulation.inspect("held_valid"),
                    simulation.inspect("held_source"),
                ),
                (167, 1, 1),
            )
            active = rom.lookup(active_address_value, active_version_value)
            self.assertEqual(
                (
                    simulation.inspect("active_data"),
                    simulation.inspect("active_valid"),
                    simulation.inspect("active_source"),
                ),
                (active.value, int(active.present), active.source),
            )

    def test_fixed_version_ports_are_specialized_and_independent(self):
        pyrtl.reset_working_block()
        rom = calibration_rom()
        old_address = pyrtl.Input(11, "old_addr")
        new_address = pyrtl.Input(11, "new_addr")
        output_readout(rom.read(old_address, 0), "old")
        output_readout(rom.read(new_address, 1), "new")
        simulation = pyrtl.FastSimulation()

        for old_address_value, new_address_value in (
            (17, 17),
            (1157, 1157),
            (1788, 1788),
            (3, 3),
            (0, 1789),
        ):
            simulation.step(
                {"old_addr": old_address_value, "new_addr": new_address_value}
            )
            old_result = rom.lookup(old_address_value, 0)
            new_result = rom.lookup(new_address_value, 1)
            self.assertEqual(
                (simulation.inspect("old_data"), simulation.inspect("old_valid")),
                (old_result.value, int(old_result.present)),
            )
            self.assertEqual(
                (simulation.inspect("new_data"), simulation.inspect("new_valid")),
                (new_result.value, int(new_result.present)),
            )


    def test_exhaustive_small_space_hardware_matches_reference(self):
        base = SparseLayer(
            "base",
            {10: 7, 11: 9, 12: 8, 13: 5},
            ranges=(SparseRange(20, 22, value=4),),
            source_id=1,
        )
        revision = SparseLayer(
            "revision",
            {
                11: SparseEntry.zero(11),
                12: SparseEntry.revoked(12),
            },
            ranges=(SparseRange(20, 22, value=0, active=False),),
            source_id=2,
        )
        rom = SparseVersionedRom(
            bitwidth=8,
            addrwidth=5,
            layers=(base, revision),
            views={0: (0,), 1: (1, 0)},
        )

        pyrtl.reset_working_block()
        address = pyrtl.Input(5, "addr")
        version = pyrtl.Input(1, "version")
        output_readout(rom.read(address, version), "read")
        simulation = pyrtl.FastSimulation()

        for version_code in (0, 1):
            for address_value in range(1 << 5):
                simulation.step({"addr": address_value, "version": version_code})
                reference = rom.lookup(address_value, version_code)
                self.assertEqual(
                    (
                        simulation.inspect("read_data"),
                        simulation.inspect("read_valid"),
                        simulation.inspect("read_source"),
                    ),
                    (
                        reference.value,
                        int(reference.present),
                        reference.source,
                    ),
                    msg=f"address={address_value} version={version_code}",
                )


class TestSparseVerilogAndScale(unittest.TestCase):
    def generate_design(self, addrwidth):
        pyrtl.reset_working_block()
        rom = calibration_rom(addrwidth=addrwidth)
        address = pyrtl.Input(addrwidth, "addr")
        version = pyrtl.Input(1, "version")
        output_readout(rom.read(address, version), "read")
        block = pyrtl.working_block()
        net_count = len(block.logic)
        buffer = io.StringIO()
        pyrtl.output_to_verilog(buffer)
        return buffer.getvalue(), net_count

    def test_generated_verilog_has_no_full_address_array(self):
        verilog, _ = self.generate_design(11)
        self.assertNotIn("Read-only memory data", verilog)
        self.assertNotIn("RomBlock", verilog)
        self.assertNotIn("reg [7:0] read", verilog)
        self.assertIn("read_valid", verilog)
        self.assertIn("read_source", verilog)

    def test_four_times_address_capacity_grows_output_under_twenty_percent(self):
        small_verilog, small_nets = self.generate_design(11)
        large_verilog, large_nets = self.generate_design(13)

        self.assertEqual(small_nets, large_nets)
        growth = (len(large_verilog) - len(small_verilog)) / len(small_verilog)
        self.assertLess(growth, 0.20)
        self.assertLess(len(large_verilog), 1.20 * len(small_verilog))


if __name__ == "__main__":
    unittest.main()
