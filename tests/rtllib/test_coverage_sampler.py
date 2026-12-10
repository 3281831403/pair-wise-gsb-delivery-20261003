import random
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import pytest

import pyrtl
from pyrtl.rtllib.coverage_sampler import (
    READ_CONSUMED,
    READ_NEVER_OBSERVED,
    READ_PENDING,
    CoverageSamplerModel,
    CoverageSamplerOutputs,
    build_coverage_sampler,
    write_verilog,
)


class CoverageSamplerHarness:
    def __init__(self, num_channels: int = 8, count_width: int = 16) -> None:
        self.num_channels = num_channels
        self.ports = build_coverage_sampler(
            num_channels, count_width=count_width
        )
        self.sim = pyrtl.Simulation(block=self.ports.block, tracer=None)
        self.model = CoverageSamplerModel(num_channels, count_width)

    def cycle(self, **overrides: int) -> CoverageSamplerOutputs:
        values = {
            "reset": 0,
            "sample_valid": 0,
            "sample_addr": 0,
            "channel_mask": 0,
            "read_valid": 0,
            "read_addr": 0,
        }
        values.update(overrides)

        inputs = {
            self.ports.reset: values["reset"],
            self.ports.sample_valid: values["sample_valid"],
            self.ports.sample_addr: values["sample_addr"],
            self.ports.channel_mask: values["channel_mask"],
            self.ports.read_valid: values["read_valid"],
            self.ports.read_addr: values["read_addr"],
        }
        self.sim.step(inputs)

        actual = CoverageSamplerOutputs(
            coverage=self.sim.inspect(self.ports.coverage),
            history=self.sim.inspect(self.ports.history),
            read_data=self.sim.inspect(self.ports.read_data),
            read_status=self.sim.inspect(self.ports.read_status),
            sample_accepted=self.sim.inspect(self.ports.sample_accepted),
            masked_sample=self.sim.inspect(self.ports.masked_sample),
            all_masked=self.sim.inspect(self.ports.all_masked),
            observation_count=self.sim.inspect(self.ports.observation_count),
            masked_count=self.sim.inspect(self.ports.masked_count),
        )
        expected = self.model.step(**values)
        assert actual == expected, f"mismatch for {values=}: {actual=} {expected=}"
        return actual


