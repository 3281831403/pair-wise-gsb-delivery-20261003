"""Yosys synthesis checks for the generated narrow-normalizer Verilog.

For every parameter configuration the design is synthesized with a generic
standard-cell target and inspected for:

* inferred latches (must be zero);
* sequential cells, confirming that output state exists in exactly two
  fixed register banks rather than being replicated per shift amount;
* successful flattening with no unresolved warnings.
"""

import json
import subprocess
from pathlib import Path

from myhdl import ResetSignal, Signal, modbv

from .narrow_normalizer import narrow_normalizer


YOSYS_SCRIPT = """
read_verilog {verilog}
prep -top {module}
flatten
tee -o {stat_file} stat
write_json {json_file}
"""


def synthesize(width, out_width, build_root):
    shift_bits = max(1, width.bit_length())
    module = f"nn_{width}_{out_width}"
    work_dir = Path(build_root) / module
    work_dir.mkdir(parents=True, exist_ok=True)

    dut = narrow_normalizer(
        Signal(bool(0)),
        ResetSignal(0, active=1, isasync=False),
        Signal(modbv(0)[width:]),
        Signal(bool(0)),
        Signal(bool(0)),
        Signal(modbv(0)[out_width:]),
        Signal(modbv(0)[shift_bits:]),
        Signal(bool(0)),
        Signal(bool(0)),
        Signal(bool(0)),
        Signal(bool(0)),
        out_width,
    )
    verilog_path = work_dir / f"{module}.v"
    dut.convert(hdl="Verilog", path=str(work_dir), name=module)

    stat_file = work_dir / "stat.txt"
    json_file = work_dir / "design.json"
    script = YOSYS_SCRIPT.format(
        verilog=verilog_path.as_posix(),
        module=module,
        stat_file=stat_file.as_posix(),
        json_file=json_file.as_posix(),
    )
    script_path = work_dir / "synth.ys"
    script_path.write_text(script)

    result = subprocess.run(
        ["yosys", "-s", str(script_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return _analyze(json_file, stat_file, result.stdout)


def _analyze(json_file, stat_file, log):
    design = json.loads(Path(json_file).read_text())
    cells = [
        cell
        for module in design["modules"].values()
        for cell in module.get("cells", {}).values()
    ]
    cell_types = {}
    for cell in cells:
        cell_types[cell["type"]] = cell_types.get(cell["type"], 0) + 1

    latch_types = [
        name for name in cell_types if "latch" in name.lower() or "$dlatch" in name
    ]
    dff_units = sum(count for name, count in cell_types.items() if "$dff" in name)
    dff_bits = 0
    for cell in cells:
        if "$dff" in cell["type"]:
            parameters = cell.get("parameters", {})
            width = parameters.get("WIDTH", parameters.get("W", "1"))
            dff_bits += int(str(width), 2)
    mux_count = sum(
        count for name, count in cell_types.items() if "$mux" in name
    )
    return {
        "cell_types": cell_types,
        "latch_types": latch_types,
        "dff_units": dff_units,
        "dff_bits": dff_bits,
        "mux_count": mux_count,
        "stat": Path(stat_file).read_text(),
        "log": log,
    }


def expected_register_count(width, out_width):
    """Two fixed register banks, independent of any shift amount."""
    shift_bits = max(1, width.bit_length())
    # Each bank holds data, shift, and the valid/sticky/zero one-bit flags.
    s1_bank = width + shift_bits + 3
    output_bank = out_width + shift_bits + 3
    return s1_bank + output_bank
