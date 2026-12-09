"""Functional sim of fixed_read: count increments then LED reads int_part."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys

import veriloggen

sys.path.insert(0, os.path.join(Path(__file__).resolve().parents[2],
                                "tests", "extension", "thread_",
                                "fixed_read"))
import thread_fixed_read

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


def main():
    cwd = Path(__file__).resolve().parent / "sim_read"
    cwd.mkdir(exist_ok=True)
    veriloggen.reset()
    m = thread_fixed_read.mkLed()
    m.to_verilog(str(cwd / "dut.v"))
    bench = """module bench;
reg CLK=0, RST=1;
blinkled dut(CLK,RST);
integer k;
initial begin
  for(k=0;k<120;k=k+1) begin
    #5; CLK=1; #5; CLK=0; RST=0;
    $display("led = %0d", dut.LED);
  end
  $finish;
end
endmodule
"""
    (cwd / "bench.v").write_text(bench, encoding="ascii")
    run(["iverilog", "-g2012", "-o", "t.vvp", "dut.v", "bench.v"], cwd)
    out = run(["vvp", "t.vvp"], cwd)
    leds = [int(x) for x in re.findall(r"led =\s+(-?\d+)", out)]
    uniq = []
    for v in leds:
        if not uniq or uniq[-1] != v:
            uniq.append(v)
    print("distinct LED values seen:", uniq[:15])


if __name__ == "__main__":
    main()
