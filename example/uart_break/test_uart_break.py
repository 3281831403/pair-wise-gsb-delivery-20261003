import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from run_myhdl import main as run_myhdl_main  # noqa: E402
from wave_check import analyze_waveform, check_scenario  # noqa: E402


BUILD = HERE / "build"


def test_myhdl_break_scenario_passes_protocol_checks():
    assert run_myhdl_main() == 0
    result = analyze_waveform(str(BUILD / "myhdl_uart_break.vcd"), "pytest-myhdl")
    assert check_scenario(result) == []


def test_generated_verilog_waveform_passes_same_checks():
    vcd_path = BUILD / "verilog_uart_break.vcd"
    if not vcd_path.exists():
        pytest.skip("Run example/uart_break/run_demo.py to generate the Verilog VCD")
    result = analyze_waveform(str(vcd_path), "pytest-verilog")
    assert check_scenario(result) == []
    my_result = analyze_waveform(str(BUILD / "myhdl_uart_break.vcd"), "pytest-myhdl-compare")
    assert [(frame["start"], frame["byte"]) for frame in result["frames"]] == [
        (frame["start"], frame["byte"]) for frame in my_result["frames"]
    ]
