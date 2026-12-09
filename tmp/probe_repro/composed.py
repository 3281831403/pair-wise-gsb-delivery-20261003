"""Verify composed requantization keeps each request's category and value.

A high-precision sample may be stored at an intermediate display scale and
later narrowed again.  Each conversion must report the category belonging to
that request, and a direct end-to-end conversion must match applying the full
precision in a single step (no double-rounding drift on the final value).
"""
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


def main():
    cwd = Path(__file__).resolve().parent / "composed"
    cwd.mkdir(exist_ok=True)
    # Source: 16-bit point 6. Intermediate: 16-bit point 4. Final: 8-bit point 2.
    m = Module("candidate")
    src = fixed.FixedInput(m, "x", width=16, point=6, signed=True)
    inter = fixed.requantize(src, 4, width=16)
    mid = m.TmpWireLike(inter.value, prefix="mid")
    m.Assign(__import__("veriloggen").core.vtypes.Subst(mid, inter.value))
    mid_fx = fixed.reinterpret_cast_to_fixed(mid, 4, signed=True)
    final = fixed.requantize(mid_fx, 2, width=8)
    fixed.FixedOutput(m, "y", width=8, point=2,
                      signed=True).assign_raw(final.value)
    m.Output("f_exact", 1).assign(final.exact)
    m.Output("f_round", 1).assign(final.rounded)
    m.Output("f_sat", 1).assign(final.saturated)
    m.Output("i_exact", 1).assign(inter.exact)
    m.Output("i_round", 1).assign(inter.rounded)
    m.Output("i_sat", 1).assign(inter.saturated)
    m.to_verilog(str(cwd / "candidate.v"))

    rows = [5, -5, 11, -11, 20, -20, 49, -49, 300, -300, 0, 64, -64]
    stim = "\n".join(
        f"x={v}; #2; "
        f"$display(\"SAMPLE %0d %b %b %b %b %b %b\",y,f_exact,f_round,f_sat,"
        f"i_exact,i_round,i_sat);" for v in rows)
    bench = f"""module bench;
reg signed [15:0] x;
wire signed [7:0] y;
wire f_exact,f_round,f_sat,i_exact,i_round,i_sat;
candidate dut(x,y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
initial begin
{stim}
$finish;
end endmodule
"""
    (cwd / "bench.v").write_text(bench, encoding="ascii")
    run(["iverilog", "-g2012", "-s", "bench", "-o", "t.vvp",
         "candidate.v", "bench.v"], cwd)
    log = run(["vvp", "t.vvp"], cwd)
    got = [list(map(int, ln.split())) for ln in
           re.findall(r"^SAMPLE (.+)$", log, re.M)]
    print(json.dumps({"rows": rows, "rtl": got}, indent=0))


if __name__ == "__main__":
    main()
