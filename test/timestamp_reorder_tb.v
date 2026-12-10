`timescale 1ns/1ps

// Focused check: when the coarse position changes on adjacent clocks, every
// fine capture is bound to the coarse value sampled on that exact edge.
module tb_reorder;

localparam CW = 8;
localparam FW = 8;

reg clk = 0;
reg in_valid = 0;
reg [CW-1:0] coarse_in = 0;
reg [FW-1:0] fine_in = 0;
reg out_ready = 0;

wire in_ready, in_accept, out_valid, full, empty;
wire [2:0] level;
wire [CW-1:0] coarse_out, fine_out;
integer errors = 0;

TimestampRecorder dut (
    .TS_CLK(clk),
    .TS_IN_VALID(in_valid),
    .TS_COARSE_IN(coarse_in),
    .TS_FINE_IN(fine_in),
    .TS_OUT_READY(out_ready),
    .TS_IN_READY(in_ready),
    .TS_IN_ACCEPT(in_accept),
    .TS_OUT_VALID(out_valid),
    .TS_FULL(full),
    .TS_EMPTY(empty),
    .TS_LEVEL(level),
    .TS_COARSE_OUT(coarse_out),
    .TS_FINE_OUT(fine_out)
);

always #5 clk = ~clk;

task check(input integer cond, input [127:0] msg);
begin
    if (!cond) begin
        $display("FAIL: %0s", msg);
        errors = errors + 1;
    end
end
endtask

// Drive back-to-back captures on consecutive clocks while the coarse input
// changes every cycle, including a reversal (coarse position "reorders").
task push(input [CW-1:0] c, input [FW-1:0] f);
begin
    @(negedge clk);
    in_valid = 1;
    coarse_in = c;
    fine_in = f;
    #1;
    check(in_accept === 1'b1, "reorder capture accepted");
    @(posedge clk);
end
endtask

task pop_expect(input [CW-1:0] c, input [FW-1:0] f);
begin
    @(negedge clk);
    in_valid = 0;
    check(out_valid === 1'b1, "record available");
    check(coarse_out === c, "bound coarse value");
    check(fine_out === f, "bound fine value");
    out_ready = 1;
    @(posedge clk);
    @(negedge clk);
    out_ready = 0;
end
endtask

initial begin
    $dumpfile("build_iv/timestamp_reorder.vcd");
    $dumpvars(0, tb_reorder);
    repeat (2) @(posedge clk);

    // Coarse sequence changes direction mid-stream: 5 -> 6 -> 5 -> 7.
    // Each fine value must keep the coarse value seen on its own clock.
    push(8'h05, 8'ha0);
    push(8'h06, 8'ha1);
    push(8'h05, 8'ha2);
    push(8'h07, 8'ha3);
    @(negedge clk);
    in_valid = 0;

    check(level === 3'd4, "all four captures retained");

    // FIFO order preserves true acquisition sequence, never re-sorted by
    // coarse value (so the second 0x05 stays after 0x06).
    pop_expect(8'h05, 8'ha0);
    pop_expect(8'h06, 8'ha1);
    pop_expect(8'h05, 8'ha2);
    pop_expect(8'h07, 8'ha3);
    check(empty === 1'b1, "drained");

    if (errors == 0)
        $display("REORDER TESTS PASSED");
    else
        $display("REORDER FAILED WITH %0d ERRORS", errors);
    $finish(errors == 0 ? 0 : 1);
end

endmodule
