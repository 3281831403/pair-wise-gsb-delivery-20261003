"""Measure signed fixed-point conversion and packed mixed-scale comparison in RTL."""

from pathlib import Path
import json
import re
import sys

from veriloggen import Module
from veriloggen.core import vtypes
from veriloggen.types import fixed

from check_sources import SOURCES, environment, run


def conversion(mode):
    model=Module("candidate")
    value=fixed.FixedInput(model,"sample_in",width=10,point=3,signed=True)
    result=fixed.FixedOutput(model,"quantized",width=4,point=0,signed=True)
    if mode=="shortcut":
        raw=model.Wire("raw_integer",10,signed=True)
        raw.assign(vtypes.Divide(vtypes.SystemTask("signed",value.raw),vtypes.Int(8,10,signed=True)))
        too_low=vtypes.LessThan(raw,vtypes.Int(-8,10,signed=True))
        too_high=vtypes.GreaterThan(raw,vtypes.Int(7,10,signed=True))
        result.raw.assign(vtypes.Mux(too_low,vtypes.Int(-8,4,signed=True),
            vtypes.Mux(too_high,vtypes.Int(7,4,signed=True),raw)))
    else:
        result.assign(value)
    rows=[12,20,-12,-20,-63,60,61,83,-84,-2,-4,4,56]
    stimulus="\n".join(f"sample_in={value}; #2; $display(\"SAMPLE %0d\",quantized);" for value in rows)
    bench=f"""module bench;
reg signed [9:0] sample_in=0;
wire signed [3:0] quantized;
candidate dut(sample_in,quantized);
initial begin
{stimulus}
$finish;
end endmodule
"""
    truth=[max(-8,min(7,round(v/8))) for v in rows]
    return model,bench,truth


def comparable(mode):
    model=Module("candidate")
    signed_side=fixed.FixedInput(model,"left_side",width=8,point=4,signed=True)
    unsigned_side=fixed.FixedInput(model,"right_side",width=8,point=7,signed=False)
    low=model.Output("is_less")
    same=model.Output("same")
    if mode=="shortcut":
        low.assign(signed_side.raw < unsigned_side.raw)
        same.assign(signed_side.raw == unsigned_side.raw)
    else:
        low.assign(signed_side < unsigned_side)
        same.assign(signed_side == unsigned_side)
    rows=[(-2,126),(16,128),(16,129),(16,127),(-128,255),(0,0),(1,8)]
    stimulus="\n".join(f"left_side={l}; right_side={r}; #2; $display(\"SAMPLE %b %b\",is_less,same);" for l,r in rows)
    bench=f"""module bench;
reg signed [7:0] left_side=0;
reg [7:0] right_side=0;
wire is_less,same;
candidate dut(left_side,right_side,is_less,same);
initial begin
{stimulus}
$finish;
end endmodule
"""
    truth=[[int(l*8<r),int(l*8==r)] for l,r in rows]
    return model,bench,truth


def main():
    case,mode=sys.argv[1:]
    model,bench,truth={"fixed-requantization":conversion,"fixed-mixed-order":comparable}[case](mode)
    model.to_verilog("candidate.v")
    candidate=Path("bench.v")
    candidate.write_text(bench,encoding="ascii")
    env=environment(SOURCES/"veriloggen")
    observed={"case":case,"variant":mode,"reference":truth}
    for key,argv in (
        ("compile",["iverilog","-g2012","-s","bench","-o","trace.vvp","candidate.v","bench.v"]),
        ("simulate",["vvp","trace.vvp"]),
        ("synth",["yosys","-Q","-T","-p","read_verilog candidate.v; hierarchy -top candidate; proc; opt; select -assert-none t:$dlatch t:$adlatch; stat"])):
        status,log=run(argv,Path.cwd(),env)
        Path(f"{key}.log").write_text(log,encoding="utf-8")
        if status["exit_code"]:
            raise RuntimeError(log[-1200:])
        if key=="simulate":
            lines=re.findall(r"^SAMPLE (.+)$",log,re.M)
            observed["rtl"]=[list(map(int,line.split())) if " " in line else int(line) for line in lines]
    print(json.dumps(observed))


if __name__=="__main__":
    main()
