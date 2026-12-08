"""End-to-end acceptance driver.

Runs, in order:
  1. the Python cycle-accurate acceptance simulation (FIFO and simple modes),
     writing GTKWave-compatible VCD waveforms;
  2. Verilog export of both modes;
  3. the iverilog/vvp Verilog testbench on the exported FIFO netlist;
  4. yosys synthesis, asserting zero inferred latches.
"""

import os
import subprocess
import sys


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PY = sys.executable


def run(cmd, **kwargs):
    print(f"\n$ {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=ROOT, **kwargs)
    if result.returncode != 0:
        raise SystemExit(f"command failed: {' '.join(cmd)}")


def main():
    # 1. Python acceptance simulations (also emit VCDs).
    run([PY, os.path.join("pulse_sync", "sim_acceptance.py"),
         "--depth", "4"])
    run([PY, os.path.join("pulse_sync", "sim_acceptance.py"),
         "--depth", "4", "--simple"])

    # 2. Verilog export.
    run([PY, os.path.join("pulse_sync", "export_verilog.py"), "--depth", "4"])
    run([PY, os.path.join("pulse_sync", "export_verilog.py"),
         "--depth", "4", "--simple"])

    # 3. iverilog compile + run of the independent Verilog testbench.
    build = os.path.join(HERE, "build")
    vb = os.path.join(build, "vb_sim")
    run(["iverilog", "-g2012", "-o", vb,
         os.path.join("pulse_sync", "tests", "tb_pulse_sync.v"),
         os.path.join(build, "pulse_sync_fifo_d4.v")])
    run(["vvp", vb])

    # 4. Synthesis latch checks.
    run([PY, os.path.join("pulse_sync", "run_synth.py"), "--depth", "4"])
    run([PY, os.path.join("pulse_sync", "run_synth.py"),
         "--depth", "4", "--simple"])

    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    main()
