#!/usr/bin/env python3
import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from migen.fhdl import verilog
from migen.genlib.misc import RelockBitSlip
from migen.test.test_realign_bitslip import expected_records


BUILD_DIR = ROOT / "build" / "realign_bitslip"
RTL_PATH = BUILD_DIR / "RelockBitSlip.v"
TB_PATH = ROOT / "verilog" / "tb_realign_bitslip.v"
VCD_PATH = BUILD_DIR / "realign_boundary.vcd"
SUMMARY_PATH = BUILD_DIR / "waveform_summary.txt"


def export_verilog(width=8):
    dut = RelockBitSlip(width)
    ports = {
        dut.i, dut.o, dut.position, dut.request, dut.request_position,
        dut.valid, dut.first, dut.first_data, dut.busy,
    }
    source = verilog.convert(
        dut, name="RelockBitSlip", ios=ports).main_source
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    RTL_PATH.write_text(source, encoding="utf-8")


def run_yosys_simulation(cycles):
    yosys = os.environ.get("YOSYS") or shutil.which("yosys") or "yosys"
    script = (
        f"read_verilog -sv {RTL_PATH.as_posix()} {TB_PATH.as_posix()}; "
        "proc; hierarchy -top tb_realign_bitslip; "
        f"sim -zinit -clock clk -n {cycles} -vcd {VCD_PATH.as_posix()}"
    )
    result = subprocess.run(
        [yosys, "-p", script], cwd=ROOT, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    if result.returncode != 0 or not VCD_PATH.exists():
        print(result.stdout)
        raise SystemExit("Yosys Verilog simulation failed")
    return result.stdout


def parse_vcd(path):
    variables = {}
    scope_by_id = {}
    scope_stack = []
    blocks = []
    current_time = None
    current_lines = []

    def flush():
        if current_time is not None:
            blocks.append((current_time, current_lines))

    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if line.startswith("#"):
            flush()
            current_time = int(line[1:])
            current_lines = []
        elif line.startswith("$scope"):
            scope_stack.append(line.split()[2])
        elif line.startswith("$upscope"):
            if scope_stack:
                scope_stack.pop()
        elif line.startswith("$var"):
            parts = line.split()
            identifier = parts[3]
            name = parts[4]
            variables[identifier] = name
            scope_by_id[identifier] = tuple(scope_stack)
        elif line and not line.startswith("$"):
            current_lines.append(line)
    flush()

    values = {}
    rising_rows = []
    previous_clock = 0
    for timestamp, lines in blocks:
        for line in lines:
            parts = line.split()
            token = parts[0]
            identifier = parts[1]
            if token.startswith("b"):
                bits = token[1:]
                value = None if "x" in bits else int(bits, 2)
            else:
                value = None if token == "x" else int(token)
            values[identifier] = value

        clock_id = next(
            identifier for identifier, scope in scope_by_id.items()
            if variables[identifier] == "clk"
            and scope == ("tb_realign_bitslip",)
        )
        clock = values.get(clock_id)
        if clock == 1 and previous_clock == 0:
            rising_rows.append((timestamp, dict(values)))
        if clock is not None:
            previous_clock = clock

    return variables, scope_by_id, rising_rows


def signal_id(variables, scope_by_id, scope, name):
    matches = [
        identifier for identifier, current_scope in scope_by_id.items()
        if variables[identifier] == name and current_scope == scope
    ]
    if len(matches) != 1:
        raise RuntimeError(
            f"expected one VCD signal {scope}.{name}, found {matches}")
    return matches[0]


def compare_waveform():
    variables, scope_by_id, rows = parse_vcd(VCD_PATH)
    tb_scope = ("tb_realign_bitslip",)
    dut_scope = ("tb_realign_bitslip", "dut")

    ids = {
        "i": signal_id(variables, scope_by_id, tb_scope, "i"),
        "request": signal_id(variables, scope_by_id, tb_scope, "request"),
        "request_position": signal_id(
            variables, scope_by_id, tb_scope, "request_position"),
        "o": signal_id(variables, scope_by_id, dut_scope, "o"),
        "position": signal_id(variables, scope_by_id, dut_scope, "position"),
        "valid": signal_id(variables, scope_by_id, dut_scope, "valid"),
        "first": signal_id(variables, scope_by_id, dut_scope, "first"),
        "first_data": signal_id(
            variables, scope_by_id, dut_scope, "first_data"),
        "busy": signal_id(variables, scope_by_id, dut_scope, "busy"),
    }

    data = []
    requests = []
    actual = []
    for timestamp, snapshot in rows:
        word = snapshot[ids["i"]]
        request = snapshot[ids["request"]] or 0
        position = snapshot[ids["request_position"]] or 0
        if word is None:
            raise RuntimeError(f"X input in VCD at t={timestamp}")
        data.append(word)
        requests.append((request, position))
        actual.append({
            "o": snapshot[ids["o"]],
            "position": snapshot[ids["position"]],
            "valid": snapshot[ids["valid"]],
            "first": snapshot[ids["first"]],
            "first_data": snapshot[ids["first_data"]],
            "busy": snapshot[ids["busy"]],
            "time": timestamp,
        })

    expected = expected_records(8, data, requests, reset_position=0)
    for index, (actual_record, expected_record) in enumerate(zip(actual, expected)):
        for key in ("o", "position", "valid", "first", "first_data", "busy"):
            if actual_record[key] != expected_record[key]:
                raise AssertionError(
                    f"VCD cycle {index} mismatch for {key}: "
                    f"verilog={actual_record[key]!r} model={expected_record[key]!r} "
                    f"row={actual_record} expected={expected_record}")

    lines = ["cycle time input request reqpos | o pos first first_data busy | boundary"]
    boundary_count = 0
    for index, record in enumerate(actual):
        request, request_position = requests[index]
        boundary = bool(record["first"])
        boundary_count += boundary
        lines.append(
            f"{index:02d}  {record['time']:3d}  {data[index]:02x}   "
            f"{request}      {request_position}      | "
            f"{record['o']:02x} {record['position']}    "
            f"{record['first']}     {record['first_data']:02x}       "
            f"{record['busy']} | {'LOCK_FIRST' if boundary else ''}"
        )

    key_indices = []
    for index, (request, position) in enumerate(requests):
        if request and position in (0, 3, 6):
            commit_index = index + 2
            if commit_index < len(actual) and actual[commit_index]["first"]:
                key_indices.append(commit_index)

    lines.append("")
    lines.append("Key lock boundaries: " + ", ".join(
        f"cycle={index} t={actual[index]['time']} "
        f"pos={actual[index]['position']} data=0x{actual[index]['o']:02x} "
        f"first_data=0x{actual[index]['first_data']:02x}"
        for index in key_indices))
    SUMMARY_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nVCD: {VCD_PATH}")
    print(f"Summary: {SUMMARY_PATH}")
    print(f"Checked {len(actual)} Verilog cycles; {boundary_count} first pulses matched model.")


def run_statistics(width=8):
    yosys = os.environ.get("YOSYS") or shutil.which("yosys") or "yosys"
    script = (
        f"read_verilog -sv {RTL_PATH.as_posix()}; "
        "proc; opt; stat -width"
    )
    result = subprocess.run(
        [yosys, "-p", script], cwd=ROOT, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    print(result.stdout)
    if result.returncode != 0:
        raise SystemExit("Yosys statistics failed")

    register_bits = 0
    for count_text, cell_name in re.findall(
            r"^\s*(\d+)\s+(\$\S+)\s*$", result.stdout, flags=re.MULTILINE):
        if cell_name.startswith(("$dff_", "$sdff_", "$sdffe_")):
            cell_width = int(cell_name.rsplit("_", 1)[1])
            register_bits += int(count_text) * cell_width

    position_width = max(1, (width - 1).bit_length())
    structural_bound = 4 * width + 3 * position_width + 5
    print(f"Optimized register bits: {register_bits}")
    print(f"Fixed structural register bound for width={width}: "
          f"{structural_bound}")
    if register_bits > structural_bound:
        raise AssertionError("register state exceeds fixed structural bound")
    if "$mem" in result.stdout or "$fifo" in result.stdout:
        raise AssertionError("unexpected memory/request-queue state")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cycles", type=int, default=32)
    parser.add_argument("--stats", action="store_true",
                        help="also print Yosys register/cell statistics")
    args = parser.parse_args()

    width = 8
    export_verilog(width)
    run_yosys_simulation(args.cycles)
    compare_waveform()
    if args.stats:
        run_statistics(width)


if __name__ == "__main__":
    main()
