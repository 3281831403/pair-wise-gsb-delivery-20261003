`timescale 1ns/1ps

// Self-checking testbench for the GateForge TimestampRecorder.
module tb;

localparam CW = 8;
localparam FW = 8;
localparam DEPTH = 4;

reg clk = 0;
reg in_valid = 0;
reg [CW-1:0] coarse_in = 0;
reg [FW-1:0] fine_in = 0;
reg out_ready = 0;

wire in_ready;
wire in_accept;
wire out_valid;
wire full;
wire empty;
wire [2:0] level;
wire [CW-1:0] coarse_out;
wire [FW-1:0] fine_out;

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

// Drive one capture and wait for it to be accepted.
task capture(input [CW-1:0] c, input [FW-1:0] f);
begin
    @(negedge clk);
    in_valid = 1;
    coarse_in = c;
    fine_in = f;
    // Inputs settle in the low half; the acceptance combinational result is
    // stable well before the next edge.
    #1;
    check(in_accept === 1'b1, "capture must be accepted when room exists");
    @(posedge clk);
    @(negedge clk);
    in_valid = 0;
end
endtask

// Pop the head record and verify its contents.
task expect(input [CW-1:0] c, input [FW-1:0] f);
begin
    @(negedge clk);
    check(out_valid === 1'b1, "expected an available record");
    check(coarse_out === c, "coarse mismatch");
    check(fine_out === f, "fine mismatch");
    out_ready = 1;
    @(posedge clk);
    @(negedge clk);
    out_ready = 0;
end
endtask

initial begin
    $dumpfile("build_iv/timestamp_recorder.vcd");
    $dumpvars(0, tb);

    // ---- Reset-like idle settling -------------------------------------
    repeat (3) @(posedge clk);
    #1;
    check(empty === 1'b1, "empty after reset");
    check(full === 1'b0, "not full after reset");
    check(level === 3'd0, "level zero after reset");
    check(out_valid === 1'b0, "no output while empty");
    check(in_ready === 1'b1, "ready while empty");

    // ---- Scenario 1: paired capture and in-order delivery -------------
    capture(8'h10, 8'hA0);
    #1;
    check(level === 3'd1, "level 1 after one capture");
    check(empty === 1'b0, "not empty after capture");
    expect(8'h10, 8'hA0);
    #1;
    check(empty === 1'b1, "empty again after drain");

    // ---- Scenario 2: slow reader, records must not be overwritten -----
    capture(8'h20, 8'h01);
    capture(8'h21, 8'h02);
    capture(8'h22, 8'h03);
    #1;
    check(level === 3'd3, "three records buffered");
    // New observations while backlogged must still be accepted until full.
    capture(8'h23, 8'h04);
    #1;
    check(full === 1'b1, "full after four captures");
    check(level === 3'd4, "level reports full depth");
    check(in_ready === 1'b0, "not ready when full");

    // ---- Scenario 3: observable refusal when full ---------------------
    @(negedge clk);
    in_valid = 1;
    coarse_in = 8'h7e;
    fine_in = 8'h7f;
    @(posedge clk);
    #1;
    check(in_accept === 1'b0, "full FIFO must refuse new observation");
    check(level === 3'd4, "level unchanged after refused capture");
    @(negedge clk);
    in_valid = 0;

    // Buffered contents survive the refusal and drain in capture order.
    expect(8'h20, 8'h01);
    expect(8'h21, 8'h02);
    expect(8'h22, 8'h03);
    expect(8'h23, 8'h04);
    #1;
    check(empty === 1'b1, "fully drained");

    // ---- Scenario 4: same coarse time, distinct fine positions --------
    capture(8'h55, 8'h0f);
    capture(8'h55, 8'hf0);
    #1;
    check(level === 3'd2, "two records kept despite equal coarse time");
    expect(8'h55, 8'h0f);
    expect(8'h55, 8'hf0);

    // ---- Scenario 5: ordering across a coarse timer wrap --------------
    capture(8'hfe, 8'h11);
    capture(8'hff, 8'h22);
    capture(8'h00, 8'h33);
    capture(8'h01, 8'h44);
    // The post-wrap record (coarse 0x00) must not be judged stale; FIFO
    // ordering preserves the true acquisition sequence.
    expect(8'hfe, 8'h11);
    expect(8'hff, 8'h22);
    expect(8'h00, 8'h33);
    expect(8'h01, 8'h44);

    // ---- Scenario 6: sustained one capture per clock while draining ----
    // Fill the buffer completely first.
    capture(8'h30, 8'h60);
    capture(8'h31, 8'h61);
    capture(8'h32, 8'h62);
    capture(8'h33, 8'h63);
    #1;
    check(full === 1'b1, "full before streaming");
    check(coarse_out === 8'h30, "head is first streamed record");

    // While full, write and read on the same clock for several cycles.
    // Every offered observation is accepted (a slot frees each cycle) and
    // the occupancy stays pinned at the full depth: no stalls, no drops.
    @(negedge clk);
    out_ready = 1;
    in_valid = 1;
    coarse_in = 8'h34; fine_in = 8'h64;
    @(posedge clk);
    @(negedge clk); #1;
    check(in_accept === 1'b1, "simultaneous cycle 1 accepts");
    check(level === 3'd4, "level held during simultaneous cycle 1");
    check(coarse_out === 8'h31, "head advanced on cycle 1");
    coarse_in = 8'h35; fine_in = 8'h65;
    @(posedge clk);
    @(negedge clk); #1;
    check(in_accept === 1'b1, "simultaneous cycle 2 accepts");
    check(level === 3'd4, "level held during simultaneous cycle 2");
    check(coarse_out === 8'h32, "head advanced on cycle 2");
    in_valid = 0;
    out_ready = 0;

    // Drain everything and verify the full FIFO delivery order.
    expect(8'h32, 8'h62);
    expect(8'h33, 8'h63);
    expect(8'h34, 8'h64);
    expect(8'h35, 8'h65);
    check(empty === 1'b1, "empty after streaming drain");

    // ---- Scenario 7: empty-FIFO corner, a read cannot pass through ------
    @(negedge clk);
    in_valid = 1;
    out_ready = 1;
    coarse_in = 8'h70;
    fine_in = 8'h80;
    @(posedge clk);
    @(negedge clk); #1;
    check(in_accept === 1'b1, "write accepted on empty FIFO");
    check(level === 3'd1, "single record stored, not passed through");
    check(out_valid === 1'b1, "record becomes available only afterward");
    check(coarse_out === 8'h70, "stored record readable next cycle");
    in_valid = 0;
    out_ready = 0;
    expect(8'h70, 8'h80);
    check(empty === 1'b1, "empty after corner drain");

    if (errors == 0)
        $display("TIMESTAMP RECORDER ALL TESTS PASSED");
    else
        $display("TIMESTAMP RECORDER FAILED WITH %0d ERRORS", errors);
    $finish(errors == 0 ? 0 : 1);
end

endmodule
