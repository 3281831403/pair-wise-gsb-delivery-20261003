"""Export PulseFIFO designs to Verilog for external tooling and synthesis."""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amaranth.back import verilog

from pulse_sync.harness import PulseSyncTop


def export(depth, simple, out_path):
    top = PulseSyncTop(depth, simple=simple)
    ports = [
        top.f_clk, top.s_clk,
        top.rst,
        top.dut.f_event, top.dut.f_ready, top.dut.f_level,
        top.dut.s_ack, top.dut.s_pulse, top.dut.s_level,
    ]
    text = verilog.convert(top, name="pulse_sync_top", ports=ports,
                            emit_src=False)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", newline="\n") as handle:
        handle.write(text)
    print(f"wrote {out_path} ({len(text)} bytes)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--depth", type=int, default=4)
    parser.add_argument("--simple", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    out_path = args.out or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "build",
        f"pulse_sync_{'simple' if args.simple else 'fifo'}_d{args.depth}.v")
    export(args.depth, args.simple, out_path)


if __name__ == "__main__":
    main()
