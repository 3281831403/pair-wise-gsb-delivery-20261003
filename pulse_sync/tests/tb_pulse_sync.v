// Independent Verilog testbench for the exported PulseFIFO.
// Drives two coprime-rate clocks (7 ns / 11 ns), an over-capacity burst,
// a slow-domain stall, a one-event-per-cycle drain, and an edge-aligned
// reset. Acceptance is based on admitted vs delivered event counts.
`timescale 1ns/1ps

module tb_pulse_sync;
    localparam integer DEPTH = 4;
    localparam integer TARGET = 24;

    reg f_clk = 0;
    reg s_clk = 0;
    reg rst = 1;
    reg f_event = 0;
    reg s_ack = 0;
    wire f_ready;
    wire [2:0] f_level;
    wire s_pulse;
    wire [2:0] s_level;

    pulse_sync_top dut (
        .f_clk(f_clk), .s_clk(s_clk), .rst(rst),
        .f_event(f_event), .f_ready(f_ready), .f_level(f_level),
        .s_ack(s_ack), .s_pulse(s_pulse), .s_level(s_level)
    );

    // Coprime clock periods: 7 ns fast, 11 ns slow.
    always #3.5 f_clk = ~f_clk;
    always #5.5 s_clk = ~s_clk;

    integer admitted = 0;
    integer delivered = 0;
    integer refused = 0;
    integer slow_ticks = 0;

    // Fast producer: keep requesting until TARGET events are admitted,
    // retrying any request made while f_ready is low.
    initial begin
        repeat (6) @(posedge f_clk);
        rst = 0;
        repeat (4) @(posedge f_clk);

        while (admitted < TARGET) begin
            @(posedge f_clk);
            f_event = 1;
            @(posedge f_clk);
            if (f_ready) begin
                admitted = admitted + 1;
                f_event = 0;
            end else begin
                refused = refused + 1;
            end
        end
        f_event = 0;
    end

    // Slow consumer: stall first, then acknowledge one event per slow cycle.
    initial begin
        repeat (8) @(posedge s_clk);
        repeat (12) @(posedge s_clk); // stall while the burst accumulates
        s_ack = 1;
        while (delivered < TARGET) begin
            @(posedge s_clk);
            slow_ticks = slow_ticks + 1;
            if (s_pulse) delivered = delivered + 1;
            if (slow_ticks > TARGET * 4 + 40) begin
                $display("FAIL: drain stalled at %0d/%0d", delivered, TARGET);
                $finish(1);
            end
        end
        s_ack = 0;

        // Edge-aligned reset must leave both sides empty.
        repeat (2) @(posedge s_clk);
        rst = 1;
        repeat (10) @(posedge s_clk);
        rst = 0;
        repeat (16) @(posedge s_clk);
        if (s_level !== 0 || s_pulse !== 0) begin
            $display("FAIL: slow side non-empty after reset (level=%0d)",
                     s_level);
            $finish(1);
        end

        $display("admitted=%0d delivered=%0d refused=%0d",
                 admitted, delivered, refused);
        if (admitted == TARGET && delivered == TARGET && refused > 0)
            $display("PASS verilog testbench");
        else begin
            $display("FAIL: count/backpressure mismatch");
            $finish(1);
        end
        $finish(0);
    end

    initial begin
        $dumpfile("pulse_sync/build/verilog_sim.vcd");
        $dumpvars(0, tb_pulse_sync);
    end
endmodule
