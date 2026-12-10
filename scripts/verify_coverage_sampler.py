#!/usr/bin/env python3
"""Generate and verify 8/16-channel coverage sampler artifacts.

This script runs the cycle-accurate reference comparison, exports Verilog for
both supported widths, checks syntax with Icarus Verilog when available, and
runs Yosys synthesis without ABC so the check is independent of ABC's temporary
directory behavior.  It writes a JSON resource report and fails if either
variant contains a latch or the 16-to-8 cell growth exceeds 2.5x.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import pyrtl
from coverage_sampler import (
    CoverageSamplerModel,
    build_coverage_sampler,
    write_verilog,
)


def check_functional(num_channels: int, cycles: int = 250) -> None:
    ports = build_coverage_sampler(num_channels)
    sim = pyrtl.Simulation(block=ports.block, tracer=None)
    model = CoverageSamplerModel(num_channels)
    rng = random.Random(910_130 + num_channels)
    full_mask = (1 << num_channels) - 1

    for cycle_index in range(cycles):
        reset = 1 if cycle_index == 0 or rng.random() < 0.01 else 0
        if rng.random() < 0.85:
            channel_mask = rng.randrange(1 << num_channels)
        else:
            channel_mask = rng.choice([0, full_mask])

        kwargs = {
            "reset": reset,
            "sample_valid": rng.randrange(2),
            "sample_addr": rng.randrange(num_channels),
            "channel_mask": channel_mask,
            "read_valid": rng.randrange(2),
            "read_addr": rng.randrange(num_channels),
        }
        sim.step(
            {
                ports.reset: kwargs["reset"],
                ports.sample_valid: kwargs["sample_valid"],
                ports.sample_addr: kwargs["sample_addr"],
                ports.channel_mask: kwargs["channel_mask"],
                ports.read_valid: kwargs["read_valid"],
                ports.read_addr: kwargs["read_addr"],
            }
        )
        expected = model.step(**kwargs)
        actual_values = (
            sim.inspect(ports.coverage),
            sim.inspect(ports.history),
            sim.inspect(ports.read_data),
            sim.inspect(ports.read_status),
            sim.inspect(ports.sample_accepted),
            sim.inspect(ports.masked_sample),
            sim.inspect(ports.all_masked),
            sim.inspect(ports.observation_count),
            sim.inspect(ports.masked_count),
        )
        expected_values = (
            expected.coverage,
            expected.history,
            expected.read_data,
            expected.read_status,
            expected.sample_accepted,
            expected.masked_sample,
            expected.all_masked,
            expected.observation_count,
            expected.masked_count,
        )
        if actual_values != expected_values:
            raise AssertionError(
                f"functional mismatch for {num_channels} channels at cycle "
                f"{cycle_index}: {kwargs=} {actual_values=} {expected_values=}"
            )

    print(f"functional check passed: {num_channels} channels, {cycles} cycles")


def parse_statistics(yosys_output: str) -> tuple[int, dict[str, int], int]:
    total_match = re.search(
        r"Number of cells:\s+(\d+)", yosys_output
    ) or re.search(r"^\s*(\d+)\s+cells\s*$", yosys_output, re.MULTILINE)
    if total_match is None:
        raise RuntimeError("Yosys stat output did not contain a cell count")
    total_cells = int(total_match.group(1))

    cell_counts: dict[str, int] = {}
    for count_text, cell_name in re.findall(
        r"^\s*(\d+)\s+(\$[A-Za-z0-9_]+)\s*$",
        yosys_output,
        re.MULTILINE,
    ):
        cell_counts[cell_name] = cell_counts.get(cell_name, 0) + int(count_text)

    problem_match = re.search(r"Found and reported\s+(\d+)\s+problems", yosys_output)
    problems = int(problem_match.group(1)) if problem_match else -1
    return total_cells, cell_counts, problems


def synthesize(num_channels: int, outdir: Path) -> dict[str, object]:
    ports = build_coverage_sampler(num_channels)
    top = f"coverage_sampler_{num_channels}"
    verilog_path = write_verilog(ports, outdir / f"{top}.v")
    assert verilog_path is not None

    yosys = shutil.which("yosys")
    if yosys is None:
        raise RuntimeError("yosys was not found on PATH")

    script_path = outdir / f"synth_{num_channels}.ys"
    log_path = outdir / f"synth_{num_channels}.log"
    script_path.write_text(
        "\n".join(
            [
                f"read_verilog {verilog_path.resolve().as_posix()}",
                f"synth -top {top} -noabc",
            ]
        )
        + "\n",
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
    log_path.write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode != 0:
        tail = "\n".join((result.stdout + result.stderr).splitlines()[-40:])
        raise RuntimeError(f"Yosys failed for {top}:\n{tail}")

    total_cells, cell_counts, problems = parse_statistics(result.stdout)
    latch_cells = {
        name: count
        for name, count in cell_counts.items()
        if "DLATCH" in name.upper()
    }
    dff_cells = sum(
        count for name, count in cell_counts.items() if "DFF" in name.upper()
    )
    if problems != 0:
        raise RuntimeError(f"Yosys check reported {problems} problems for {top}")
    if latch_cells:
        raise RuntimeError(f"latch cells found for {top}: {latch_cells}")

    iverilog = shutil.which("iverilog")
    iverilog_returncode = None
    iverilog_error = None
    if iverilog is not None:
        compile_result = subprocess.run(
            [
                iverilog,
                "-Wall",
                "-o",
                str(outdir / f"{top}.vvp"),
                str(verilog_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        iverilog_returncode = compile_result.returncode
        if compile_result.returncode != 0:
            iverilog_error = compile_result.stderr.strip() or "unknown error"
            print(f"warning: Icarus Verilog could not compile {top}: {iverilog_error}")

    print(
        f"synthesis passed: {top}: {total_cells} generic cells, "
        f"{dff_cells} DFF cells, no latches"
    )
    return {
        "verilog": str(verilog_path),
        "yosys_log": str(log_path),
        "total_cells": total_cells,
        "dff_cells": dff_cells,
        "cell_counts": cell_counts,
        "latch_cells": latch_cells,
        "yosys_check_problems": problems,
        "iverilog_returncode": iverilog_returncode,
        "iverilog_error": iverilog_error,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--outdir",
        type=Path,
        default=REPO_ROOT / "build" / "coverage_sampler",
        help="Directory for Verilog, logs, and resource report.",
    )
    parser.add_argument("--cycles", type=int, default=250)
    args = parser.parse_args()

    args.outdir.mkdir(parents=True, exist_ok=True)
    check_functional(8, args.cycles)
    check_functional(16, args.cycles)

    reports = {
        "8": synthesize(8, args.outdir),
        "16": synthesize(16, args.outdir),
    }
    cell_ratio = reports["16"]["total_cells"] / reports["8"]["total_cells"]
    dff_8 = reports["8"]["dff_cells"]
    dff_16 = reports["16"]["dff_cells"]
    dff_ratio = dff_16 / dff_8 if dff_8 else 0.0
    scaling = {
        "cell_ratio_16_to_8": cell_ratio,
        "dff_ratio_16_to_8": dff_ratio,
        "limit": 2.5,
        "cell_growth_within_limit": cell_ratio <= 2.5,
        "dff_growth_within_limit": dff_8 == 0 or dff_ratio <= 2.5,
    }
    report = {"reports": reports, "scaling": scaling}
    report_path = args.outdir / "resource_report.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")

    print(
        f"resource growth: cells {cell_ratio:.3f}x, DFFs {dff_ratio:.3f}x "
        f"(limit 2.5x)"
    )
    print(f"report written to {report_path}")
    return 0 if scaling["cell_growth_within_limit"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
