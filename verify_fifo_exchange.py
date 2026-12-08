"""End-to-end verification for the full-exchange synchronous FIFO.

Run from the repository root:

    .venv\\Scripts\\python.exe verify_fifo_exchange.py

The script builds the same directed cycle plan for every depth, executes it in
the Amaranth simulator, generates Verilog, runs the plan in Icarus Verilog,
and checks Yosys synthesis reports for latches and memory-bank count.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
from collections import deque
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent
ARTIFACT_DIR = ROOT / "fifo_exchange_artifacts"
WIDTH = 8
DEPTHS = (1, 3, 5)
BLOCKED_DATA = 0xEF
AFTER_EMPTY_DATA = 0x5A


@dataclass
class Cycle:
    index: int
    phase: str
    rst: int
    w_en: int
    r_en: int
    w_data: int
    check: bool = True
    expected_level: int | None = None
    expected_full: int | None = None
    expected_empty: int | None = None
    expected_w_rdy: int | None = None
    expected_r_rdy: int | None = None
    expected_w_accept: int | None = None
    expected_r_accept: int | None = None
    expected_r_data: int | None = None


@dataclass
class Scenario:
    depth: int
    cycles: list[Cycle]
    expected_reads: list[int]
    accepted_writes: list[int]
    rejected_writes: list[int]
    phase_ranges: dict[str, tuple[int, int]]


class ScenarioBuilder:
    def __init__(self, depth: int):
        self.depth = depth
        self.queue: deque[int] = deque()
        self.cycles: list[Cycle] = []
        self.expected_reads: list[int] = []
        self.accepted_writes: list[int] = []
        self.rejected_writes: list[int] = []
        self.phase_ranges: dict[str, tuple[int, int]] = {}

    def begin_phase(self, name: str) -> None:
        self.phase_ranges[name] = (len(self.cycles), len(self.cycles))

    def end_phase(self, name: str) -> None:
        start, _ = self.phase_ranges[name]
        self.phase_ranges[name] = (start, len(self.cycles))

    def reset(self, phase: str, cycles: int = 2) -> None:
        self.begin_phase(phase)
        for offset in range(cycles):
            self.cycles.append(Cycle(
                index=len(self.cycles),
                phase=f"{phase}_{offset}",
                rst=1,
                w_en=0,
                r_en=0,
                w_data=0,
                check=False,
            ))
        self.queue.clear()
        self.end_phase(phase)

    def add(
        self,
        phase: str,
        *,
        w_en: int = 0,
        r_en: int = 0,
        w_data: int = 0,
        check: bool = True,
    ) -> Cycle:
        index = len(self.cycles)
        level = len(self.queue)
        full = int(level == self.depth)
        empty = int(level == 0)
        do_read = int(bool(self.queue) and bool(r_en))
        w_rdy = int(level < self.depth or (full and do_read))
        do_write = int(bool(w_en) and bool(w_rdy))
        expected_r_data = self.queue[0] if self.queue else None

        cycle = Cycle(
            index=index,
            phase=phase,
            rst=0,
            w_en=int(w_en),
            r_en=int(r_en),
            w_data=int(w_data),
            check=check,
            expected_level=level,
            expected_full=full,
            expected_empty=empty,
            expected_w_rdy=w_rdy,
            expected_r_rdy=int(bool(self.queue)),
            expected_w_accept=do_write,
            expected_r_accept=do_read,
            expected_r_data=expected_r_data,
        )
        self.cycles.append(cycle)

        if do_read:
            self.expected_reads.append(self.queue.popleft())
        if do_write:
            self.queue.append(w_data)
            self.accepted_writes.append(w_data)
        elif w_en:
            self.rejected_writes.append(w_data)

        return cycle

    def build(self) -> Scenario:
        self.reset("initial_reset", 2)
        self.add("reset_release_idle")

        self.begin_phase("fill_to_full")
        for index in range(self.depth):
            self.add(f"fill_{index}", w_en=1, w_data=0x10 + index)
        self.end_phase("fill_to_full")

        exchange_rounds = 2 * self.depth + 4
        self.begin_phase("full_exchange")
        for round_index in range(exchange_rounds):
            self.add(
                f"full_exchange_{round_index}",
                w_en=1,
                r_en=1,
                w_data=0x40 + round_index,
            )
        self.end_phase("full_exchange")

        self.begin_phase("read_paused_full")
        self.add("blocked_full_write", w_en=1, w_data=BLOCKED_DATA)
        for index in range(3):
            self.add(f"read_paused_idle_{index}")
        self.end_phase("read_paused_full")

        self.begin_phase("drain_confirmed")
        for index in range(self.depth):
            self.add(f"drain_{index}", r_en=1)
        self.end_phase("drain_confirmed")

        self.begin_phase("empty_latency")
        for index in range(2):
            self.add(f"empty_read_idle_{index}", r_en=1)
        self.add("post_empty_write", w_en=1, w_data=AFTER_EMPTY_DATA)
        self.add("post_empty_read", r_en=1)
        self.add("post_empty_idle", r_en=1)
        self.end_phase("empty_latency")

        self.begin_phase("reset_cutoff_old_fill")
        for index in range(self.depth):
            self.add(f"reset_old_fill_{index}", w_en=1, w_data=0x20 + index)
        self.end_phase("reset_cutoff_old_fill")

        self.reset("cutoff_reset", 2)

        self.begin_phase("reset_cutoff_verify")
        self.add("after_reset_read_attempt_0", r_en=1)
        self.add("after_reset_read_attempt_1", r_en=1)
        for index in range(self.depth):
            self.add(f"after_reset_new_fill_{index}", w_en=1, w_data=0x80 + index)
        for index in range(self.depth):
            self.add(f"after_reset_new_drain_{index}", r_en=1)
        self.add("final_empty_idle", r_en=1)
        self.end_phase("reset_cutoff_verify")

        return Scenario(
            depth=self.depth,
            cycles=self.cycles,
            expected_reads=self.expected_reads,
            accepted_writes=self.accepted_writes,
            rejected_writes=self.rejected_writes,
            phase_ranges=self.phase_ranges,
        )


def build_scenario(depth: int) -> Scenario:
    return ScenarioBuilder(depth).build()


def find_tool(name: str) -> Path:
    executable = shutil.which(name)
    if executable:
        return Path(executable)
    suffix = ".exe" if os.name == "nt" else ""
    candidate = (
        ROOT.parents[2]
        / "tools"
        / "cad"
        / "oss-cad-suite"
        / "bin"
        / f"{name}{suffix}"
    )
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"Required tool {name!r} was not found on PATH or in {candidate}")


def write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def generate_verilog(depth: int, artifact_dir: Path) -> tuple[Path, str]:
    from amaranth.back import verilog
    from amaranth.lib.fifo_exchange import FullExchangeSyncFIFO

    fifo = FullExchangeSyncFIFO(width=WIDTH, depth=depth)
    module_name = f"FullExchangeSyncFIFO_d{depth}"
    ports = [
        fifo.w_data,
        fifo.w_en,
        fifo.w_rdy,
        fifo.w_level,
        fifo.r_data,
        fifo.r_en,
        fifo.r_rdy,
        fifo.r_level,
        fifo.level,
        fifo.full,
        fifo.empty,
        fifo.w_accept,
        fifo.r_accept,
    ]
    text = verilog.convert(fifo, ports=ports, name=module_name)
    path = artifact_dir / f"full_exchange_fifo_d{depth}.v"
    path.write_text(text, encoding="utf-8")
    return path, module_name


def run_amaranth(depth: int, scenario: Scenario, artifact_dir: Path) -> dict:
    from amaranth import ClockDomain, Elaboratable, Module, Signal
    from amaranth.sim import Simulator, Period
    from amaranth.lib.fifo_exchange import FullExchangeSyncFIFO

    class SimulationTop(Elaboratable):
        def __init__(self):
            self.rst = Signal()
            self.clock_domain = ClockDomain(name="sync")
            self.fifo = FullExchangeSyncFIFO(width=WIDTH, depth=depth)

        def elaborate(self, platform):
            module = Module()
            module.domains += self.clock_domain
            module.d.comb += self.clock_domain.rst.eq(self.rst)
            module.submodules.fifo = self.fifo
            return module

    top = SimulationTop()
    simulator = Simulator(top)
    simulator.add_clock(Period(ns=10), domain=top.clock_domain)

    rows: list[dict] = []
    errors: list[str] = []
    actual_reads: list[int] = []

    async def testbench(ctx):
        fifo = top.fifo
        for cycle in scenario.cycles:
            ctx.set(top.rst, cycle.rst)
            ctx.set(fifo.w_data, cycle.w_data)
            ctx.set(fifo.w_en, cycle.w_en)
            ctx.set(fifo.r_en, cycle.r_en)

            actual = {
                "act_level": ctx.get(fifo.level),
                "act_full": ctx.get(fifo.full),
                "act_empty": ctx.get(fifo.empty),
                "act_w_rdy": ctx.get(fifo.w_rdy),
                "act_r_rdy": ctx.get(fifo.r_rdy),
                "act_w_accept": ctx.get(fifo.w_accept),
                "act_r_accept": ctx.get(fifo.r_accept),
                "act_r_data": ctx.get(fifo.r_data),
            }
            row = {**asdict(cycle), **actual}
            rows.append(row)

            if cycle.check:
                comparisons = (
                    ("level", cycle.expected_level, actual["act_level"]),
                    ("full", cycle.expected_full, actual["act_full"]),
                    ("empty", cycle.expected_empty, actual["act_empty"]),
                    ("w_rdy", cycle.expected_w_rdy, actual["act_w_rdy"]),
                    ("r_rdy", cycle.expected_r_rdy, actual["act_r_rdy"]),
                    ("w_accept", cycle.expected_w_accept, actual["act_w_accept"]),
                    ("r_accept", cycle.expected_r_accept, actual["act_r_accept"]),
                    ("r_data", cycle.expected_r_data, actual["act_r_data"]),
                )
                for signal_name, expected, observed in comparisons:
                    if expected is not None and expected != observed:
                        errors.append(
                            f"Amaranth D={depth} cycle {cycle.index} "
                            f"({cycle.phase}) {signal_name}: "
                            f"expected {expected}, observed {observed}"
                        )

            if actual["act_r_accept"]:
                actual_reads.append(actual["act_r_data"])

            await ctx.tick(top.clock_domain)

    simulator.add_testbench(testbench)
    vcd_path = artifact_dir / f"amaranth_d{depth}.vcd"
    gtkw_path = artifact_dir / f"amaranth_d{depth}.gtkw"
    traces = [
        top.clock_domain.clk,
        top.rst,
        top.fifo.w_data,
        top.fifo.w_en,
        top.fifo.w_rdy,
        top.fifo.w_accept,
        top.fifo.r_data,
        top.fifo.r_en,
        top.fifo.r_rdy,
        top.fifo.r_accept,
        top.fifo.level,
        top.fifo.full,
        top.fifo.empty,
        top.fifo.w_level,
        top.fifo.r_level,
    ]
    with simulator.write_vcd(str(vcd_path), gtkw_file=str(gtkw_path), traces=traces):
        simulator.run()

    csv_path = artifact_dir / f"amaranth_trace_d{depth}.csv"
    fieldnames = list(asdict(scenario.cycles[0]).keys()) + [
        "act_level",
        "act_full",
        "act_empty",
        "act_w_rdy",
        "act_r_rdy",
        "act_w_accept",
        "act_r_accept",
        "act_r_data",
    ]
    write_csv(csv_path, fieldnames, rows)

    if actual_reads != scenario.expected_reads:
        errors.append(
            f"Amaranth D={depth} read order mismatch: "
            f"expected {scenario.expected_reads}, observed {actual_reads}"
        )

    exchange_start, exchange_end = scenario.phase_ranges["full_exchange"]
    exchange_rows = rows[exchange_start:exchange_end]
    if len(exchange_rows) != 2 * depth + 4:
        errors.append(f"Amaranth D={depth}: unexpected exchange cycle count")
    for row in exchange_rows:
        if not row["act_w_accept"] or not row["act_r_accept"]:
            errors.append(
                f"Amaranth D={depth} exchange cycle {row['cycle']} "
                f"({row['phase']}) did not transfer both directions"
            )

    blocked_index = next(c.index for c in scenario.cycles if c.phase == "blocked_full_write")
    blocked_row = rows[blocked_index]
    if blocked_row["act_w_accept"] or blocked_row["act_level"] != depth:
        errors.append(
            f"Amaranth D={depth}: blocked write cycle was not rejected at full"
        )
    if BLOCKED_DATA in actual_reads:
        errors.append(f"Amaranth D={depth}: rejected word {BLOCKED_DATA:#x} was read")

    return {
        "rows": rows,
        "errors": errors,
        "actual_reads": actual_reads,
        "csv": csv_path,
        "vcd": vcd_path,
        "gtkw": gtkw_path,
        "cycle_count": len(rows),
    }


def verilog_literal(value: int, width: int = 8) -> str:
    return f"{width}'h{value:0{width // 4}x}"


def write_verilog_testbench(
    depth: int, scenario: Scenario, artifact_dir: Path
) -> Path:
    cycles = scenario.cycles
    count = len(cycles)
    tb_name = f"tb_full_exchange_d{depth}"
    dut_name = f"FullExchangeSyncFIFO_d{depth}"
    csv_name = f"trace_verilog_d{depth}.csv"
    vcd_name = f"wave_verilog_d{depth}.vcd"
    level_bits = max(1, depth.bit_length())

    lines: list[str] = [
        "`timescale 1ns/1ps",
        f"module {tb_name};",
        "",
        "reg clk;",
        "reg rst;",
        "reg [7:0] w_data;",
        "reg w_en;",
        "reg r_en;",
        "",
        "wire [7:0] r_data;",
        "wire w_rdy;",
        "wire r_rdy;",
        f"wire [{level_bits - 1}:0] level;",
        f"wire [{level_bits - 1}:0] w_level;",
        f"wire [{level_bits - 1}:0] r_level;",
        "wire full;",
        "wire empty;",
        "wire w_accept;",
        "wire r_accept;",
        "",
        f"{dut_name} dut (",
        "    .clk(clk),",
        "    .rst(rst),",
        "    .w_data(w_data),",
        "    .w_en(w_en),",
        "    .w_rdy(w_rdy),",
        "    .w_level(w_level),",
        "    .r_data(r_data),",
        "    .r_en(r_en),",
        "    .r_rdy(r_rdy),",
        "    .r_level(r_level),",
        "    .level(level),",
        "    .full(full),",
        "    .empty(empty),",
        "    .w_accept(w_accept),",
        "    .r_accept(r_accept)",
        ");",
        "",
        "initial clk = 1'b0;",
        "always #5 clk = ~clk;",
        "",
        "initial begin",
        f'    $dumpfile("{vcd_name}");',
        f"    $dumpvars(0, {tb_name});",
        "end",
        "",
        "initial begin",
        "    #100000;",
        f'    $display("VERILOG_TIMEOUT depth={depth}");',
        "    $finish;",
        "end",
        "",
        f"localparam integer CYCLES = {count};",
        "reg [7:0] c_w_data [0:CYCLES-1];",
        "reg c_rst [0:CYCLES-1];",
        "reg c_w_en [0:CYCLES-1];",
        "reg c_r_en [0:CYCLES-1];",
        f"reg [{level_bits - 1}:0] c_exp_level [0:CYCLES-1];",
        "reg c_exp_full [0:CYCLES-1];",
        "reg c_exp_empty [0:CYCLES-1];",
        "reg c_exp_w_rdy [0:CYCLES-1];",
        "reg c_exp_r_rdy [0:CYCLES-1];",
        "reg c_exp_w_accept [0:CYCLES-1];",
        "reg c_exp_r_accept [0:CYCLES-1];",
        "reg [7:0] c_exp_r_data [0:CYCLES-1];",
        "reg c_check [0:CYCLES-1];",
        "",
        "integer i;",
        "integer errors;",
        "integer trace_fd;",
        "",
        "initial begin",
        "    errors = 0;",
        f'    trace_fd = $fopen("{csv_name}", "w");',
        '    $fwrite(trace_fd, "cycle,rst,w_en,r_en,w_data,level,full,empty,w_rdy,r_rdy,w_accept,r_accept,r_data\\\\n");',
    ]

    for cycle in cycles:
        expected_level = cycle.expected_level if cycle.expected_level is not None else 0
        expected_r_data = cycle.expected_r_data if cycle.expected_r_data is not None else 0
        lines.extend([
            f"    c_w_data[{cycle.index}] = {verilog_literal(cycle.w_data)};",
            f"    c_rst[{cycle.index}] = 1'b{cycle.rst};",
            f"    c_w_en[{cycle.index}] = 1'b{cycle.w_en};",
            f"    c_r_en[{cycle.index}] = 1'b{cycle.r_en};",
            f"    c_exp_level[{cycle.index}] = {level_bits}'d{expected_level};",
            f"    c_exp_full[{cycle.index}] = 1'b{cycle.expected_full or 0};",
            f"    c_exp_empty[{cycle.index}] = 1'b{cycle.expected_empty or 0};",
            f"    c_exp_w_rdy[{cycle.index}] = 1'b{cycle.expected_w_rdy or 0};",
            f"    c_exp_r_rdy[{cycle.index}] = 1'b{cycle.expected_r_rdy or 0};",
            f"    c_exp_w_accept[{cycle.index}] = 1'b{cycle.expected_w_accept or 0};",
            f"    c_exp_r_accept[{cycle.index}] = 1'b{cycle.expected_r_accept or 0};",
            f"    c_exp_r_data[{cycle.index}] = {verilog_literal(expected_r_data)};",
            f"    c_check[{cycle.index}] = 1'b{1 if cycle.check else 0};",
        ])

    lines.extend([
        "",
        "    for (i = 0; i < CYCLES; i = i + 1) begin",
        "        if (i != 0) @(negedge clk);",
        "        rst = c_rst[i];",
        "        w_en = c_w_en[i];",
        "        r_en = c_r_en[i];",
        "        w_data = c_w_data[i];",
        "        #1;",
        "",
        "        if (c_check[i]) begin",
        "            if (level !== c_exp_level[i]) begin",
        '                $display("ERROR cycle %0d level expected %0d got %0d", i, c_exp_level[i], level);',
        "                errors = errors + 1;",
        "            end",
        "            if (full !== c_exp_full[i]) begin",
        '                $display("ERROR cycle %0d full expected %0d got %0d", i, c_exp_full[i], full);',
        "                errors = errors + 1;",
        "            end",
        "            if (empty !== c_exp_empty[i]) begin",
        '                $display("ERROR cycle %0d empty expected %0d got %0d", i, c_exp_empty[i], empty);',
        "                errors = errors + 1;",
        "            end",
        "            if (w_rdy !== c_exp_w_rdy[i]) begin",
        '                $display("ERROR cycle %0d w_rdy expected %0d got %0d", i, c_exp_w_rdy[i], w_rdy);',
        "                errors = errors + 1;",
        "            end",
        "            if (r_rdy !== c_exp_r_rdy[i]) begin",
        '                $display("ERROR cycle %0d r_rdy expected %0d got %0d", i, c_exp_r_rdy[i], r_rdy);',
        "                errors = errors + 1;",
        "            end",
        "            if (w_accept !== c_exp_w_accept[i]) begin",
        '                $display("ERROR cycle %0d w_accept expected %0d got %0d", i, c_exp_w_accept[i], w_accept);',
        "                errors = errors + 1;",
        "            end",
        "            if (r_accept !== c_exp_r_accept[i]) begin",
        '                $display("ERROR cycle %0d r_accept expected %0d got %0d", i, c_exp_r_accept[i], r_accept);',
        "                errors = errors + 1;",
        "            end",
        "            if (r_rdy && r_accept && (r_data !== c_exp_r_data[i])) begin",
        '                $display("ERROR cycle %0d r_data expected %02h got %02h", i, c_exp_r_data[i], r_data);',
        "                errors = errors + 1;",
        "            end",
        "        end",
        "",
        '        $fwrite(trace_fd, "%0d,%0d,%0d,%0d,%02h,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%02h\\\\n",',
        "            i, rst, w_en, r_en, w_data, level, full, empty,",
        "            w_rdy, r_rdy, w_accept, r_accept, r_data);",
        "        @(posedge clk);",
        "    end",
        "",
        "    #2;",
        "    $fclose(trace_fd);",
        "    if (errors == 0)",
        f'        $display("VERILOG_PASS depth={depth} cycles=%0d", CYCLES);',
        "    else",
        f'        $display("VERILOG_FAIL depth={depth} errors=%0d", errors);',
        "    $finish;",
        "end",
        "",
        "endmodule",
        "",
    ])

    verilog_text = "\n".join(lines)
    verilog_text = re.sub(r"\\{2,}n", r"\\n", verilog_text)
    path = artifact_dir / f"tb_full_exchange_d{depth}.v"
    path.write_text(verilog_text, encoding="utf-8")
    return path


def parse_verilog_trace(path: Path, scenario: Scenario) -> list[str]:
    errors: list[str] = []
    if not path.is_file():
        return [f"Verilog trace missing: {path}"]
    with path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) != len(scenario.cycles):
        errors.append(
            f"Verilog D={scenario.depth}: trace has {len(rows)} rows, "
            f"expected {len(scenario.cycles)}"
        )
    actual_reads: list[int] = []
    for cycle, row in zip(scenario.cycles, rows):
        if cycle.check:
            checks = (
                ("level", cycle.expected_level, int(row["level"])),
                ("full", cycle.expected_full, int(row["full"])),
                ("empty", cycle.expected_empty, int(row["empty"])),
                ("w_rdy", cycle.expected_w_rdy, int(row["w_rdy"])),
                ("r_rdy", cycle.expected_r_rdy, int(row["r_rdy"])),
                ("w_accept", cycle.expected_w_accept, int(row["w_accept"])),
                ("r_accept", cycle.expected_r_accept, int(row["r_accept"])),
            )
            for name, expected, observed in checks:
                if expected is not None and expected != observed:
                    errors.append(
                        f"Verilog D={scenario.depth} cycle {cycle.index} "
                        f"({cycle.phase}) {name}: expected {expected}, observed {observed}"
                    )
            if cycle.expected_r_data is not None and int(row["r_accept"]):
                observed_data = int(row["r_data"], 16)
                if observed_data != cycle.expected_r_data:
                    errors.append(
                        f"Verilog D={scenario.depth} cycle {cycle.index} "
                        f"r_data: expected {cycle.expected_r_data:#x}, "
                        f"observed {observed_data:#x}"
                    )
        if int(row["r_accept"]):
            actual_reads.append(int(row["r_data"], 16))
    if actual_reads != scenario.expected_reads:
        errors.append(
            f"Verilog D={scenario.depth} read order mismatch: "
            f"expected {scenario.expected_reads}, observed {actual_reads}"
        )
    if BLOCKED_DATA in actual_reads:
        errors.append(f"Verilog D={scenario.depth}: rejected word {BLOCKED_DATA:#x} was read")
    return errors


def run_icarus(depth: int, tb_path: Path, dut_path: Path, artifact_dir: Path) -> dict:
    iverilog = find_tool("iverilog")
    vvp = find_tool("vvp")
    vvp_path = artifact_dir / f"tb_full_exchange_d{depth}.vvp"
    compile_command = [
        str(iverilog),
        "-g2012",
        "-o",
        str(vvp_path),
        str(tb_path),
        str(dut_path),
    ]
    compiled = subprocess.run(
        compile_command,
        cwd=artifact_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    run_command = [str(vvp), str(vvp_path.name)]
    executed = subprocess.run(
        run_command,
        cwd=artifact_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    log_path = artifact_dir / f"icarus_d{depth}.log"
    log_text = "\n".join([
        "$ " + " ".join(compile_command),
        f"compile exit={compiled.returncode}",
        compiled.stdout,
        compiled.stderr,
        "$ " + " ".join(run_command),
        f"run exit={executed.returncode}",
        executed.stdout,
        executed.stderr,
    ])
    log_path.write_text(log_text, encoding="utf-8")

    errors: list[str] = []
    if compiled.returncode != 0:
        errors.append(f"Icarus D={depth} compilation failed; see {log_path.name}")
    if executed.returncode != 0:
        errors.append(f"Icarus D={depth} simulation failed; see {log_path.name}")
    if f"VERILOG_PASS depth={depth}" not in executed.stdout:
        errors.append(f"Icarus D={depth} self-check did not report VERILOG_PASS")
    trace_path = artifact_dir / f"trace_verilog_d{depth}.csv"
    scenario = build_scenario(depth)
    errors.extend(parse_verilog_trace(trace_path, scenario))

    return {
        "errors": errors,
        "log": log_path,
        "stdout": executed.stdout,
        "trace": trace_path,
        "vcd": artifact_dir / f"wave_verilog_d{depth}.vcd",
        "compile_returncode": compiled.returncode,
        "run_returncode": executed.returncode,
    }


def run_yosys(depth: int, dut_path: Path, artifact_dir: Path) -> dict:
    yosys = find_tool("yosys")
    module_name = f"FullExchangeSyncFIFO_d{depth}"
    synth_script = artifact_dir / f"yosys_synth_d{depth}.ys"
    memory_script = artifact_dir / f"yosys_memory_d{depth}.ys"
    synth_json = artifact_dir / f"yosys_synth_d{depth}.json"
    synth_log = artifact_dir / f"yosys_synth_d{depth}.log"
    memory_log = artifact_dir / f"yosys_memory_d{depth}.log"

    synth_script.write_text(
        f"read_verilog -sv {dut_path.name}\n"
        f"synth -top {module_name}\n"
        f"check\n"
        f"stat\n"
        f"write_json {synth_json.name}\n",
        encoding="utf-8",
    )
    memory_script.write_text(
        f"read_verilog -sv {dut_path.name}\n"
        f"hierarchy -top {module_name}\n"
        f"proc\n"
        f"opt\n"
        f"memory\n"
        f"stat\n",
        encoding="utf-8",
    )

    synth_proc = subprocess.run(
        [str(yosys), "-s", synth_script.name],
        cwd=artifact_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    synth_log.write_text(
        f"$ {yosys} -s {synth_script.name}\nexit={synth_proc.returncode}\n"
        f"{synth_proc.stdout}\n{synth_proc.stderr}",
        encoding="utf-8",
    )

    memory_proc = subprocess.run(
        [str(yosys), "-s", memory_script.name],
        cwd=artifact_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    memory_log.write_text(
        f"$ {yosys} -s {memory_script.name}\nexit={memory_proc.returncode}\n"
        f"{memory_proc.stdout}\n{memory_proc.stderr}",
        encoding="utf-8",
    )

    errors: list[str] = []
    if synth_proc.returncode != 0:
        errors.append(f"Yosys synthesis D={depth} failed; see {synth_log.name}")
    if memory_proc.returncode != 0:
        errors.append(f"Yosys memory report D={depth} failed; see {memory_log.name}")
    if "Found and reported 0 problems" not in synth_proc.stdout:
        errors.append(f"Yosys check D={depth} did not report zero problems")
    if re.search(r"(?m)^\s*\$latch\b", synth_proc.stdout):
        errors.append(f"Yosys D={depth} synthesis statistics contain a $latch cell")

    latch_cells = 0
    if synth_json.is_file():
        try:
            synthesis_json = json.loads(synth_json.read_text(encoding="utf-8"))
            for module in synthesis_json.get("modules", {}).values():
                latch_cells += sum(
                    1 for cell in module.get("cells", {}).values()
                    if cell.get("type") == "$latch"
                )
        except json.JSONDecodeError as exc:
            errors.append(f"Yosys JSON D={depth} could not be parsed: {exc}")
    if latch_cells:
        errors.append(f"Yosys JSON D={depth} contains {latch_cells} $latch cells")

    verilog_text = dut_path.read_text(encoding="utf-8")
    storage_declaration = re.search(
        r"\breg\s+\[(\d+):(\d+)\]\s+storage\s*"
        r"\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*;",
        verilog_text,
    )
    storage_declarations = 1 if storage_declaration else 0
    if storage_declarations != 1:
        errors.append(
            f"Generated Verilog D={depth} has {storage_declarations} storage arrays"
        )
    source_width = source_depth = None
    if storage_declaration:
        data_high, data_low, addr_high, addr_low = map(int, storage_declaration.groups())
        source_width = data_high - data_low + 1
        source_depth = abs(addr_high - addr_low) + 1
        if source_width != WIDTH or source_depth != depth:
            errors.append(
                f"Generated Verilog storage is {source_depth}x{source_width}, "
                f"expected {depth}x{WIDTH}"
            )

    mapping_lines = re.findall(r"Mapping memory\s+(\S+)", memory_proc.stdout)
    replacement_lines = re.findall(
        r"Replacing memory\s+(\S+)\s+with list of registers", memory_proc.stdout
    )
    memory_events = mapping_lines + replacement_lines
    storage_mappings = [name for name in memory_events if "storage" in name]
    other_memories = [name for name in memory_events if "storage" not in name]
    if storage_mappings != [r"\storage"]:
        errors.append(
            f"Yosys D={depth} memory mapping expected one \\storage bank, "
            f"got {storage_mappings}"
        )
    if other_memories:
        errors.append(f"Yosys D={depth} found additional memory banks: {other_memories}")
    mapping_match = re.search(
        r"created\s+(\d+)\s+\$dff cells and\s+0\s+static cells of width\s+(\d+)",
        memory_proc.stdout,
    )
    if mapping_match:
        mapped_depth = int(mapping_match.group(1))
        mapped_width = int(mapping_match.group(2))
        if mapped_depth != depth or mapped_width != WIDTH:
            errors.append(
                f"Yosys D={depth} storage mapped as {mapped_depth}x{mapped_width}"
            )
    elif depth != 1 or r"\storage" not in replacement_lines:
        errors.append(f"Yosys D={depth} did not report storage mapping dimensions")

    return {
        "errors": errors,
        "synth_log": synth_log,
        "memory_log": memory_log,
        "synth_json": synth_json,
        "latch_cells": latch_cells,
        "storage_declarations": storage_declarations,
        "storage_mappings": storage_mappings,
        "synth_returncode": synth_proc.returncode,
        "memory_returncode": memory_proc.returncode,
    }


def key_timeline_rows(scenario: Scenario, amaranth_result: dict) -> list[dict]:
    rows = amaranth_result["rows"]
    wanted_phases = {
        "fill_0",
        "full_exchange_0",
        f"full_exchange_{2 * scenario.depth + 3}",
        "blocked_full_write",
        f"drain_{scenario.depth - 1}",
        "post_empty_write",
        "cutoff_reset_0",
        "after_reset_new_drain_0",
    }
    return [
        {
            "cycle": row["index"],
            "phase": row["phase"],
            "level": row["act_level"],
            "full": row["act_full"],
            "w_rdy": row["act_w_rdy"],
            "w_accept": row["act_w_accept"],
            "r_rdy": row["act_r_rdy"],
            "r_accept": row["act_r_accept"],
            "w_data": f"{row['w_data']:02x}",
            "r_data": f"{row['act_r_data']:02x}",
        }
        for row in rows
        if row["phase"] in wanted_phases
    ]


def run_stock_comparison(artifact_dir: Path) -> dict:
    from amaranth.sim import Simulator, Period
    from amaranth.lib.fifo import SyncFIFO
    from amaranth.lib.fifo_exchange import FullExchangeSyncFIFO

    lines: list[str] = []

    def probe(fifo_cls, depth: int, label: str) -> None:
        fifo = fifo_cls(width=WIDTH, depth=depth)
        simulator = Simulator(fifo)
        simulator.add_clock(Period(ns=10))
        observed: dict[str, object] = {}

        async def testbench(ctx):
            await ctx.tick()
            for index in range(depth):
                ctx.set(fifo.w_data, 0x10 + index)
                ctx.set(fifo.w_en, 1)
                ctx.set(fifo.r_en, 0)
                await ctx.tick()
            ctx.set(fifo.w_data, 0x40)
            ctx.set(fifo.w_en, 1)
            ctx.set(fifo.r_en, 1)
            observed["before"] = {
                "level": ctx.get(fifo.level),
                "w_rdy": ctx.get(fifo.w_rdy),
                "r_rdy": ctx.get(fifo.r_rdy),
                "r_data": ctx.get(fifo.r_data),
                "write_accept": (
                    ctx.get(fifo.w_accept)
                    if hasattr(fifo, "w_accept")
                    else int(ctx.get(fifo.w_rdy) and ctx.get(fifo.w_en))
                ),
                "read_accept": (
                    ctx.get(fifo.r_accept)
                    if hasattr(fifo, "r_accept")
                    else int(ctx.get(fifo.r_rdy) and ctx.get(fifo.r_en))
                ),
            }
            await ctx.tick()
            observed["after_level"] = ctx.get(fifo.level)
            observed["after_r_data"] = ctx.get(fifo.r_data)

        simulator.add_testbench(testbench)
        simulator.run()
        lines.append(f"{label} depth={depth}")
        lines.append(f"  before edge: {observed['before']}")
        lines.append(
            f"  after edge: level={observed['after_level']}, "
            f"r_data=0x{int(observed['after_r_data']):02x}"
        )
        lines.append("")

    for depth in (1, 5):
        probe(SyncFIFO, depth, "stock amaranth.lib.fifo.SyncFIFO")
        probe(FullExchangeSyncFIFO, depth, "FullExchangeSyncFIFO")

    path = artifact_dir / "stock_sync_fifo_probe.txt"
    text = "\n".join(lines)
    path.write_text(text, encoding="utf-8")
    return {"path": path, "text": text}


def write_report(summary: dict, report_path: Path) -> None:
    lines = [
        "# Full-Exchange Synchronous FIFO Verification",
        "",
        f"Generated: {datetime.now().astimezone().isoformat(timespec='seconds')}",
        "",
        "## Design",
        "",
        "`amaranth/lib/fifo_exchange.py` defines `FullExchangeSyncFIFO`, which uses the "
        "same `FIFOInterface` signals as Amaranth's synchronous FIFO. At full occupancy, "
        "`w_rdy` includes a cycle where `r_rdy & r_en` acknowledges the oldest word. "
        "The write and read occur at the same clock edge against the same circular slot; "
        "the combinational read data is the old head before that edge. The implementation "
        "contains one `Memory` bank and no output buffer or second storage array.",
        "",
        "## Root-Cause Comparison",
        "",
        "The stock `SyncFIFO` derives `w_rdy` only from the current level. The saved probe "
        "in `fifo_exchange_artifacts/stock_sync_fifo_probe.txt` shows that at depths 1 and "
        "5, on a full cycle with both requests, stock `w_rdy=0` and write acceptance is 0; "
        "the read advances and the writer must present the word again. `FullExchangeSyncFIFO` "
        "has `w_rdy=w_accept=r_accept=1` in that same cycle and keeps occupancy at depth.",
        "",
        "## Reproduction",
        "",
        "```powershell",
        ".\\.venv\\Scripts\\python.exe verify_fifo_exchange.py",
        "```",
        "",
        "The repository regression entry point is:",
        "",
        "```powershell",
        ".\\.venv\\Scripts\\python.exe -B -m pytest -o addopts= -p no:cacheprovider -q tests/test_lib_fifo_exchange.py",
        "```",
        "",
        "The script runs the directed scenario in Amaranth pysim, generates Verilog, "
        "compiles and runs the same cycle plan with Icarus Verilog, and runs two Yosys "
        "reports: full synthesis/check and memory inference/mapping.",
        "",
        "## Depth Results",
        "",
        "| Depth | Cycles | Amaranth reads | Icarus | Yosys check | `$latch` cells | Storage |",
        "|---:|---:|---:|---|---|---:|---|",
    ]
    for depth_text, result in summary["depths"].items():
        am = result["amaranth"]
        iv = result["icarus"]
        ys = result["yosys"]
        lines.append(
            f"| {depth_text} | {am['cycle_count']} | {len(am['actual_reads'])} | "
            f"{'PASS' if not iv['errors'] else 'FAIL'} | "
            f"{'0 problems' if ys['synth_returncode'] == 0 and not ys['errors'] else 'FAIL'} | "
            f"{ys['latch_cells']} | {ys['storage_declarations']} array / "
            f"{len(ys['storage_mappings'])} Yosys mapping |"
        )

    lines.extend([
        "",
        f"Overall: **{'PASS' if summary['ok'] else 'FAIL'}**",
        "",
        "## Required Behavior Coverage",
        "",
        "- Depth 1 and non-power-of-two depths 3 and 5 use the identical generated cycle plan.",
        "- A deterministic randomized scoreboard test in "
        "`tests/test_lib_fifo_exchange.py` also checks depths 1, 3, 5, and 7.",
        "- Each depth fills to capacity, performs `2D+4` consecutive full-queue exchanges, "
        "then pauses reads for one rejected full write and three idle cycles.",
        "- Every full-exchange cycle has `w_accept=r_accept=1`; the pre-edge `r_data` is the "
        "FIFO head from the Python scoreboard.",
        "- The rejected `0xEF` write at full has `w_rdy=w_accept=0`, level remains `D`, "
        "and `0xEF` never appears in the observed read sequence.",
        "- All confirmed words are drained in FIFO order. The checked read sequence is "
        "exactly the scoreboard sequence, including exchange words and the post-empty word.",
        "- A later fill of unread old words is followed by reset; post-reset read requests "
        "see `r_rdy=r_accept=0`, and the following new batch is read without old words.",
        "- The first write into an empty queue makes its data available after one clock edge; "
        "the post-empty write/read pair repeats that latency after pointer wrapping.",
        "- Amaranth waveforms are `amaranth_d<D>.vcd`; Icarus waveforms are "
        "`wave_verilog_d<D>.vcd`; `amaranth_d<D>.gtkw` opens the Amaranth trace in GTKWave. "
        "Cycle tables are `amaranth_trace_d<D>.csv` and "
        "`trace_verilog_d<D>.csv`.",
        "- Yosys reports are `yosys_synth_d<D>.log` and `yosys_memory_d<D>.log`; "
        "Icarus logs are `icarus_d<D>.log`.",
        "",
        "## Key Cycles (Depth 5 Amaranth Trace)",
        "",
        "| Cycle | Phase | Level | Full | w_rdy | w_accept | r_rdy | r_accept | w_data | r_data |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    depth5 = summary["depths"]["5"]
    for row in depth5["key_timeline"]:
        lines.append(
            f"| {row['cycle']} | {row['phase']} | {row['level']} | {row['full']} | "
            f"{row['w_rdy']} | {row['w_accept']} | {row['r_rdy']} | {row['r_accept']} | "
            f"{row['w_data']} | {row['r_data']} |"
        )

    lines.extend([
        "",
        "## Artifacts",
        "",
    ])
    for path in sorted(ARTIFACT_DIR.iterdir()):
        if path.is_file():
            lines.append(f"- `fifo_exchange_artifacts/{path.name}`")
    lines.append("")
    report_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    summary: dict = {"generated_at": datetime.now().astimezone().isoformat(), "depths": {}}
    all_errors: list[str] = []

    for depth in DEPTHS:
        print(f"[verify] depth={depth}: building scenario", flush=True)
        scenario = build_scenario(depth)
        dut_path, module_name = generate_verilog(depth, ARTIFACT_DIR)
        print(f"[verify] depth={depth}: generated {dut_path.name} ({module_name})", flush=True)

        amaranth_result = run_amaranth(depth, scenario, ARTIFACT_DIR)
        print(
            f"[verify] depth={depth}: Amaranth {amaranth_result['cycle_count']} cycles, "
            f"{len(amaranth_result['actual_reads'])} reads, "
            f"{len(amaranth_result['errors'])} errors",
            flush=True,
        )

        tb_path = write_verilog_testbench(depth, scenario, ARTIFACT_DIR)
        icarus_result = run_icarus(depth, tb_path, dut_path, ARTIFACT_DIR)
        print(
            f"[verify] depth={depth}: Icarus compile={icarus_result['compile_returncode']} "
            f"run={icarus_result['run_returncode']} errors={len(icarus_result['errors'])}",
            flush=True,
        )

        yosys_result = run_yosys(depth, dut_path, ARTIFACT_DIR)
        print(
            f"[verify] depth={depth}: Yosys synth={yosys_result['synth_returncode']} "
            f"memory={yosys_result['memory_returncode']} latch_cells="
            f"{yosys_result['latch_cells']} storage={yosys_result['storage_declarations']}",
            flush=True,
        )

        depth_errors = (
            amaranth_result["errors"]
            + icarus_result["errors"]
            + yosys_result["errors"]
        )
        all_errors.extend(f"D={depth}: {error}" for error in depth_errors)
        summary["depths"][str(depth)] = {
            "cycles": len(scenario.cycles),
            "expected_reads": scenario.expected_reads,
            "amaranth_reads": amaranth_result["actual_reads"],
            "amaranth_csv": amaranth_result["csv"].name,
            "amaranth_vcd": amaranth_result["vcd"].name,
            "amaranth_gtkw": amaranth_result["gtkw"].name,
            "icarus_log": icarus_result["log"].name,
            "icarus_trace": icarus_result["trace"].name,
            "icarus_vcd": icarus_result["vcd"].name,
            "yosys_synth_log": yosys_result["synth_log"].name,
            "yosys_memory_log": yosys_result["memory_log"].name,
            "yosys_latch_cells": yosys_result["latch_cells"],
            "storage_declarations": yosys_result["storage_declarations"],
            "storage_mappings": yosys_result["storage_mappings"],
            "errors": depth_errors,
            "amaranth": amaranth_result,
            "icarus": icarus_result,
            "yosys": yosys_result,
            "key_timeline": key_timeline_rows(scenario, amaranth_result),
        }

    stock_comparison = run_stock_comparison(ARTIFACT_DIR)
    summary["stock_comparison"] = {
        "path": stock_comparison["path"].name,
        "text": stock_comparison["text"],
    }

    summary["ok"] = not all_errors
    summary["errors"] = all_errors
    summary_json = ARTIFACT_DIR / "verification_summary.json"
    serializable = {}
    for key, value in summary.items():
        if key == "depths":
            serializable["depths"] = {
                depth: {
                    field: item
                    for field, item in result.items()
                    if field not in {"amaranth", "icarus", "yosys"}
                }
                for depth, result in value.items()
            }
        else:
            serializable[key] = value
    summary_json.write_text(json.dumps(serializable, indent=2, ensure_ascii=False), encoding="utf-8")

    report_path = ROOT / "VERIFICATION_REPORT.md"
    write_report(summary, report_path)

    if all_errors:
        print("\nVERIFICATION FAILED:", flush=True)
        for error in all_errors:
            print(f"  - {error}", flush=True)
        print(f"\nReport: {report_path}", flush=True)
        return 1

    print("\nALL VERIFICATION CHECKS PASSED", flush=True)
    print(f"Report: {report_path}", flush=True)
    print(f"Summary: {summary_json}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