class TestCoverageSampler(unittest.TestCase):
    def setUp(self) -> None:
        pyrtl.reset_working_block()

    def test_eight_channel_demo_lights_each_coverage_bit(self) -> None:
        harness = CoverageSamplerHarness(8)
        mask = 0xFF
        harness.cycle(reset=1, channel_mask=mask)

        for address in range(8):
            sample_output = harness.cycle(
                sample_valid=1,
                sample_addr=address,
                channel_mask=mask,
            )
            self.assertEqual(sample_output.sample_accepted, 1)

            settled = harness.cycle(channel_mask=mask, read_addr=address)
            expected_coverage = (1 << (address + 1)) - 1
            self.assertEqual(settled.coverage, expected_coverage)
            self.assertEqual(settled.history, expected_coverage)
            self.assertEqual(settled.observation_count, address + 1)
            self.assertEqual(settled.read_data, 1)
            self.assertEqual(settled.read_status, READ_PENDING)

        final = harness.cycle(channel_mask=mask, read_addr=7)
        self.assertEqual(final.coverage, 0xFF)
        self.assertEqual(final.history, 0xFF)
        self.assertEqual(final.observation_count, 8)
        self.assertEqual(final.masked_count, 0)

    def test_sixteen_channels_meet_one_cycle_latency(self) -> None:
        harness = CoverageSamplerHarness(16)
        mask = 0xFFFF
        harness.cycle(reset=1, channel_mask=mask)

        for address in range(16):
            harness.cycle(
                sample_valid=1,
                sample_addr=address,
                channel_mask=mask,
            )
            settled = harness.cycle(channel_mask=mask)
            self.assertTrue(settled.coverage & (1 << address))
            self.assertEqual(settled.observation_count, address + 1)

        self.assertEqual(harness.model.pending, [1] * 16)

    def test_masked_history_is_not_retroactively_accepted(self) -> None:
        harness = CoverageSamplerHarness(8)
        harness.cycle(reset=1, channel_mask=0x01)

        masked_sample = harness.cycle(
            sample_valid=1,
            sample_addr=1,
            channel_mask=0x01,
        )
        self.assertEqual(masked_sample.sample_accepted, 0)
        self.assertEqual(masked_sample.masked_sample, 1)

        settled_masked = harness.cycle(channel_mask=0x01)
        self.assertEqual(settled_masked.coverage, 0)
        self.assertEqual(settled_masked.history, 0)
        self.assertEqual(settled_masked.observation_count, 0)
        self.assertEqual(settled_masked.masked_count, 1)

        harness.cycle(channel_mask=0xFF)
        reopened = harness.cycle(channel_mask=0xFF)
        self.assertEqual(reopened.coverage, 0)
        self.assertEqual(reopened.history, 0)
        self.assertEqual(reopened.observation_count, 0)

        harness.cycle(sample_valid=1, sample_addr=1, channel_mask=0xFF)
        accepted = harness.cycle(channel_mask=0xFF)
        self.assertEqual(accepted.coverage, 0x02)
        self.assertEqual(accepted.history, 0x02)
        self.assertEqual(accepted.observation_count, 1)
        self.assertEqual(accepted.masked_count, 1)

    def test_read_consumes_one_bit_and_race_new_sample_other_channel(self) -> None:
        harness = CoverageSamplerHarness(8)
        mask = 0xFF
        harness.cycle(reset=1, channel_mask=mask)
        harness.cycle(sample_valid=1, sample_addr=0, channel_mask=mask)
        harness.cycle(channel_mask=mask, read_addr=0)

        race = harness.cycle(
            read_valid=1,
            read_addr=0,
            sample_valid=1,
            sample_addr=1,
            channel_mask=mask,
        )
        self.assertEqual(race.coverage, 0x01)
        self.assertEqual(race.read_data, 1)
        self.assertEqual(race.read_status, READ_PENDING)

        after_race = harness.cycle(channel_mask=mask, read_addr=0)
        self.assertEqual(after_race.coverage, 0x02)
        self.assertEqual(after_race.history, 0x03)
        self.assertEqual(after_race.read_data, 0)
        self.assertEqual(after_race.read_status, READ_CONSUMED)
        self.assertEqual(after_race.observation_count, 2)

        new_channel = harness.cycle(channel_mask=mask, read_addr=1)
        self.assertEqual(new_channel.read_data, 1)
        self.assertEqual(new_channel.read_status, READ_PENDING)

    def test_same_cycle_read_and_observation_renews_snapshot(self) -> None:
        harness = CoverageSamplerHarness(8)
        mask = 0xFF
        harness.cycle(reset=1, channel_mask=mask)
        harness.cycle(sample_valid=1, sample_addr=0, channel_mask=mask)
        harness.cycle(channel_mask=mask, read_addr=0)

        race = harness.cycle(
            read_valid=1,
            read_addr=0,
            sample_valid=1,
            sample_addr=0,
            channel_mask=mask,
        )
        self.assertEqual(race.read_status, READ_PENDING)

        renewed = harness.cycle(channel_mask=mask, read_addr=0)
        self.assertEqual(renewed.coverage, 0x01)
        self.assertEqual(renewed.read_data, 1)
        self.assertEqual(renewed.read_status, READ_PENDING)
        self.assertEqual(renewed.observation_count, 2)

        read_old = harness.cycle(
            read_valid=1, read_addr=0, channel_mask=mask
        )
        self.assertEqual(read_old.read_status, READ_PENDING)
        consumed = harness.cycle(channel_mask=mask, read_addr=0)
        self.assertEqual(consumed.coverage, 0)
        self.assertEqual(consumed.read_data, 0)
        self.assertEqual(consumed.read_status, READ_CONSUMED)
        self.assertEqual(consumed.history, 0x01)

        for _ in range(4):
            repeated = harness.cycle(
                read_valid=1, read_addr=0, channel_mask=0
            )
            self.assertEqual(repeated.read_status, READ_CONSUMED)
            self.assertEqual(repeated.coverage, 0)
            self.assertEqual(repeated.observation_count, 2)
            self.assertEqual(repeated.masked_count, 0)
            self.assertEqual(repeated.all_masked, 1)

        paused = harness.cycle(channel_mask=0xFF, read_addr=0)
        self.assertEqual(paused.read_status, READ_CONSUMED)
        self.assertEqual(paused.observation_count, 2)

    def test_zero_consumed_all_masked_and_never_observed_are_distinct(self) -> None:
        harness = CoverageSamplerHarness(8)
        harness.cycle(reset=1, channel_mask=0)

        all_masked = harness.cycle(channel_mask=0, read_addr=3)
        self.assertEqual(all_masked.all_masked, 1)
        self.assertEqual(all_masked.coverage, 0)
        self.assertEqual(all_masked.history, 0)
        self.assertEqual(all_masked.read_status, READ_NEVER_OBSERVED)

        never_observed = harness.cycle(channel_mask=0xFF, read_addr=3)
        self.assertEqual(never_observed.all_masked, 0)
        self.assertEqual(never_observed.coverage, 0)
        self.assertEqual(never_observed.history, 0)
        self.assertEqual(never_observed.read_status, READ_NEVER_OBSERVED)

        harness.cycle(sample_valid=1, sample_addr=3, channel_mask=0xFF)
        pending = harness.cycle(channel_mask=0xFF, read_addr=3)
        self.assertEqual(pending.coverage, 0x08)
        self.assertEqual(pending.read_status, READ_PENDING)

        harness.cycle(read_valid=1, read_addr=3, channel_mask=0xFF)
        consumed_zero = harness.cycle(channel_mask=0xFF, read_addr=3)
        self.assertEqual(consumed_zero.coverage, 0)
        self.assertEqual(consumed_zero.history, 0x08)
        self.assertEqual(consumed_zero.read_data, 0)
        self.assertEqual(consumed_zero.read_status, READ_CONSUMED)

    def test_randomized_cycles_match_reference_model(self) -> None:
        for num_channels in (8, 16):
            for seed in (130, 20261210):
                with self.subTest(num_channels=num_channels, seed=seed):
                    harness = CoverageSamplerHarness(num_channels)
                    rng = random.Random(seed * 100 + num_channels)
                    full_mask = (1 << num_channels) - 1

                    for cycle_index in range(300):
                        reset = (
                            1 if cycle_index == 0 or rng.random() < 0.01 else 0
                        )
                        if rng.random() < 0.85:
                            channel_mask = rng.randrange(1 << num_channels)
                        else:
                            channel_mask = rng.choice([0, full_mask])
                        harness.cycle(
                            reset=reset,
                            sample_valid=rng.randrange(2),
                            sample_addr=rng.randrange(num_channels),
                            channel_mask=channel_mask,
                            read_valid=rng.randrange(2),
                            read_addr=rng.randrange(num_channels),
                        )


