"""Formal verification driver for the SlotRouter.

Generates the 4 slots x 4 ports x 8-bit DUT Verilog with GateForge, converts it together with the
SystemVerilog assertion wrapper ``slot_router_formal.sv`` to an SMT-LIBv2 model with Yosys, and
runs bounded model checking with cvc5 through ``yosys-smtbmc``.

The tool locations are taken from the OSS-CAD-Suite installation pointed to by ``CAD_ROOT`` (or
the default local mirror). No C++ build is required: Yosys and cvc5 run directly.
"""

import argparse
import os
from pathlib import Path
import subprocess
import sys

from gateforge.compiler import CompileModuleToString
from gateforge.slot_router import SlotRouterModule


ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
DEFAULT_CAD_ROOT = Path(r"E:\GSB\lowlevel-formal-20261209\tools\cad\oss-cad-suite")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--depth", type=int, default=6)
    parser.add_argument("--cad-root", default=os.environ.get("CAD_ROOT", str(DEFAULT_CAD_ROOT)))
    args = parser.parse_args()

    cad_root = Path(args.cad_root)
    bin_dir = cad_root / "bin"
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{cad_root / 'lib'}{os.pathsep}{env['PATH']}"

    BUILD.mkdir(exist_ok=True)
    dut_path = BUILD / "sr4x4.v"
    smt2_path = BUILD / "formal.smt2"
    script_path = BUILD / "formal.ys"

    dut_path.write_text(CompileModuleToString(
        SlotRouterModule,
        moduleKwargs={"slot_count": 4, "port_count": 4, "data_width": 8}))

    script_path.write_text(
        f"read_verilog -formal -sv {dut_path.as_posix()} "
        f"{(ROOT / 'test' / 'slot_router_formal.sv').as_posix()}\n"
        "prep -top slot_router_formal\n"
        "clk2fflogic\n"
        f"write_smt2 -wires {smt2_path.as_posix()}\n")

    subprocess.run([str(bin_dir / "yosys.exe"), "-s", str(script_path)], check=True, env=env)
    result = subprocess.run(
        [str(bin_dir / "yosys-smtbmc.exe"), "-t", str(args.depth), "-s", "cvc5",
         str(smt2_path)], env=env)
    if result.returncode != 0:
        print("Formal verification FAILED")
        sys.exit(result.returncode)
    print("Formal verification PASSED")


if __name__ == "__main__":
    main()
