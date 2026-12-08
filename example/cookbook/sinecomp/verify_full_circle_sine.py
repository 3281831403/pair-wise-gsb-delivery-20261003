#!/usr/bin/env python3
import argparse
import json
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

from myhdl import Simulation, StopSimulation, always, delay, instance, toVerilog

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import test_FullCircleSineComputer as tests
from FullCircleSineComputer import (
    FullCircleSineComputer,
    phase_constants,
    reference_sine_cosine,
)


BUILD_DIR = SCRIPT_DIR / "build"
VERILOG_DIR = BUILD_DIR / "verilog"
WAVEFORM_DIR = BUILD_DIR / "waveforms"


def run_python_numeric_check(fraction_bits):
    _, _, _, _, full_circle = phase_constants(fraction_bits)
    records = tests._run_vectors(fraction_bits, range(full_circle))
    max_cos, max_sin, worst = tests._max_errors(records, fraction_bits)
    summary = {
        "fraction_bits": fraction_bits,
        "phase_codes": full_circle,
        "max_abs_cos_error_lsb": max_cos,
        "max_abs_sin_error_lsb": max_sin,
        "worst": worst,
    }
    print("PYTHON_NUMERIC " + json.dumps(summary, sort_keys=True))
    if max(max_cos, max_sin) > 3:
        raise RuntimeError(f"numeric error exceeds 3 LSB: {summary}")
    return records


def waveform_testbench(fraction_bits):
    waveform_sequences = [
        0,
        1,
        phase_constants(fraction_bits)[1] - 1,
        phase_constants(fraction_bits)[1],
        phase_constants(fraction_bits)[1] + 1,
        phase_constants(fraction_bits)[1] + 7,
        phase_constants(fraction_bits)[2] - 1,
        phase_constants(fraction_bits)[2],
        phase_constants(fraction_bits)[2] + 1,
        phase_constants(fraction_bits)[3] - 1,
        phase_constants(fraction_bits)[3],
        phase_constants(fraction_bits)[3] + 1,
        phase_constants(fraction_bits)[4] - 1,
    ]
    sig = tests._build_signals(fraction_bits)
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

    @always(delay(5))
    def clockgen():
        sig["clock"].next = not sig["clock"]

    @instance
    def checker():
        yield sig["clock"].negedge
        sig["reset"].next = False

        for phase_code in waveform_sequences:
            yield sig["clock"].negedge
            sig["phase"].next = phase_code
            sig["start"].next = True
            yield sig["clock"].negedge
            sig["start"].next = False
            yield sig["done"].posedge

        raise StopSimulation

    return (*dut, clockgen, checker)


def run_python_waveform_sequence(fraction_bits):
    Simulation(waveform_testbench(fraction_bits)).run()
    print(f"PYTHON_WAVEFORM_SEQUENCE f={fraction_bits} PASS")


