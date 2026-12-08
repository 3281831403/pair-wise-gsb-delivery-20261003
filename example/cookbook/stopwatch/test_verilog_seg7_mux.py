import re
import shutil
import subprocess
import sys
from pathlib import Path

from myhdl import ResetSignal, Signal, intbv


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from seg7_mux import Seg7Mux


VERILOG_TB = r"""
`timescale 1ns/10ps

module tb;
    reg [15:0] value;
    reg write;
    reg clear;
    reg reset;
    reg clock;
    wire [6:0] seg;
    wire [3:0] digit_sel;
    wire blank;
    wire frame;
    wire ready;
    wire accept;
    wire [15:0] active_data;
    integer errors;
    reg [3:0] digit_index;
    reg [3:0] nibble;

    seg7_mux dut (
        .seg(seg), .digit_sel(digit_sel), .blank(blank), .frame(frame),
        .active_data(active_data), .value(value), .write(write),
        .ready(ready), .accept(accept), .clear(clear), .reset(reset),
        .clock(clock)
    );

    function [6:0] seg_code;
        input [3:0] digit;
        begin
            case (digit)
                4'd0: seg_code = 7'h40;
                4'd1: seg_code = 7'h79;
                4'd2: seg_code = 7'h24;
                4'd3: seg_code = 7'h30;
                4'd4: seg_code = 7'h19;
                4'd5: seg_code = 7'h12;
                4'd6: seg_code = 7'h02;
                4'd7: seg_code = 7'h78;
                4'd8: seg_code = 7'h00;
                4'd9: seg_code = 7'h10;
                default: seg_code = 7'h7f;
            endcase
        end
    endfunction

    always #5 clock = ~clock;

    always @(negedge clock) begin
        if (!reset) begin
            if ((digit_sel & (digit_sel - 1)) != 0) begin
                $display("multiple digit selects at %0t", $time);
                errors = errors + 1;
            end
            if (blank && digit_sel != 0) begin
                $display("selected digit during blank at %0t", $time);
                errors = errors + 1;
            end
            if (!blank && digit_sel == 0) begin
                $display("missing digit select at %0t", $time);
                errors = errors + 1;
            end
            if (blank && seg !== 7'h7f) begin
                $display("segments not blank at %0t", $time);
                errors = errors + 1;
            end
            if (digit_sel != 0) begin
                case (digit_sel)
                    4'h1: digit_index = 0;
                    4'h2: digit_index = 1;
                    4'h4: digit_index = 2;
                    4'h8: digit_index = 3;
                    default: digit_index = 0;
                endcase
                nibble = active_data >> (digit_index * 4);
                if (seg !== seg_code(nibble)) begin
                    $display("wrong segment code at %0t", $time);
                    errors = errors + 1;
                end
            end
        end
    end

    initial begin
        clock = 0;
        reset = 1;
        clear = 0;
        write = 0;
        value = 0;
        errors = 0;

        #22 reset = 0;
        @(negedge clock);
        @(posedge frame);
        repeat (20) @(posedge clock);

        // Two writes while the scan is in the middle of a frame.
        @(negedge clock);
        value = 16'h0099;
        write = 1;
        @(posedge clock);
        @(negedge clock);
        value = 16'h0100;
        @(posedge clock);
        @(negedge clock);
        write = 0;

        @(posedge frame);
        #1;
        if (active_data !== 16'h0099) errors = errors + 1;
        @(posedge frame);
        #1;
        if (active_data !== 16'h0100) errors = errors + 1;
        @(posedge frame);
        #1;
        if (active_data !== 16'h0100) errors = errors + 1;

        // Clear must blank all selects and drop pending requests.
        @(negedge clock);
        clear = 1;
        write = 1;
        value = 16'h0123;
        @(posedge clock);
        @(negedge clock);
        if (!blank || digit_sel !== 0 || seg !== 7'h7f ||
            active_data !== 0) errors = errors + 1;
        clear = 0;
        write = 0;

        @(posedge frame);
        #1;
        if (active_data !== 0) errors = errors + 1;

        if (errors != 0)
            $fatal(1, "Verilog simulation found %0d errors", errors);
        $display("IVERILOG_CHECK_PASS");
        $finish;
    end
endmodule
"""


def _convert(destination):
    seg = Signal(intbv(0)[7:])
    digit_sel = Signal(intbv(0)[4:])
    blank = Signal(bool(0))
    frame = Signal(bool(0))
    active_data = Signal(intbv(0)[16:])
    value = Signal(intbv(0)[16:])
    write = Signal(bool(0))
    ready = Signal(bool(0))
    accept = Signal(bool(0))
    clear = Signal(bool(0))
    reset = ResetSignal(0, active=1, isasync=True)
    clock = Signal(bool(0))
    Seg7Mux(
        seg, digit_sel, blank, frame, active_data, value, write, ready,
        accept, clear, reset, clock,
    ).convert(hdl="Verilog", path=str(destination), name="seg7_mux",
              testbench=False)


def test_converted_verilog_simulates_and_synthesizes():
    if shutil.which("iverilog") is None:
        raise AssertionError("iverilog is required for the Verilog check")
    if shutil.which("yosys") is None:
        raise AssertionError("yosys is required for the synthesis check")

    build = HERE / ".build-seg7"
    shutil.rmtree(build, ignore_errors=True)
    build.mkdir()
    try:
        _convert(build)
        (build / "tb_seg7_mux.v").write_text(VERILOG_TB, encoding="ascii")

        compile_result = subprocess.run(
            ["iverilog", "-g2012", "-o", "sim.vvp", "seg7_mux.v",
             "tb_seg7_mux.v"],
            cwd=build, capture_output=True, text=True, timeout=30, check=False,
        )
        assert compile_result.returncode == 0, (
            compile_result.stdout + compile_result.stderr
        )
        run_result = subprocess.run(
            ["vvp", "sim.vvp"], cwd=build, capture_output=True, text=True,
            timeout=30, check=False,
        )
        assert run_result.returncode == 0, (
            run_result.stdout + run_result.stderr
        )
        assert "IVERILOG_CHECK_PASS" in run_result.stdout

        synth = subprocess.run(
            ["yosys", "-Q", "-p",
             "read_verilog seg7_mux.v; synth -top seg7_mux; "
             "select -assert-none t:$dlatch; stat"],
            cwd=build, capture_output=True, text=True, timeout=60,
            check=False,
        )
        assert synth.returncode == 0, synth.stdout + synth.stderr
        assert "Found and reported 0 problems" in synth.stdout

        dff_sections = []
        section_count = 0
        for line in synth.stdout.splitlines():
            if line.startswith("=== seg7_mux ==="):
                if section_count:
                    dff_sections.append(section_count)
                section_count = 0
            match = re.match(r"\s*(\d+)\s+\S*DFF\S*\s*$", line, re.IGNORECASE)
            if match:
                section_count += int(match.group(1))
        if section_count:
            dff_sections.append(section_count)
        dff_count = max(dff_sections)
        assert dff_count > 0
        assert dff_count <= 80, "expected small register state, got %d" % dff_count
        assert not re.search(r"\s*[0-9]+\s+\$mem", synth.stdout)
    finally:
        shutil.rmtree(build, ignore_errors=True)