def _run_yosys(verilog_path: Path, top: str, script_path: Path) -> str:
    yosys = shutil.which("yosys")
    if yosys is None:
        pytest.skip("yosys is not available on PATH")
    script_path.write_text(
        "\n".join(
            [
                f"read_verilog {verilog_path.as_posix()}",
                f"synth -top {top} -noabc",
            ]
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [yosys, "-s", str(script_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _cell_counts(yosys_output: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for count_text, cell_name in re.findall(
        r"^\s*(\d+)\s+(\$[A-Za-z0-9_]+)\s*$", yosys_output, re.MULTILINE
    ):
        counts[cell_name] = counts.get(cell_name, 0) + int(count_text)
    return counts


def test_generated_verilog_synthesizes_without_latches_and_scales(tmp_path: Path):
    outputs = {}
    for num_channels in (8, 16):
        ports = build_coverage_sampler(num_channels)
        verilog_path = write_verilog(
            ports,
            tmp_path / f"coverage_sampler_{num_channels}.v",
        )
        assert verilog_path is not None
        verilog_text = verilog_path.read_text(encoding="utf-8")
        top = f"coverage_sampler_{num_channels}"
        assert f"module {top}(" in verilog_text
        assert "always @(posedge clk)" in verilog_text

        yosys_output = _run_yosys(
            verilog_path,
            top,
            tmp_path / f"synth_{num_channels}.ys",
        )
        outputs[num_channels] = yosys_output

    counts_8 = _cell_counts(outputs[8])
    counts_16 = _cell_counts(outputs[16])
    total_8 = sum(counts_8.values())
    total_16 = sum(counts_16.values())
    dff_8 = sum(count for name, count in counts_8.items() if "DFF" in name.upper())
    dff_16 = sum(count for name, count in counts_16.items() if "DFF" in name.upper())

    assert total_8 > 0
    assert total_16 > 0
    assert dff_8 == 48
    assert dff_16 == 64
    assert not any("DLATCH" in cell.upper() for cell in counts_8)
    assert not any("DLATCH" in cell.upper() for cell in counts_16)
    assert total_16 / total_8 <= 2.5, (total_8, total_16, counts_8, counts_16)
    assert dff_16 / dff_8 <= 2.5


if __name__ == "__main__":
    unittest.main()
