"""Comprehensive RTL verification of requantize value + sideband flags."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess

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


def ref(raw, in_pt, out_w, out_pt, signed, mode):
    diff = in_pt - out_pt
    if diff <= 0:
        q = raw << (-diff)
        lost = False
    else:
        if signed:
            neg = raw < 0
            mag = -raw if neg else raw
            main = mag >> diff
            frag = mag & ((1 << diff) - 1)
            half = 1 << (diff - 1)
            lost = frag != 0
            if mode == fixed.ROUND_EVEN and (
                    frag > half or (frag == half and (main & 1))):
                main += 1
            q = -main if neg else main
        else:
            main = raw >> diff
            frag = raw & ((1 << diff) - 1)
            half = 1 << (diff - 1)
            lost = frag != 0
            if mode == fixed.ROUND_EVEN and (
                    frag > half or (frag == half and (main & 1))):
                main += 1
            q = main
    if signed:
        lo, hi = -(1 << (out_w - 1)), (1 << (out_w - 1)) - 1
    else:
        lo, hi = 0, (1 << out_w) - 1
    sat = q < lo or q > hi
    val = max(lo, min(hi, q))
    exact = (not lost) and (not sat)
    rounded = lost and not sat
    return val, int(exact), int(rounded), int(sat)


def build(in_w, in_pt, out_w, out_pt, signed, mode):
    m = Module("candidate")
    sample = fixed.FixedInput(m, "sample_in", width=in_w, point=in_pt,
                              signed=signed)
    result = fixed.requantize(sample, out_pt, width=out_w, round_mode=mode)
    out = fixed.FixedOutput(m, "quantized", width=out_w, point=out_pt,
                            signed=signed)
    out.assign_raw(result.value)
    m.Output("o_exact", 1).assign(result.exact)
    m.Output("o_rounded", 1).assign(result.rounded)
    m.Output("o_saturated", 1).assign(result.saturated)
    return m


def case(name, in_w, in_pt, out_w, out_pt, signed, mode, rows):
    cwd = Path(__file__).resolve().parent / name
    cwd.mkdir(exist_ok=True)
    m = build(in_w, in_pt, out_w, out_pt, signed, mode)
    m.to_verilog(str(cwd / "candidate.v"))
    sgn = "signed" if signed else ""
    stim = "\n".join(
        f"sample_in={v}; #2; "
        f"$display(\"SAMPLE %0d %b %b %b\",quantized,o_exact,o_rounded,o_saturated);"
        for v in rows)
    bench = f"""module bench;
reg {sgn} [{in_w}-1:0] sample_in=0;
wire {sgn} [{out_w}-1:0] quantized;
wire o_exact, o_rounded, o_saturated;
candidate dut(sample_in,quantized,o_exact,o_rounded,o_saturated);
initial begin
{stim}
$finish;
end endmodule
"""
    (cwd / "bench.v").write_text(bench, encoding="ascii")
    run(["iverilog", "-g2012", "-s", "bench", "-o", "trace.vvp",
         "candidate.v", "bench.v"], cwd)
    log = run(["vvp", "trace.vvp"], cwd)
    got = []
    for line in re.findall(r"^SAMPLE (.+)$", log, re.M):
        p = line.split()
        got.append((int(p[0]), int(p[1]), int(p[2]), int(p[3])))
    expect = [ref(v, in_pt, out_w, out_pt, signed, mode) for v in rows]
    ok = got == expect
    print(json.dumps({"case": name, "ok": ok}))
    if not ok:
        for v, g, e in zip(rows, got, expect):
            if g != e:
                print("  MISMATCH raw=", v, "got=", g, "expect=", e)
    return ok


def main():
    results = []
    # Signed 10/3 -> 4/0, half-even: ties, boundaries, saturation, exact.
    rows = [12, 20, -12, -20, -63, 60, 61, 83, -84, -2, -4, 4, 56,
            0, 7, -7, 8, -8, 57, -57]
    results.append(case("even_signed", 10, 3, 4, 0, True,
                        fixed.ROUND_EVEN, rows))
    # Same rows with round-toward-zero: half ties truncate magnitude.
    results.append(case("zero_signed", 10, 3, 4, 0, True,
                        fixed.ROUND_ZERO, rows))
    # Unsigned narrowing.
    urows = [0, 1, 4, 7, 8, 100, 120, 127, 128, 255, 56]
    results.append(case("even_unsigned", 8, 3, 4, 0, False,
                        fixed.ROUND_EVEN, urows))
    # Widening (negative diff): pure left shift, always exact.
    wrows = [1, 2, -1, -2, 7, -8]
    results.append(case("widen", 4, 0, 8, 2, True,
                        fixed.ROUND_EVEN, wrows))
    # Same point different width: saturation only.
    srows = [0, 1, -1, 7, -8, 8, -9, 100, -100]
    results.append(case("saturate_only", 8, 0, 4, 0, True,
                        fixed.ROUND_EVEN, srows))
    print("ALL PASS" if all(results) else "FAILURE")


if __name__ == "__main__":
    main()
