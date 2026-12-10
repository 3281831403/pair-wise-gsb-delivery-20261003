import shutil
import subprocess
import re
from pathlib import Path

import pytest
from myhdl import Simulation, Signal, intbv, instance, delay

from thermometer_level_decoder import (
    DIAG_GAP_CORRECTED,
    DIAG_ISOLATED_HIGH_CORRECTED,
    DIAG_LEGAL_FULL,
    DIAG_LEGAL_THERMOMETER,
    DIAG_LEGAL_ZERO,
    DIAG_UNCERTAIN_ADJACENT_GAP,
    DIAG_UNCERTAIN_DUAL,
    STATUS_CORRECTED,
    STATUS_OK,
    STATUS_UNCERTAIN,
    ThermometerLevelDecoder,
    classify_thermometer,
    thermometer_classifier,
    convert_design,
)


ROOT = Path(__file__).resolve().parent


def make_output_signals(width):
    level_width = (width + 1).bit_length()
    position_width = max(4, width.bit_length())
    return {
        "level": Signal(intbv(0)[level_width:]),
        "raw_level": Signal(intbv(0)[level_width:]),
        "top_level": Signal(intbv(0)[level_width:]),
        "status": Signal(intbv(0)[3:]),
        "diagnostic": Signal(intbv(0)[4:]),
        "fault_position": Signal(intbv(0)[position_width:]),
        "candidate_a": Signal(intbv(0)[level_width:]),
        "candidate_b": Signal(intbv(0)[level_width:]),
        "corrected": Signal(bool(0)),
        "uncertain": Signal(bool(0)),
        "legal": Signal(bool(0)),
    }


def snapshot(outputs):
    return tuple(
        int(outputs[name])
        for name in (
            "level",
            "raw_level",
            "top_level",
            "status",
            "diagnostic",
            "fault_position",
            "candidate_a",
            "candidate_b",
            "corrected",
            "uncertain",
            "legal",
        )
    )


def test_canonical_equal_popcount_shapes_have_different_diagnostics():
    gap = classify_thermometer(0x1B, 8)
    isolated = classify_thermometer(0x87, 8)

    assert gap.raw_level == isolated.raw_level == 4
    assert gap.level == 5
    assert isolated.level == 3
    assert gap.status == isolated.status == STATUS_CORRECTED
    assert gap.diagnostic == DIAG_GAP_CORRECTED
    assert isolated.diagnostic == DIAG_ISOLATED_HIGH_CORRECTED
    assert gap.diagnostic != isolated.diagnostic
    assert gap.fault_position == 2
    assert isolated.fault_position == 7
    assert gap.candidate_a == 5
    assert isolated.candidate_a == 3


def test_friendly_entrypoint_reexports_same_pipeline():
    import thermometer_decoder as friendly

    result = friendly.decode(0x87, 8)
    assert result.diagnostic == DIAG_ISOLATED_HIGH_CORRECTED
    assert friendly.ThermometerDecoder is ThermometerLevelDecoder


@pytest.mark.parametrize("width", [8, 9, 10, 11, 12, 13, 14, 15, 16])
def test_all_legal_thermometer_codes_are_exact(width):
    for level in range(width + 1):
        value = (1 << level) - 1
        result = classify_thermometer(value, width)
        assert result.legal is True
        assert result.status == STATUS_OK
        assert result.level == level
        assert result.raw_level == level
        assert result.top_level == level
        if level == 0:
            assert result.diagnostic == DIAG_LEGAL_ZERO
        elif level == width:
            assert result.diagnostic == DIAG_LEGAL_FULL
        else:
            assert result.diagnostic == DIAG_LEGAL_THERMOMETER


@pytest.mark.parametrize("width,expected_counts", [
    (8, {0: 1, 1: 1, 2: 7, 3: 21, 4: 15, 5: 21, 6: 7, 7: 183}),
    (16, {0: 1, 1: 1, 2: 15, 3: 105, 4: 91, 5: 105, 6: 15, 7: 65203}),
])
def test_exhaustive_shape_policy(width, expected_counts):
    counts = {diagnostic: 0 for diagnostic in range(8)}
    for value in range(1 << width):
        result = classify_thermometer(value, width)
        counts[result.diagnostic] += 1

        assert 0 <= result.level <= width
        assert result.raw_level == value.bit_count()
        assert result.top_level == (value.bit_length() if value else 0)
        if result.legal:
            assert result.status == STATUS_OK
            assert value == (1 << result.level) - 1
        elif result.corrected:
            assert result.status == STATUS_CORRECTED
            assert result.uncertain is False
            legal_code = (1 << result.level) - 1
            assert (value ^ legal_code).bit_count() == 1
        else:
            assert result.status == STATUS_UNCERTAIN
            assert result.uncertain is True
            assert result.corrected is False

    assert counts == expected_counts


