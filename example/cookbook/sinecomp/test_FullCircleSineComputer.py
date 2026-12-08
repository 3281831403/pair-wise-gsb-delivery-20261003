import math

import pytest
from myhdl import Signal, intbv, always, delay, instance, now, Simulation, StopSimulation

from FullCircleSineComputer import (
    FullCircleSineComputer,
    encode_phase,
    make_phase_signal,
    make_result_signal,
    phase_constants,
    reference_sine_cosine,
)


CLOCK_DELAY = 10


def _build_signals(fraction_bits):
    scale, quarter, half, three_quarter, full = phase_constants(fraction_bits)
    return {
        "scale": scale,
        "quarter": quarter,
        "half": half,
        "three_quarter": three_quarter,
        "full": full,
        "phase": make_phase_signal(fraction_bits),
        "cos_out": make_result_signal(fraction_bits),
        "sin_out": make_result_signal(fraction_bits),
        "quadrant": Signal(intbv(0)[2:]),
        "done": Signal(False),
        "busy": Signal(False),
        "accepted": Signal(False),
        "rejected": Signal(False),
        "start": Signal(False),
        "clock": Signal(bool(0)),
        "reset": Signal(True),
    }


def _run_vectors(fraction_bits, vectors):
    sig = _build_signals(fraction_bits)
    dut = FullCircleSineComputer(
        sig["cos_out"],
        sig["sin_out"],
        sig["quadrant"],
        sig["done"],
        sig["busy"],
        sig["accepted"],
        sig["rejected"],
        sig["phase"],
        sig["start"],
        sig["clock"],
        sig["reset"],
        fraction_bits=fraction_bits,
    )

    @always(delay(CLOCK_DELAY))
    def clockgen():
        sig["clock"].next = not sig["clock"]

    records = []

    @instance
    def checker():
        yield sig["clock"].negedge
        sig["reset"].next = False

        for phase_code in vectors:
            yield sig["clock"].negedge
            drive_time = now()
            sig["phase"].next = phase_code
            sig["start"].next = True

            yield sig["clock"].negedge
            sig["start"].next = False

            yield sig["done"].posedge
            records.append(
                {
                    "phase": int(sig["phase"]),
                    "cos": int(sig["cos_out"]),
                    "sin": int(sig["sin_out"]),
                    "quadrant": int(sig["quadrant"]),
                    "latency": now() - drive_time,
                    "done_time": now(),
                }
            )

        raise StopSimulation

    Simulation(*dut, clockgen, checker).run()
    return records


def _max_errors(records, fraction_bits):
    max_cos = max_sin = 0
    worst = None
    for record in records:
        ref_cos, ref_sin = reference_sine_cosine(record["phase"], fraction_bits)
        err_cos = abs(record["cos"] - ref_cos)
        err_sin = abs(record["sin"] - ref_sin)
        if err_cos + err_sin > (worst[0] + worst[1] if worst else -1):
            worst = (err_cos, err_sin, record["phase"])
        max_cos = max(max_cos, err_cos)
        max_sin = max(max_sin, err_sin)
    return max_cos, max_sin, worst


@pytest.mark.parametrize("fraction_bits", [2, 3, 4, 5, 6])
def test_exhaustive_small_width_full_circle_reference(fraction_bits):
    _, _, _, _, full_circle = phase_constants(fraction_bits)
    records = _run_vectors(fraction_bits, range(full_circle))

    assert len(records) == full_circle
    max_cos, max_sin, worst = _max_errors(records, fraction_bits)
    assert max_cos <= 3, (fraction_bits, max_cos, max_sin, worst)
    assert max_sin <= 3, (fraction_bits, max_cos, max_sin, worst)


def test_default_small_config_all_codes_with_three_lsb_budget():
    fraction_bits = 4
    _, _, _, _, full_circle = phase_constants(fraction_bits)
    records = _run_vectors(fraction_bits, range(full_circle))
    max_cos, max_sin, _ = _max_errors(records, fraction_bits)

    assert max(max_cos, max_sin) <= 3
    quarter = phase_constants(fraction_bits)[1]
    assert all(record["quadrant"] == record["phase"] // quarter
               for record in records)


