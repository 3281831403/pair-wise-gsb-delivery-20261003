"""Verify round-even vs round-zero differ at exact half ties, per call."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess

from veriloggen import Module
from veriloggen.types import fixed

CAD = Path("F:/GSB/batches/lowlevel-formal-20261209/tools/cad/oss-cad-suite/bin")


def run(argv, cwd):
    argv = list(map(str, argv))
    exe = shutil.which(argv[0], path=str(CAD) + os.pathsep + os.environ["PATH"])
    if exe:
        argv[0] = exe
    p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    out = p.stdout + p.stderr
    if p.returncode:
        raise RuntimeError(out[-2000:])
    return out


def build(mode, name):
    m = Module(name)
    src = fixed.FixedInput(m, "s", width=8, point=1, signed=True)
    r = fixed.requantize(src, 0, width=8, round_mode=mode)
    fixed.FixedOutput(m, "q", width=8, point=0, signed=True).assign_raw(r.value)
    return m


def main():
    cwd = Path(__file__).resolve().parent / "modes"
    cwd.mkdir(exist_ok=True)
    # point=1 -> diff=1; half-ties are odd raw codes.
    rows = [1, 2, 3, 4, 5, -1, -2, -3, -4, -5]
    results = {}
    for mode in (fixed.ROUND_EVEN, fixed.ROUND_ZERO):
        name = "dut_" + mode
        m = build(mode, name)
        m.to_verilog(str(cwd / (name + ".v")))
        bench = f"""module bench;
reg signed [7:0] s;
wire signed [7:0] q;
{name} d(s,q);
initial begin
"""
        for v in rows:
            bench += f"s={v}; #2; $display(\"SAMPLE %0d\",q);\n"
        bench += "$finish; end endmodule\n"
        (cwd / (name + "_bench.v")).write_text(bench, encoding="ascii")
        run(["iverilog", "-g2012", "-s", "bench", "-o", name + ".vvp",
             name + ".v", name + "_bench.v"], cwd)
        log = run(["vvp", name + ".vvp"], cwd)
        results[mode] = [int(x) for x in
                         re.findall(r"^SAMPLE (-?\d+)$", log, re.M)]

    def ref(mode):
        out = []
        for v in rows:
            mag = abs(v)
            main, frag = mag >> 1, mag & 1
            if mode == fixed.ROUND_EVEN and frag and (main & 1):
                main += 1
            out.append(-main if v < 0 else main)
        return out

    ok = (results[fixed.ROUND_EVEN] == ref(fixed.ROUND_EVEN) and
          results[fixed.ROUND_ZERO] == ref(fixed.ROUND_ZERO) and
          results[fixed.ROUND_EVEN] != results[fixed.ROUND_ZERO])
    print(json.dumps({"rows": rows, "rtl": results,
                      "ref_even": ref(fixed.ROUND_EVEN),
                      "ref_zero": ref(fixed.ROUND_ZERO), "ok": ok}))


if __name__ == "__main__":
    main()