def convert_verilog(fraction_bits):
    VERILOG_DIR.mkdir(parents=True, exist_ok=True)
    sig = tests._build_signals(fraction_bits)
    toVerilog.directory = str(VERILOG_DIR)
    toVerilog.name = "FullCircleSineComputer"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        toVerilog(
            FullCircleSineComputer,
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
    verilog_path = VERILOG_DIR / "FullCircleSineComputer.v"
    if not verilog_path.exists():
        raise RuntimeError(f"Verilog was not generated: {verilog_path}")
    print(f"VERILOG {verilog_path.as_posix()} ({verilog_path.stat().st_size} bytes)")
    return verilog_path, sig


def write_verilog_testbench(fraction_bits, sig):
    scale, quarter, half, three_quarter, full_circle = phase_constants(fraction_bits)
    phase_width = len(sig["phase"])
    result_width = len(sig["cos_out"])
    tb_path = VERILOG_DIR / "tb_full_circle_sine.v"
    vcd_path = (VERILOG_DIR / "tb_full_circle_sine.vcd").as_posix()

    lines = [
        "`timescale 1ns/1ps",
        "module tb_full_circle_sine;",
        "reg clk = 1'b0;",
        "always #5 clk = ~clk;",
        "reg reset = 1'b1;",
        "reg start = 1'b0;",
        f"reg [{phase_width - 1}:0] phase = {phase_width}'d0;",
        f"wire signed [{result_width - 1}:0] cos_out;",
        f"wire signed [{result_width - 1}:0] sin_out;",
        "wire [1:0] quadrant_out;",
        "wire done;",
        "wire busy;",
        "wire accepted;",
        "wire rejected;",
        "FullCircleSineComputer dut (",
        "    .cos_out(cos_out),",
        "    .sin_out(sin_out),",
        "    .quadrant_out(quadrant_out),",
        "    .done(done),",
        "    .busy(busy),",
        "    .accepted(accepted),",
        "    .rejected(rejected),",
        "    .phase(phase),",
        "    .start(start),",
        "    .clock(clk),",
        "    .reset(reset)",
        ");",
        f"reg [{phase_width - 1}:0] vectors [0:{full_circle - 1}];",
        f"reg signed [{result_width - 1}:0] exp_cos [0:{full_circle - 1}];",
        f"reg signed [{result_width - 1}:0] exp_sin [0:{full_circle - 1}];",
        "integer i;",
        "initial begin",
        f'    $dumpfile("{vcd_path}");',
        "    $dumpvars(0, tb_full_circle_sine);",
    ]

    for phase_code in range(full_circle):
        ref_cos, ref_sin = reference_sine_cosine(phase_code, fraction_bits)
        lines.extend(
            [
                f"    vectors[{phase_code}] = {phase_code};",
                f"    exp_cos[{phase_code}] = {ref_cos};",
                f"    exp_sin[{phase_code}] = {ref_sin};",
            ]
        )

    lines.extend(
        [
            "    #100 reset = 1'b0;",
            "    #20;",
            f"    for (i = 0; i < {full_circle}; i = i + 1) begin",
            "        @(negedge clk);",
            "        phase = vectors[i];",
            "        start = 1'b1;",
            "        @(negedge clk);",
            "        start = 1'b0;",
            "        wait (done === 1'b1);",
            "        #2;",
            "        if ((cos_out < exp_cos[i] - 3) || (cos_out > exp_cos[i] + 3)) begin",
            "            $display(\"COS_FAIL i=%0d phase=%0d got=%0d expected=%0d\", i, vectors[i], cos_out, exp_cos[i]);",
            "            $fatal(1);",
            "        end",
            "        if ((sin_out < exp_sin[i] - 3) || (sin_out > exp_sin[i] + 3)) begin",
            "            $display(\"SIN_FAIL i=%0d phase=%0d got=%0d expected=%0d\", i, vectors[i], sin_out, exp_sin[i]);",
            "            $fatal(1);",
            "        end",
            f"        if (quadrant_out !== (vectors[i] / {quarter})) begin",
            "            $display(\"QUADRANT_FAIL i=%0d phase=%0d got=%0d\", i, vectors[i], quadrant_out);",
            "            $fatal(1);",
            "        end",
        ]
    )

    axis_expectations = {
        0: (scale, 0, 0),
        quarter: (0, scale, 1),
        half: (-scale, 0, 2),
        three_quarter: (0, -scale, 3),
    }
    for phase_code, (expected_cos, expected_sin, expected_quadrant) in axis_expectations.items():
        lines.extend(
            [
                f"        if (vectors[i] == {phase_code}) begin",
                f"            if ((cos_out !== {expected_cos}) || (sin_out !== {expected_sin}) || (quadrant_out !== {expected_quadrant})) begin",
                f"                $display(\"AXIS_FAIL phase={phase_code} got=({{cos_out}},{{sin_out}},{{quadrant_out}})\");",
                "                $fatal(1);",
                "            end",
                "        end",
            ]
        )

    lines.extend(
        [
            "    end",
            f"    $display(\"VERILOG_NUMERIC_PASS phase_codes={full_circle} max_lsb_tolerance=3\");",
            "    $finish;",
            "end",
            f"initial begin #{full_circle * 500 + 20000}; $display(\"VERILOG_TIMEOUT\"); $fatal(1); end",
            "endmodule",
        ]
    )
    tb_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tb_path


def run_command(command, log_path=None):
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    output = result.stdout + result.stderr
    if log_path is not None:
        log_path.write_text(output, encoding="utf-8")
    print(output)
    if result.returncode != 0:
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(command)}")
    return output


def run_verilog_checks(verilog_path, tb_path):
    iverilog = shutil.which("iverilog")
    vvp = shutil.which("vvp")
    yosys = shutil.which("yosys")
    if not iverilog or not vvp or not yosys:
        raise RuntimeError("Icarus Verilog and Yosys must be available in PATH")

    simulation_binary = VERILOG_DIR / "tb_full_circle_sine.vvp"
    run_command(
        [
            iverilog,
            "-g2012",
            "-Wall",
            "-o",
            str(simulation_binary),
            str(verilog_path),
            str(tb_path),
        ],
        VERILOG_DIR / "iverilog-build.log",
    )
    run_command([vvp, str(simulation_binary)], VERILOG_DIR / "vvp-simulation.log")

    synthesis_script = VERILOG_DIR / "synth_full_circle.ys"
    synthesis_script.write_text(
        "\n".join(
            [
                f"read_verilog -sv {verilog_path.as_posix()}",
                "synth -flatten -top FullCircleSineComputer",
                "stat",
                "select -assert-none t:$dlatch",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    run_command(
        [yosys, "-Q", "-s", str(synthesis_script)],
        BUILD_DIR / "yosys-full-circle.log",
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fraction-bits", type=int, default=4)
    parser.add_argument("--skip-rtl", action="store_true")
    args = parser.parse_args()

    run_python_numeric_check(args.fraction_bits)
    run_python_waveform_sequence(args.fraction_bits)
    verilog_path, sig = convert_verilog(args.fraction_bits)
    if not args.skip_rtl:
        tb_path = write_verilog_testbench(args.fraction_bits, sig)
        run_verilog_checks(verilog_path, tb_path)
        waveform_path = VERILOG_DIR / "tb_full_circle_sine.vcd"
        if not waveform_path.exists() or waveform_path.stat().st_size == 0:
            raise RuntimeError(f"Verilog VCD waveform was not generated: {waveform_path}")
        print(f"WAVEFORM {waveform_path.as_posix()} ({waveform_path.stat().st_size} bytes)")

    print("FULL_CIRCLE_VERIFICATION_OK")


if __name__ == "__main__":
    main()
