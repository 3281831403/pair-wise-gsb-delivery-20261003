"""Functional simulation of the fixed_const blinkled via direct iverilog."""
from pathlib import Path
import os
import shutil
import subprocess
import sys

import veriloggen

sys.path.insert(0, os.path.join(Path(__file__).resolve().parents[2],
                                "tests", "extension", "thread_",
                                "fixed_const"))
import thread_fixed_const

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
    cwd = Path(__file__).resolve().parent / "sim_const"
    cwd.mkdir(exist_ok=True)
    veriloggen.reset()
    m = thread_fixed_const.mkLed()
    m.to_verilog(str(cwd / "dut.v"))
    bench = """module bench;
reg CLK=0, RST=1;
blinkled dut(CLK, RST);
integer k;
initial begin
  for(k=0;k<60;k=k+1) begin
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
    leds = [int(x) for x in __import__("re").findall(r"led =\s+(-?\d+)", out)]
    print("LED sequence:", leds)
    # 0.5 accumulated: 0.5,1.0,1.5,... -> int part 0,1,1,2,2,...
    expected = [i // 2 for i in range(1, 11)]
    print("expected:     ", expected)
    print("MATCH" if leds == expected else "MISMATCH")


if __name__ == "__main__":
    main()