@pytest.mark.parametrize("width", [8, 16])
def test_single_missing_bit_taxonomy(width):
    for true_level in range(1, width + 1):
        legal_code = (1 << true_level) - 1
        for gap_position in range(true_level):
            observed = legal_code ^ (1 << gap_position)
            result = classify_thermometer(observed, width)

            if gap_position == true_level - 1:
                assert result.legal is True
                assert result.level == true_level - 1
            elif gap_position == true_level - 2:
                assert result.diagnostic == DIAG_UNCERTAIN_DUAL
                assert result.uncertain is True
            else:
                assert result.diagnostic == DIAG_GAP_CORRECTED
                assert result.level == true_level
                assert result.raw_level == true_level - 1
                assert result.fault_position == gap_position


@pytest.mark.parametrize("width", [8, 16])
def test_single_isolated_high_taxonomy(width):
    for base_level in range(width):
        base_code = (1 << base_level) - 1
        for high_position in range(base_level, width):
            observed = base_code | (1 << high_position)
            result = classify_thermometer(observed, width)

            if high_position == base_level:
                assert result.legal is True
                assert result.level == base_level + 1
            elif high_position == base_level + 1:
                assert result.diagnostic == DIAG_UNCERTAIN_DUAL
            elif high_position == base_level + 2:
                assert result.diagnostic == DIAG_UNCERTAIN_ADJACENT_GAP
            else:
                assert result.diagnostic == DIAG_ISOLATED_HIGH_CORRECTED
                assert result.level == base_level
                assert result.fault_position == high_position
                assert result.raw_level == base_level + 1


@pytest.mark.parametrize("value,width", [
    (0xE7, 8),
    (0x19, 8),
    (0x04, 8),
    (0xFC, 8),
    (0x27, 8),
    (0x09, 8),
    (0x9FFF, 16),
])
def test_adjacent_missing_or_edge_pair_is_uncertain(value, width):
    result = classify_thermometer(value, width)
    assert result.status == STATUS_UNCERTAIN
    assert result.uncertain is True
    assert result.diagnostic == DIAG_UNCERTAIN_ADJACENT_GAP


@pytest.mark.parametrize("value,width,candidate_a,candidate_b", [
    (0xBF, 8, 6, 8),
    (0x02, 8, 0, 2),
    (0x2F, 8, 4, 6),
    (0xBFFF, 16, 14, 16),
])
def test_dual_interpretation_is_uncertain(value, width, candidate_a, candidate_b):
    result = classify_thermometer(value, width)
    assert result.diagnostic == DIAG_UNCERTAIN_DUAL
    assert result.candidate_a == candidate_a
    assert result.candidate_b == candidate_b


def test_rtl_comb_classifier_matches_python_exhaustive_w8():
    width = 8
    bits = Signal(intbv(0)[width:])
    outputs = make_output_signals(width)
    dut = thermometer_classifier(
        width,
        bits,
        outputs["level"],
        outputs["raw_level"],
        outputs["top_level"],
        outputs["status"],
        outputs["diagnostic"],
        outputs["fault_position"],
        outputs["candidate_a"],
        outputs["candidate_b"],
        outputs["corrected"],
        outputs["uncertain"],
        outputs["legal"],
    )
    observed = []

    @instance
    def stimulus():
        yield delay(1)
        for value in range(1 << width):
            bits.next = value
            yield delay(1)
            observed.append(snapshot(outputs))

    simulation = Simulation(dut, stimulus)
    simulation.run(quiet=1)

    assert len(observed) == 1 << width
    names = (
        "level", "raw_level", "top_level", "status", "diagnostic",
        "fault_position", "candidate_a", "candidate_b",
        "corrected", "uncertain", "legal",
    )
    for value, rtl_tuple in enumerate(observed):
        expected = classify_thermometer(value, width)
        python_tuple = (
            expected.level,
            expected.raw_level,
            expected.top_level,
            expected.status,
            expected.diagnostic,
            expected.fault_position,
            expected.candidate_a,
            expected.candidate_b,
            expected.corrected,
            expected.uncertain,
            expected.legal,
        )
        assert rtl_tuple == python_tuple, (value, names, rtl_tuple, python_tuple)


