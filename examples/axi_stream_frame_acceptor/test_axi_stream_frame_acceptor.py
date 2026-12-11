from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
RTL_FILE = HERE / "axi_stream_frame_acceptor.v"
TESTBENCH_FILE = HERE / "tb_axi_stream_frame_acceptor.v"
TOP_MODULE = "tb_axi_stream_frame_acceptor"


SIM_CASES = [
    pytest.param(
        "functional_depth8",
        {
            "TEST_CASE": 0,
            "DEPTH": 8,
            "MIN_FRAME_WORDS": 1,
            "MAX_FRAME_WORDS": 64,
            "FRAME_LENGTH_MODE": 0,
        },
        id="functional-depth8",
    ),
    pytest.param(
        "functional_depth16",
        {
            "TEST_CASE": 0,
            "DEPTH": 16,
            "MIN_FRAME_WORDS": 1,
            "MAX_FRAME_WORDS": 64,
            "FRAME_LENGTH_MODE": 0,
        },
        id="functional-depth16",
    ),
    pytest.param(
        "early_end_depth8",
        {
            "TEST_CASE": 1,
            "DEPTH": 8,
            "MIN_FRAME_WORDS": 4,
            "MAX_FRAME_WORDS": 64,
            "FRAME_LENGTH_MODE": 0,
        },
        id="early-end-depth8",
    ),
    pytest.param(
        "length_too_long_depth8",
        {
            "TEST_CASE": 2,
            "DEPTH": 8,
            "MIN_FRAME_WORDS": 1,
            "MAX_FRAME_WORDS": 6,
            "FRAME_LENGTH_MODE": 0,
        },
        id="length-too-long-depth8",
    ),
    pytest.param(
        "length_too_long_depth16",
        {
            "TEST_CASE": 2,
            "DEPTH": 16,
            "MIN_FRAME_WORDS": 1,
            "MAX_FRAME_WORDS": 6,
            "FRAME_LENGTH_MODE": 0,
        },
        id="length-too-long-depth16",
    ),
    pytest.param(
        "no_space_depth8",
        {
            "TEST_CASE": 3,
            "DEPTH": 8,
            "MIN_FRAME_WORDS": 1,
            "MAX_FRAME_WORDS": 64,
            "FRAME_LENGTH_MODE": 1,
        },
        id="no-space-depth8",
    ),
    pytest.param(
        "no_space_depth16",
        {
            "TEST_CASE": 3,
            "DEPTH": 16,
            "MIN_FRAME_WORDS": 1,
            "MAX_FRAME_WORDS": 64,
            "FRAME_LENGTH_MODE": 1,
        },
        id="no-space-depth16",
    ),
]


def _find_tool(name: str) -> str | None:
    return shutil.which(name) or shutil.which(name + ".exe")


def _icarus_base(iverilog: str) -> str | None:
    executable = Path(iverilog).resolve()
    candidate = executable.parent.parent / "lib" / "ivl"
    helper = candidate / ("ivlpp.exe" if os.name == "nt" else "ivlpp")
    if helper.is_file():
        return str(candidate)
    return None


def _run_command(command: list[str], *, timeout: int, env: dict[str, str] | None = None):
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@pytest.mark.parametrize("case_name,parameters", SIM_CASES)
def test_axi_stream_frame_acceptor_simulation(case_name, parameters, tmp_path):
    iverilog = _find_tool("iverilog")
    vvp = _find_tool("vvp")
    if iverilog is None or vvp is None:
        pytest.skip("Icarus Verilog (iverilog/vvp) is not available")

    simulation_file = tmp_path / f"{case_name}.vvp"
    compile_command = [
        iverilog,
        "-g2012",
        "-s",
        TOP_MODULE,
        "-o",
        str(simulation_file),
    ]
    base = _icarus_base(iverilog)
    if base is not None:
        compile_command.extend(["-B", base])
    for name, value in parameters.items():
        compile_command.extend(["-P", f"{TOP_MODULE}.{name}={value}"])
    compile_command.extend([str(RTL_FILE), str(TESTBENCH_FILE)])

    compile_result = _run_command(compile_command, timeout=180)
    compile_output = compile_result.stdout + compile_result.stderr
    if not simulation_file.is_file() or "error:" in compile_output.lower():
        pytest.fail(
            f"Icarus compilation failed for {case_name} "
            f"(rc={compile_result.returncode}):\n{compile_output}"
        )

    simulation_command = [vvp, "-M", "-", str(simulation_file)]
    simulation_result = _run_command(simulation_command, timeout=60)
    simulation_output = simulation_result.stdout + simulation_result.stderr

    assert simulation_result.returncode == 0, simulation_output
    assert f"AXI_FRAME_ACCEPTOR_TEST_PASSED case={parameters['TEST_CASE']}" in simulation_output
    assert "AXI_FRAME_ACCEPTOR_TEST_FAILED" not in simulation_output
    assert "AXI_FRAME_ACCEPTOR_TEST_TIMEOUT" not in simulation_output


@pytest.mark.parametrize(
    "depth,max_frame_words",
    [(8, 64), (16, 64), (8, 4096)],
    ids=["depth8-max64", "depth16-max64", "depth8-max4096"],
)
def test_yosys_synthesis_no_latches(depth, max_frame_words, tmp_path):
    yosys = _find_tool("yosys")
    if yosys is None:
        pytest.skip("Yosys is not available")

    script_file = tmp_path / f"synthesize_d{depth}.ys"
    script_file.write_text(
        "read_verilog -sv " + str(RTL_FILE).replace("\\", "/") + "\n"
        f"chparam -set DEPTH {depth} -set MAX_FRAME_WORDS {max_frame_words} "
        "axi_stream_frame_acceptor\n"
        "synth -top axi_stream_frame_acceptor -noabc\n"
        "check\n",
        encoding="utf-8",
    )

    result = _run_command([yosys, "-s", str(script_file)], timeout=180)
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "%Error" not in output, output
    assert "Found and reported 0 problems" in output, output
    assert "Executing PROC_DLATCH pass" in output
    assert "Creating register for signal" in output

    dffe_match = re.search(r"^\s*(\d+)\s+\$_DFFE_PP_\s*$", output, re.MULTILINE)
    assert dffe_match is not None, output
    storage_bits_per_word = 32 + 8 + 1
    assert int(dffe_match.group(1)) == depth * storage_bits_per_word


def test_verilator_lint():
    verilator = _find_tool("verilator_bin") or _find_tool("verilator")
    if verilator is None:
        pytest.skip("Verilator is not available")

    env = os.environ.copy()
    executable = Path(verilator).resolve()
    verilator_root = env.get("VERILATOR_ROOT")
    if not verilator_root:
        candidate = executable.parent.parent / "share" / "verilator"
        if (candidate / "include" / "verilated_std.sv").is_file():
            verilator_root = str(candidate)
    if verilator_root:
        env["VERILATOR_ROOT"] = verilator_root

    command = [
        verilator,
        "--lint-only",
        "--timing",
        "-Wno-fatal",
        "--top-module",
        TOP_MODULE,
        str(RTL_FILE),
        str(TESTBENCH_FILE),
    ]
    result = _run_command(command, timeout=180, env=env)
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "%Error" not in output, output