@pytest.mark.parametrize("fraction_bits", [4, 6])
def test_quadrant_boundaries_and_adjacent_quantization(fraction_bits):
    scale, quarter, half, three_quarter, _ = phase_constants(fraction_bits)
    vectors = [
        0,
        1,
        quarter - 1,
        quarter,
        quarter + 1,
        half - 1,
        half,
        half + 1,
        three_quarter - 1,
        three_quarter,
        three_quarter + 1,
        4 * quarter - 1,
    ]
    records = _run_vectors(fraction_bits, vectors)
    by_phase = {record["phase"]: record for record in records}

    expected_axis = {
        0: (scale, 0, 0),
        quarter: (0, scale, 1),
        half: (-scale, 0, 2),
        three_quarter: (0, -scale, 3),
    }
    for phase_code, expected in expected_axis.items():
        record = by_phase[phase_code]
        assert (record["cos"], record["sin"], record["quadrant"]) == expected

    adjacent = [1, quarter - 1, quarter + 1, half - 1, half + 1,
                three_quarter - 1, three_quarter + 1, 4 * quarter - 1]
    for phase_code in adjacent:
        record = by_phase[phase_code]
        ref_cos, ref_sin = reference_sine_cosine(phase_code, fraction_bits)
        theta = phase_code * math.pi / (2 * quarter)
        assert math.copysign(1, record["cos"]) == math.copysign(1, math.cos(theta))
        assert math.copysign(1, record["sin"]) == math.copysign(1, math.sin(theta))
        assert abs(record["cos"] - ref_cos) <= 3
        assert abs(record["sin"] - ref_sin) <= 3
        assert record["quadrant"] == min(3, phase_code // quarter)


def test_completion_latency_is_quadrant_independent():
    fraction_bits = 4
    _, quarter, half, three_quarter, _ = phase_constants(fraction_bits)
    vectors = [0, quarter, quarter + 3, half, half + 5,
               three_quarter, three_quarter + 7, 4 * quarter - 2]
    records = _run_vectors(fraction_bits, vectors)
    latencies = {record["latency"] for record in records}
    assert len(latencies) == 1, latencies


def test_busy_updates_and_rejected_start_preserve_committed_pair():
    fraction_bits = 4
    sig = _build_signals(fraction_bits)
    _, quarter, half, _, _ = phase_constants(fraction_bits)
    committed_phase = quarter + 7
    rejected_phase_1 = half + 3
    rejected_phase_2 = 3 * quarter - 2

    dut = FullCircleSineComputer(
        sig["cos_out"], sig["sin_out"], sig["quadrant"], sig["done"],
        sig["busy"], sig["accepted"], sig["rejected"], sig["phase"],
        sig["start"], sig["clock"], sig["reset"],
        fraction_bits=fraction_bits,
    )

    @always(delay(CLOCK_DELAY))
    def clockgen():
        sig["clock"].next = not sig["clock"]

    sampled = []

    @always(sig["clock"].negedge)
    def monitor():
        sampled.append(
            (
                now(),
                int(sig["accepted"]),
                int(sig["rejected"]),
                int(sig["busy"]),
                int(sig["done"]),
                int(sig["phase"]),
            )
        )

    result = {}

    @instance
    def checker():
        yield sig["clock"].negedge
        sig["reset"].next = False

        yield sig["clock"].negedge
        sig["phase"].next = committed_phase
        sig["start"].next = True

        yield sig["clock"].negedge
        sig["start"].next = False
        sig["phase"].next = rejected_phase_1

        yield sig["clock"].negedge
        sig["phase"].next = rejected_phase_2
        sig["start"].next = True

        yield sig["clock"].negedge
        sig["start"].next = False
        rejection_sample = int(sig["rejected"])

        yield sig["done"].posedge
        result["committed"] = {
            "phase": committed_phase,
            "cos": int(sig["cos_out"]),
            "sin": int(sig["sin_out"]),
            "quadrant": int(sig["quadrant"]),
        }
        result["rejection_sample"] = rejection_sample

        yield sig["clock"].negedge
        next_phase = 2
        sig["phase"].next = next_phase
        sig["start"].next = True
        yield sig["clock"].negedge
        sig["start"].next = False
        yield sig["done"].posedge
        result["next"] = {
            "phase": int(sig["phase"]),
            "cos": int(sig["cos_out"]),
            "sin": int(sig["sin_out"]),
            "quadrant": int(sig["quadrant"]),
        }
        raise StopSimulation

    Simulation(*dut, clockgen, monitor, checker).run()

    committed_baseline = _run_vectors(fraction_bits, [committed_phase])[0]
    next_baseline = _run_vectors(fraction_bits, [2])[0]

    assert result["rejection_sample"] == 1
    assert any(event[2] == 1 for event in sampled)
    committed = result["committed"]
    ref_cos, ref_sin = reference_sine_cosine(committed_phase, fraction_bits)
    assert committed["quadrant"] == 1
    assert (committed["cos"], committed["sin"], committed["quadrant"]) == (
        committed_baseline["cos"], committed_baseline["sin"],
        committed_baseline["quadrant"],
    )
    assert abs(committed["cos"] - ref_cos) <= 3
    assert abs(committed["sin"] - ref_sin) <= 3

    next_result = result["next"]
    assert next_result["quadrant"] == 0
    assert (next_result["cos"], next_result["sin"], next_result["quadrant"]) == (
        next_baseline["cos"], next_baseline["sin"], next_baseline["quadrant"]
    )


def test_reset_during_calculation_gives_no_false_done():
    fraction_bits = 8
    sig = _build_signals(fraction_bits)
    _, quarter, _, _, _ = phase_constants(fraction_bits)
    target_phase = quarter + 11

    dut = FullCircleSineComputer(
        sig["cos_out"], sig["sin_out"], sig["quadrant"], sig["done"],
        sig["busy"], sig["accepted"], sig["rejected"], sig["phase"],
        sig["start"], sig["clock"], sig["reset"],
        fraction_bits=fraction_bits,
    )

    @always(delay(CLOCK_DELAY))
    def clockgen():
        sig["clock"].next = not sig["clock"]

    observations = []

    @instance
    def checker():
        yield sig["clock"].negedge
        sig["reset"].next = False

        yield sig["clock"].negedge
        sig["phase"].next = target_phase
        sig["start"].next = True
        yield sig["clock"].negedge
        sig["start"].next = False

        for _ in range(4):
            yield sig["clock"].negedge
        sig["reset"].next = True
        yield sig["clock"].negedge
        observations.append(
            (int(sig["done"]), int(sig["busy"]), int(sig["quadrant"]),
             int(sig["cos_out"]), int(sig["sin_out"]))
        )

        for _ in range(4):
            yield sig["clock"].posedge
        observations.append((int(sig["done"]), int(sig["busy"])))

        sig["reset"].next = False
        yield sig["clock"].negedge
        yield sig["clock"].negedge
        sig["phase"].next = 0
        sig["start"].next = True
        yield sig["clock"].negedge
        sig["start"].next = False
        yield sig["done"].posedge
        observations.append((int(sig["done"]), int(sig["cos_out"]),
                             int(sig["sin_out"]), int(sig["quadrant"])))
        raise StopSimulation

    Simulation(*dut, clockgen, checker).run()

    assert observations[0][0] == 0
    assert observations[1] == (0, 0)
    scale = 1 << fraction_bits
    assert observations[2] == (1, scale, 0, 0)
    assert observations[2][1:] == (1 << fraction_bits, 0, 0)


def test_encode_helper_matches_quarter_edges_and_wrap():
    f = 4
    _, quarter, half, three_quarter, full = phase_constants(f)
    assert encode_phase(0.0, f) == 0
    assert encode_phase(math.pi / 2, f) == quarter
    assert encode_phase(math.pi, f) == half
    assert encode_phase(3 * math.pi / 2, f) == three_quarter
    assert encode_phase(2 * math.pi, f) == 0
    assert 0 <= encode_phase(2 * math.pi - 0.01, f) < full