def run_pipeline(width, values, out_ready_always=True, duration=None):
    clk = Signal(bool(0))
    reset = Signal(bool(1))
    in_valid = Signal(bool(0))
    in_ready = Signal(bool(0))
    bits = Signal(intbv(0)[width:])
    out_valid = Signal(bool(0))
    out_ready = Signal(bool(1) if out_ready_always else bool(0))
    outputs = make_output_signals(width)
    samples = []

    dut = ThermometerLevelDecoder(
        width,
        clk,
        reset,
        in_valid,
        in_ready,
        bits,
        out_valid,
        out_ready,
        outputs["level"],
        outputs["raw_level"],
        outputs["top_level"],
        outputs["status"],
        outputs["diagnostic"],
        outputs["fault_position"],
        outputs["candidate_a"],
        outputs["candidate_b"],
        outputs["corrected"],
        outputs["uncertain"],
        outputs["legal"],
    )

    @instance
    def clock_generator():
        for _ in range(len(values) + 24):
            yield delay(5)
            clk.next = not clk

    @instance
    def driver():
        reset.next = True
        in_valid.next = False
        out_ready.next = bool(out_ready_always)
        yield delay(12)
        reset.next = False
        yield clk.negedge
        for value in values:
            bits.next = value
            in_valid.next = True
            yield clk.negedge
        in_valid.next = False
        bits.next = 0
        yield delay(40)

    @instance
    def monitor():
        while True:
            yield clk.posedge
            yield delay(1)
            samples.append((
                int(out_valid),
                int(in_ready),
                snapshot(outputs),
            ))

    if duration is None:
        duration = (len(values) + 18) * 10 + 80
    simulation = Simulation(dut, clock_generator, driver, monitor)
    try:
        simulation.run(duration=duration, quiet=1)
    finally:
        simulation.quit()
    return samples


def test_pipeline_has_three_cycle_latency_and_one_result_per_cycle():
    width = 8
    values = [0x00, 0xFF, 0x0F, 0x1B, 0x87, 0xE7, 0xBF, 0x55]
    samples = run_pipeline(width, values, out_ready_always=True)
    valid = [(sample[2], sample[0]) for sample in samples if sample[0]]
    assert len(valid) == len(values)

    for value, (rtl_output, valid_flag) in zip(values, valid):
        expected = classify_thermometer(value, width)
        assert valid_flag == 1
        assert rtl_output == (
            expected.level,
            expected.raw_level,
            expected.top_level,
            expected.status,
            expected.diagnostic,
            expected.fault_position,
            expected.candidate_a,
            expected.candidate_b,
            expected.corrected,
            expected.uncertain,
            expected.legal,
        )

    first_valid_index = next(index for index, sample in enumerate(samples) if sample[0])
    first_output_index = next(
        index for index, sample in enumerate(samples)
        if index >= first_valid_index and sample[0] and sample[2][0] == classify_thermometer(values[0], width).level
    )
    assert first_output_index >= 3


def test_held_output_is_not_overwritten_by_new_input():
    width = 8
    first_value = 0x1B
    later_values = [0x87, 0xE7, 0xBF, 0xFF, 0x0F]
    samples = run_pipeline(
        width,
        [first_value] + later_values,
        out_ready_always=False,
        duration=260,
    )

    valid_samples = [sample for sample in samples if sample[0]]
    assert valid_samples
    first_snapshot = valid_samples[0][2]
    expected_first = classify_thermometer(first_value, width)
    assert first_snapshot[:7] == (
        expected_first.level,
        expected_first.raw_level,
        expected_first.top_level,
        expected_first.status,
        expected_first.diagnostic,
        expected_first.fault_position,
        expected_first.candidate_a,
    )

    held = [sample for sample in valid_samples if sample[1] == 0]
    assert len(held) >= 10
    for out_valid, in_ready, output in held:
        assert out_valid == 1
        assert in_ready == 0
        assert output == first_snapshot


def test_continuous_legal_samples_keep_one_result_per_cycle():
    width = 8
    values = [(1 << level) - 1 for level in range(width + 1)]
    samples = run_pipeline(width, values, out_ready_always=True)
    valid = [sample[2] for sample in samples if sample[0]]

    assert len(valid) == len(values)
    for level, output in zip(range(width + 1), valid):
        assert output[0] == level
        assert output[1] == level
        assert output[3] == STATUS_OK
        assert output[10] == 1


@pytest.mark.skipif(shutil.which("yosys") is None, reason="Yosys is required for resource check")
def test_generated_verilog_resource_ratio_and_no_check_errors(tmp_path):
    generated = convert_design(widths=(8, 16), output_directory=str(tmp_path / "rtl"))
    assert len(generated) == 2

    cell_counts = {}
    for width, path in zip((8, 16), generated):
        log_path = tmp_path / f"yosys_w{width}.log"
        command = [
            "yosys",
            "-p",
            f"read_verilog -sv {path.as_posix()}; hierarchy -top {path.stem}; "
            "proc; synth -flatten -noabc; stat; check",
        ]
        result = subprocess.run(command, capture_output=True, text=True, cwd=ROOT, timeout=120)
        log_path.write_text(result.stdout + result.stderr, encoding="utf-8")
        assert result.returncode == 0, log_path.read_text(encoding="utf-8")[-4000:]
        log = log_path.read_text(encoding="utf-8")
        assert "Found and reported 0 problems" in log
        cell_matches = re.findall(r"^\s*(\d+)\s+cells\s*$", log, flags=re.MULTILINE)
        assert cell_matches, log[-4000:]
        cell_counts[width] = int(cell_matches[0])

    ratio = cell_counts[16] / cell_counts[8]
    assert ratio <= 3.0, cell_counts
