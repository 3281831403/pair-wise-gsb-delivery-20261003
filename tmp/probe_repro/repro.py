"""Reproduce fixed-requantization probe locally against the workspace repo."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys

from veriloggen import Module
from veriloggen.core import vtypes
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


def conversion():
    model = Module("candidate")
    value = fixed.FixedInput(model, "sample_in", width=10, point=3, signed=True)
    result = fixed.FixedOutput(model, "quantized", width=4, point=0, signed=True)
    result.assign(value)
    rows = [12, 20, -12, -20, -63, 60, 61, 83, -84, -2, -4, 4, 56]
    stimulus = "\n".join(
        f"sample_in={v}; #2; $display(\"SAMPLE %0d\",quantized);" for v in rows)
    bench = f"""module bench;
reg signed [9:0] sample_in=0;
wire signed [3:0] quantized;
candidate dut(sample_in,quantized);
initial begin
{stimulus}
$finish;
end endmodule
"""
    truth = [max(-8, min(7, round(v / 8))) for v in rows]
    return model, bench, truth


def main():
    cwd = Path(__file__).resolve().parent
    model, bench, truth = conversion()
    model.to_verilog(str(cwd / "candidate.v"))
    (cwd / "bench.v").write_text(bench, encoding="ascii")
    run(["iverilog", "-g2012", "-s", "bench", "-o", "trace.vvp",
         "candidate.v", "bench.v"], cwd)
    log = run(["vvp", "trace.vvp"], cwd)
    rtl = [int(x) for x in re.findall(r"^SAMPLE (-?\d+)$", log, re.M)]
    print(json.dumps({"reference": truth, "rtl": rtl,
                      "match": truth == rtl}))


if __name__ == "__main__":
    main()
