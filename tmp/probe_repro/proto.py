"""Prototype round-half-even + saturation datapath and simulate it."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess

from veriloggen import Module
from veriloggen.core import vtypes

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


def round_even_narrow(m, value, shift, out_width, signed=True):
    """value width W, right shift by `shift` with round-half-even, then saturate."""
    if shift <= 0:
        rounded = value
    else:
        width = value.get_width()
        sign = value[width - 1] if signed else vtypes.Int(0)
        magnitude = m.TmpWire(width, signed=True, prefix="proto_mag")
        magnitude.assign(vtypes.Mux(sign, vtypes.Unot(value) + 1, value))
        mainpart = m.TmpWire(width, signed=True, prefix="proto_main")
        mainpart.assign(vtypes.Sra(magnitude, shift) if signed
                        else magnitude >> shift)
        mask = vtypes.Repeat(vtypes.Int(1, 1), shift)
        fragment = m.TmpWire(shift, prefix="proto_frag")
        fragment.assign(magnitude & mask)
        half = 1 << (shift - 1)
        lsb = m.TmpWire(1, prefix="proto_lsb")
        lsb.assign(vtypes.And(mainpart, vtypes.Int(1, width=1)))
        round_up = vtypes.Ors(vtypes.GreaterThan(fragment, half),
                              vtypes.Ands(vtypes.Eq(fragment, half), lsb))
        rounded_mag = m.TmpWire(width, signed=True, prefix="proto_rmag")
        rounded_mag.assign(mainpart +
                           vtypes.Mux(round_up, vtypes.Int(1), vtypes.Int(0)))
        rounded = m.TmpWire(width, signed=True, prefix="proto_round")
        rounded.assign(vtypes.Mux(sign, vtypes.Unot(rounded_mag) + 1, rounded_mag))
    if signed:
        vmax = (1 << (out_width - 1)) - 1
        vmin = -(1 << (out_width - 1))
        sat = vtypes.Mux(rounded > vmax, vmax,
                         vtypes.Mux(rounded < vmin, vmin, rounded))
    else:
        vmax = (1 << out_width) - 1
        sat = vtypes.Mux(rounded > vmax, vmax, rounded)
    return sat


def build():
    m = Module("candidate")
    sample = m.Input("sample_in", 10, signed=True)
    out = m.Output("quantized", 4, signed=True)
    out.assign(round_even_narrow(m, sample, 3, 4))
    return m


def main():
    cwd = Path(__file__).resolve().parent
    m = build()
    m.to_verilog(str(cwd / "proto.v"))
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
    (cwd / "proto_bench.v").write_text(bench, encoding="ascii")
    run(["iverilog", "-g2012", "-s", "bench", "-o", "proto.vvp",
         "proto.v", "proto_bench.v"], cwd)
    log = run(["vvp", "proto.vvp"], cwd)
    rtl = [int(x) for x in re.findall(r"^SAMPLE (-?\d+)$", log, re.M)]
    ref = [2, 2, -2, -2, -8, 7, 7, 7, -8, 0, 0, 0, 7]
    print(json.dumps({"reference": ref, "rtl": rtl, "match": rtl == ref}))
    print((cwd / "proto.v").read_text())


if __name__ == "__main__":
    main()
