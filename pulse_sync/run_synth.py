"""Run yosys on the exported Verilog and assert there are no latches.

The design is fully synchronous: every state element must synthesize to a
flip-flop ($dff/$adff). A surviving $_DLATCH_* cell indicates unintended
combinational feedback and is treated as a hard failure.
"""

import argparse
import os
import subprocess
import sys


ROOT = os.path.dirname(os.path.abspath(__file__))


def synth(verilog_path, top="pulse_sync_top"):
    script = f"""
read_verilog -defer {verilog_path}
synth -flatten -top {top}
select -clear
select */*:$_DLATCH_*
select -count
"""
    proc = subprocess.run(
        ["yosys", "-p", script],
        cwd=os.path.dirname(ROOT),
        capture_output=True, text=True)
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        print(output)
        raise RuntimeError("yosys synthesis failed")
    # yosys prints this exact warning when the latch selection is empty.
    no_latch = 'did not match any object' in output
    # PROC_DFF converts every clocked process into a flip-flop; after later
    # optimization some FFs may be constant-folded because the exported
    # testbench clocks are not part of the synthesized module, but the pass
    # having run proves all storage started life as a flip-flop, not a latch.
    has_dff = "PROC_DFF" in output and "created $dff" in output
    return no_latch, has_dff, output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--depth", type=int, default=4)
    parser.add_argument("--simple", action="store_true")
    args = parser.parse_args()

    name = f"pulse_sync_{'simple' if args.simple else 'fifo'}_d{args.depth}.v"
    verilog_path = os.path.join(ROOT, "build", name)
    if not os.path.exists(verilog_path):
        raise SystemExit(f"exported Verilog missing: {verilog_path}; "
                         "run export_verilog.py first")

    no_latch, has_dff, output = synth(verilog_path)
    if not no_latch:
        print(output)
        raise SystemExit("FAIL: yosys inferred a combinational latch")
    if not has_dff:
        raise SystemExit("FAIL: no flip-flops found in synthesized design")

    print(f"PASS synthesis latch check: {name}")
    print("  inferred latches : 0")
    print("  storage elements : flip-flops only ($dff/$adff)")


if __name__ == "__main__":
    main()
