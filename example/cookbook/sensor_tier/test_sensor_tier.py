import random

import pytest
from myhdl import Signal, StopSimulation, Simulation, delay, intbv

from sensor_tier import (
    TIER_HIGH,
    TIER_INVALID,
    TIER_LOW,
    TIER_MIDDLE,
    classify_tier,
    sensor_tier_classifier,
)


OUTPUT_RECORD_OFFSET = 3


def simulate_cycles(cycles, width=8):
    """Run cycles and return stable monitor records after each rising edge."""
    clk = Signal(0)
    reset = Signal(1)
    sample = Signal(intbv(0)[width:])
    sample_valid = Signal(bool(0))
    lower_threshold = Signal(intbv(0)[width:])
    upper_threshold = Signal(intbv(0)[width:])
    tier = Signal(intbv(TIER_LOW)[2:])
    valid = Signal(bool(0))
    error = Signal(bool(0))
    result_valid = Signal(bool(0))

    dut = sensor_tier_classifier(
        clk,
        reset,
        sample,
        sample_valid,
        lower_threshold,
        upper_threshold,
        tier,
        valid,
        error,
        result_valid,
        width=width,
    )

    records = []

    def clock_generator():
        while True:
            yield delay(5)
            clk.next = not clk

    def monitor():
        while True:
            yield clk.posedge
            yield delay(1)
            records.append(
                (
                    int(tier),
                    bool(valid),
                    bool(error),
                    bool(result_valid),
                )
            )

    def driver():
        reset.next = 1
        sample_valid.next = 0
        yield clk.negedge
        reset.next = 0

        for cycle in cycles:
            sample_value, lower_value, upper_value = cycle[:3]
            accepted = cycle[3] if len(cycle) > 3 else True
            sample.next = sample_value
            lower_threshold.next = lower_value
            upper_threshold.next = upper_value
            sample_valid.next = accepted
            yield clk.negedge

        sample_valid.next = 0
        yield delay(30)
        raise StopSimulation

    simulation = Simulation(dut, clock_generator(), monitor(), driver())
    simulation.run()
    return records


def assert_output(records, cycle_index, sample_value, lower, upper, accepted=True):
    record = records[cycle_index + OUTPUT_RECORD_OFFSET]
    if not accepted:
        assert record[3] == 0
        return

    expected_tier, expected_valid, expected_error = classify_tier(
        sample_value, lower, upper
    )
    assert record == (
        expected_tier,
        expected_valid,
        expected_error,
        True,
    ), (cycle_index, record, (expected_tier, expected_valid, expected_error))


@pytest.mark.parametrize("width", [8, 16])
def test_boundary_and_config_validity(width):
    if width == 8:
        cycles = [
            (9, 10, 20),
            (10, 10, 20),
            (19, 10, 20),
            (20, 10, 20),
            (4, 5, 5),
            (5, 5, 5),
            (6, 5, 5),
            (0, 0, 0),
            (0, 0, 255),
            (255, 0, 255),
            (15, 20, 10),
            (0, 20, 10),
            (255, 20, 10),
        ]
    else:
        cycles = [
            (99, 100, 200),
            (100, 100, 200),
            (199, 100, 200),
            (200, 100, 200),
            (32767, 32768, 32768),
            (32768, 32768, 32768),
            (32769, 32768, 32768),
            (0, 0, 0),
            (0, 0, 65535),
            (65535, 0, 65535),
            (150, 400, 100),
            (0, 400, 100),
            (65535, 400, 100),
        ]

    records = simulate_cycles(cycles, width=width)
    for index, cycle in enumerate(cycles):
        assert_output(records, index, *cycle[:3])


def test_late_upper_update_does_not_pollute_queued_sample():
    cycles = [
        (50, 10, 100),
        (7, 10, 5),
        (3, 1, 5),
        (20, 20, 80),
        (80, 20, 80),
        (150, 100, 200),
        (200, 100, 200),
        (10, 100, 200),
    ]

    records = simulate_cycles(cycles)

    assert records[3] == (TIER_MIDDLE, True, False, True)
    assert records[4] == (TIER_INVALID, False, True, True)
    assert records[5] == (TIER_MIDDLE, True, False, True)

    for index, cycle in enumerate(cycles):
        assert_output(records, index, *cycle)


def test_two_legal_configs_interleaved_have_fixed_latency():
    samples_a = [9, 10, 15, 20]
    samples_b = [99, 100, 150, 200]
    cycles = []
    for index in range(16):
        if index % 2 == 0:
            cycles.append((samples_a[(index // 2) % 4], 10, 20))
        else:
            cycles.append((samples_b[(index // 2) % 4], 100, 200))

    records = simulate_cycles(cycles)

    assert all(record[3] == 0 for record in records[:OUTPUT_RECORD_OFFSET])
    for index, cycle in enumerate(cycles):
        output_index = index + OUTPUT_RECORD_OFFSET
        assert records[output_index][3] == 1
        assert_output(records, index, *cycle)

    single = simulate_cycles([(50, 10, 100)])
    held = (TIER_MIDDLE, True, False)
    assert single[OUTPUT_RECORD_OFFSET] == (*held, True)
    for record in single[OUTPUT_RECORD_OFFSET + 1:OUTPUT_RECORD_OFFSET + 5]:
        assert record[:3] == held
        assert record[3] == 0

    invalid_single = simulate_cycles([(7, 20, 10)])
    held_invalid = (TIER_INVALID, False, True)
    assert invalid_single[OUTPUT_RECORD_OFFSET] == (*held_invalid, True)
    for record in invalid_single[OUTPUT_RECORD_OFFSET + 1:OUTPUT_RECORD_OFFSET + 5]:
        assert record[:3] == held_invalid
        assert record[3] == 0


def test_no_sample_is_distinct_from_invalid_config_and_recovery_is_independent():
    cycles = [
        (0, 20, 10, False),
        (0, 20, 10, False),
        (0, 20, 10, False),
        (15, 20, 10, True),
        (3, 1, 5, True),
    ]

    records = simulate_cycles(cycles)

    for index in range(3):
        record = records[index + OUTPUT_RECORD_OFFSET]
        assert record == (TIER_LOW, False, False, 0)

    assert records[3 + 3] == (TIER_INVALID, False, True, True)
    assert records[4 + 3] == (TIER_MIDDLE, True, False, True)


@pytest.mark.parametrize("width", [8, 16])
def test_randomized_snapshot_sequences_match_reference(width):
    rng = random.Random(76762 + width)
    maximum = 1 << width
    cycles = []
    for _ in range(120):
        sample = rng.randrange(maximum)
        lower = rng.randrange(maximum)
        upper = rng.randrange(maximum)
        kind = rng.randrange(6)
        if kind == 0:
            upper = lower
        elif kind == 1:
            lower, upper = upper, lower
        elif kind == 2:
            lower = 0
            upper = maximum - 1
        cycles.append((sample, lower, upper))

    records = simulate_cycles(cycles, width=width)
    for index, cycle in enumerate(cycles):
        assert_output(records, index, *cycle)
