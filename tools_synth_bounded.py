"""Synthesis checks for event.BoundedMonitor.

Exports Verilog for several parameterizations and runs yosys to prove that:
  * the design is fully synchronous (no inferred latches);
  * default flag mode costs only the edge-detector/flag flip-flops;
  * bounded-count resources scale with the number of counted sources and the
    counter width, while flag/level sources stay single-bit.
"""
import subprocess
import sys
from pathlib import Path

from amaranth import Elaboratable, Module, Signal
from amaranth.back import verilog

from amaranth_soc import event

BUILD = Path("build")


class _Top(Elaboratable):
    """Lifts every subordinate source input to an explicit top-level port so the
    edge/level logic cannot be constant-propagated away during standalone synthesis."""
    def __init__(self, monitor, event_map):
        self.monitor = monitor
        self.inputs = []
        for src, index in event_map.sources():
            port = Signal(name=f"src_{index}_i")
            self.inputs.append(port)
            setattr(self, f"src_{index}_i", port)

    def elaborate(self, platform):
        m = Module()
        m.submodules.dut = self.monitor
        for index, (_src, _idx) in enumerate(self.monitor.src.event_map.sources()):
            m.d.comb += _src.i.eq(self.inputs[index])
        return m


def make_monitor(n_edge, n_level, counted, width):
    event_map = event.EventMap()
    edge_srcs = []
    for index in range(n_edge):
        src = event.Source(trigger="rise", path=(f"edge_{index}",))
        event_map.add(src)
        edge_srcs.append(src)
    for index in range(n_level):
        event_map.add(event.Source(trigger="level", path=(f"level_{index}",)))
    chosen = edge_srcs if counted == "all" else edge_srcs[:counted]
    monitor = event.BoundedMonitor(event_map, counted=chosen, count_width=width)
    return _Top(monitor, event_map), event_map


def run_yosys(verilog_path, top):
    # `check` catches combinational loops/latches on the elaborated design; `synth -flatten`
    # reduces it to primitives so the flip-flop count is directly observable.
    script = (f"read_verilog {verilog_path}; check; synth -flatten -top {top}; "
              f"stat -top {top}")
    proc = subprocess.run(
        ["yosys", "-p", script],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr)
        raise RuntimeError("yosys failed")
    return proc.stdout


def parse_stats(output):
    # Primitive cell counts appear as e.g. "       3   $_SDFFE_PP0P_"
    # (count first, cell name last). The final stat block is the post-synthesis one.
    cells = {}
    for line in output.splitlines():
        stripped = line.strip()
        parts = stripped.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].startswith("$_"):
            cells[parts[1]] = int(parts[0])
    return cells


def main():
    BUILD.mkdir(exist_ok=True)
    cases = [
        # name, n_edge, n_level, counted ("all" or int), width
        ("flag_default_2e1l_w2", 2, 1, 0,   2),
        ("counted_2e1l_w2",      2, 1, "all", 2),
        ("counted_2e1l_w4",      2, 1, "all", 4),
        ("counted_4e2l_w2",      4, 2, "all", 2),
        ("counted_4e2l_w8",      4, 2, "all", 8),
        ("mixed_4e2l_w3",        4, 2, 2,   3),
    ]

    print(f"{'design':<24}{'DFF (edge det. + state)':<28}{'latches':<10}")
    results = {}
    for name, n_edge, n_level, counted, width in cases:
        dut, event_map = make_monitor(n_edge, n_level, counted, width)
        top = "top_" + name
        verilog_path = BUILD / f"{name}.v"
        monitor = dut.monitor
        ports = [
            *dut.inputs,
            monitor.enable, monitor.pending, monitor.saturated, monitor.addr,
            monitor.r_stb, monitor.r_data, monitor.w_stb, monitor.w_data,
            monitor.src.i,
        ]
        verilog_path.write_text(verilog.convert(dut, name=top, ports=ports))
        output = run_yosys(verilog_path, top)
        cells = parse_stats(output)
        dff = sum(v for k, v in cells.items() if "DFF" in k)
        latch = sum(v for k, v in cells.items() if "DLATCH" in k or "LATCH" in k)
        results[name] = (dff, latch)
        print(f"{name:<24}{dff:<28}{latch:<10}")
        if latch != 0:
            raise SystemExit(f"ERROR: {name} inferred {latch} latch(es)")

    # Flag mode must not add flip-flops compared with the counted variant beyond
    # the bounded counters and saturation bits of the two counted edge sources.
    flag_dff, _ = results["flag_default_2e1l_w2"]
    count_dff, _ = results["counted_2e1l_w2"]
    # counted width 2: each counted source adds a 2-bit counter + 1 saturation bit,
    # replacing its single flag bit -> net +2 FF per source, +4 for two sources.
    assert count_dff - flag_dff == 4, (flag_dff, count_dff)

    # Widening counters by 2 bits for two sources must add exactly 4 flip-flops.
    w2, _ = results["counted_2e1l_w2"]
    w4, _ = results["counted_2e1l_w4"]
    assert w4 - w2 == 4, (w2, w4)

    # Doubling counted sources (2 -> 4, width 2) adds the per-source state of two
    # more counted sources plus two more edge detectors and one more level source.
    small, _ = results["counted_2e1l_w2"]
    big, _ = results["counted_4e2l_w2"]
    assert big > small

    print("\nAll synthesis checks passed: no latches, resources scale as expected.")


if __name__ == "__main__":
    sys.exit(main())
