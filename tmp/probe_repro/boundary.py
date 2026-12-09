"""Verify rounded-into-max vs true saturation get distinct RTL flags."""
from pathlib import Path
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


def main():
    cwd = Path(__file__).resolve().parent / "boundary"
    cwd.mkdir(exist_ok=True)
    m = Module("candidate")
    src = fixed.FixedInput(m, "s", width=8, point=2, signed=True)
    r = fixed.requantize(src, 0, width=4)
    fixed.FixedOutput(m, "q", width=4, point=0,
                      signed=True).assign_raw(r.value)
    m.Output("exact", 1).assign(r.exact)
    m.Output("rounded", 1).assign(r.rounded)
    m.Output("sat", 1).assign(r.saturated)
    m.to_verilog(str(cwd / "candidate.v"))
    rows = [27, 28, 31, -28, -32, 24, 0]
    bench = f"""module bench;
reg signed [7:0] s;
wire signed [3:0] q;
wire exact,rounded,sat;
candidate d(s,q,exact,rounded,sat);
initial begin
{chr(10).join(f"s={v}; #2; $display(" + '"' + "SAMPLE %0d %b %b %b" + '"' + ",q,exact,rounded,sat);" for v in rows)}
$finish;
end endmodule
"""
    (cwd / "bench.v").write_text(bench, encoding="ascii")
    run(["iverilog", "-g2012", "-s", "bench", "-o", "t.vvp",
         "candidate.v", "bench.v"], cwd)
    log = run(["vvp", "t.vvp"], cwd)
    got = [list(map(int, x.split())) for x in
           re.findall(r"^SAMPLE (.+)$", log, re.M)]
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from model import requantize
    expect = [list(requantize(v, 8, 2, 4, 0, True, "even")) for v in rows]
    for v, g, e in zip(rows, got, expect):
        print(v, "rtl=", g, "ref=", e, "OK" if g == e else "FAIL")
    print("ALL MATCH" if got == expect else "FAILURE")


if __name__ == "__main__":
    main()
