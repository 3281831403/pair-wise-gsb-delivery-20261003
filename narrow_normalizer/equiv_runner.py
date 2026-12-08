"""MyHDL vs Verilog equivalence harness.

A deterministic MyHDL simulation records the full cycle-by-cycle input
trace (data/valid/ready) together with every completed output transaction.
The generated Verilog replays the identical trace under Icarus Verilog,
so both sides experience exactly the same handshake timing, including
read-side stalls, and their output bundles can be compared directly.
"""

import subprocess
from pathlib import Path

from myhdl import (
    ResetSignal,
    Signal,
    StopSimulation,
    always,
    block,
    delay,
    instance,
    modbv,
)

from .narrow_normalizer import narrow_normalizer


@block
def _trace_runner(width, out_width, values, stall_schedule, trace, collected):
    shift_bits = max(1, width.bit_length())
    clock = Signal(bool(0))
    reset = ResetSignal(0, active=1, isasync=False)
    in_data = Signal(modbv(0)[width:])
    in_valid = Signal(bool(0))
    in_ready = Signal(bool(0))
    out_data = Signal(modbv(0)[out_width:])
    out_shift = Signal(modbv(0)[shift_bits:])
    out_sticky = Signal(bool(0))
    out_zero = Signal(bool(0))
    out_valid = Signal(bool(0))
    out_ready = Signal(bool(1))

    dut = narrow_normalizer(
        clock, reset, in_data, in_valid, in_ready,
        out_data, out_shift, out_sticky, out_zero, out_valid,
        out_ready, out_width,
    )

    ready_by_index = dict(stall_schedule)
    stall_remaining = [0]

    @always(delay(5))
    def clock_gen():
        clock.next = not clock

    @instance
    def driver():
        yield clock.negedge
        reset.next = 1
        yield clock.negedge
        reset.next = 0
        yield clock.negedge

        index = 0
        emitted = 0
        drain = 0
        while index < len(values) or drain < 12:
            if index < len(values):
                in_data.next = values[index]
                in_valid.next = 1
            else:
                in_valid.next = 0

            if stall_remaining[0] > 0:
                out_ready.next = 0
                stall_remaining[0] -= 1
            else:
                out_ready.next = 1

            yield clock.posedge
            yield delay(1)
            trace.append((int(in_data), int(in_valid), int(out_ready)))

            if out_valid and out_ready:
                collected.append((
                    int(out_data), int(out_shift),
                    int(out_sticky), int(out_zero),
                ))
                if emitted in ready_by_index:
                    stall_remaining[0] = ready_by_index[emitted]
                emitted += 1

            if in_valid and in_ready:
                index += 1
            if index >= len(values):
                drain += 1
        raise StopSimulation

    return dut, clock_gen, driver


def run_myhdl(width, out_width, values, stall_schedule):
    trace = []
    collected = []
    _trace_runner(width, out_width, values, stall_schedule, trace,
                  collected).run_sim()
    return trace, collected


VERILOG_TB_TEMPLATE = """
`timescale 1ns/10ps
module tb;
    reg clock;
    reg reset;
    reg [{width}-1:0] in_data;
    reg in_valid;
    wire in_ready;
    wire [{out_width}-1:0] out_data;
    wire [{shift_bits}-1:0] out_shift;
    wire out_sticky;
    wire out_zero;
    wire out_valid;
    reg out_ready;

    {module_name} dut (
        .clock(clock), .reset(reset),
        .in_data(in_data), .in_valid(in_valid), .in_ready(in_ready),
        .out_data(out_data), .out_shift(out_shift),
        .out_sticky(out_sticky), .out_zero(out_zero),
        .out_valid(out_valid), .out_ready(out_ready)
    );

    integer fd;
    reg [{width}-1:0] vec_data;
    reg vec_valid;
    reg vec_ready;

    initial clock = 0;
    always #5 clock = !clock;

    initial begin
        fd = $fopen("{vector_file}", "r");
        if (fd == 0) begin
            $display("ERROR: cannot open vectors");
            $finish;
        end
        reset = 1;
        in_data = 0;
        in_valid = 0;
        out_ready = 1;
        @(negedge clock);
        @(negedge clock);
        reset = 0;
        @(negedge clock);
        while (!$feof(fd)) begin
            if ($fscanf(fd, "%h %b %b", vec_data, vec_valid, vec_ready) == 3)
            begin
                in_data = vec_data;
                in_valid = vec_valid;
                out_ready = vec_ready;
                @(posedge clock);
                #1;
                if (out_valid && out_ready) begin
                    $display("OUT %h %h %b %b",
                        out_data, out_shift, out_sticky, out_zero);
                end
            end
        end
        $fclose(fd);
        #20;
        $finish;
    end
endmodule
"""


def run_verilog(width, out_width, trace, verilog_path, module_name, work_dir):
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    vector_file = work_dir / "vectors.txt"
    hex_width = (width + 3) // 4
    with vector_file.open("w") as handle:
        for data, valid, ready in trace:
            handle.write(
                f"{data:0{hex_width}x} {valid:01b} {ready:01b}\n"
            )

    tb_path = work_dir / "tb_equiv.v"
    tb_path.write_text(VERILOG_TB_TEMPLATE.format(
        width=width,
        out_width=out_width,
        shift_bits=max(1, width.bit_length()),
        module_name=module_name,
        vector_file=vector_file.as_posix(),
    ))

    compiled = work_dir / "sim.out"
    subprocess.run(
        ["iverilog", "-g2012", "-o", str(compiled),
         str(verilog_path), str(tb_path)],
        check=True, capture_output=True, text=True,
    )
    run = subprocess.run(
        ["vvp", str(compiled)], check=True, capture_output=True, text=True
    )

    collected = []
    for line in run.stdout.splitlines():
        if line.startswith("OUT "):
            _, data, shift, sticky, zero = line.split()
            collected.append((
                int(data, 16), int(shift, 16),
                int(sticky, 2), int(zero, 2),
            ))
    return collected


def assert_equivalent(width, out_width, values, stall_schedule,
                      verilog_path, module_name, work_dir):
    trace, myhdl_results = run_myhdl(
        width, out_width, values, stall_schedule
    )
    verilog_results = run_verilog(
        width, out_width, trace, verilog_path, module_name, work_dir
    )
    assert len(verilog_results) == len(values)
    assert myhdl_results == verilog_results
    return myhdl_results
