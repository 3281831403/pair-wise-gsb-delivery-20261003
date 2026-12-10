`timescale 1ns/1ps

`ifndef WIDTH_OVERRIDE
`define WIDTH_OVERRIDE 4
`endif

module tb_diagnostic_selector;
    parameter integer WIDTH = `WIDTH_OVERRIDE;
    parameter integer INDEX_WIDTH = (WIDTH <= 1) ? 1 : $clog2(WIDTH);
    parameter integer COUNT_WIDTH = 16;

    localparam [1:0] STATUS_EMPTY = 2'd0;
    localparam [1:0] STATUS_LEGAL = 2'd1;
    localparam [1:0] STATUS_MULTI = 2'd2;
    localparam [1:0] FAULT_KIND_NONE  = 2'd0;
    localparam [1:0] FAULT_KIND_EMPTY = 2'd1;
    localparam [1:0] FAULT_KIND_MULTI = 2'd2;

    reg                     clk;
    reg                     rst;
    reg [WIDTH-1:0]         onehot;
    reg                     result_ready;
    reg                     fault_clear;

    wire                    input_empty;
    wire                    input_legal;
    wire                    input_multi;
    wire [1:0]              input_status;
    wire [INDEX_WIDTH-1:0] direct_index;

    wire                    result_valid;
    wire [WIDTH-1:0]        result_onehot;
    wire [INDEX_WIDTH-1:0]  result_index;

    wire                    backend_fire;
    wire [WIDTH-1:0]        backend_channel;
    wire [INDEX_WIDTH-1:0]  backend_index;
    wire [COUNT_WIDTH-1:0]  accepted_count;

    wire                    fault_event;
    wire                    fault_sticky;
    wire [1:0]              fault_kind;
    wire [COUNT_WIDTH-1:0]  fault_count;

    integer                 errors;
    integer                 checks;
    integer                 monitor_errors;
    integer                 pattern;
    integer                 illegal_count;
    integer                 random_cycle;
    integer                 tricky_multi;
    reg [WIDTH-1:0]         channel_vector;
    reg [31:0]              random_value;

    diagnostic_selector #(
        .WIDTH(WIDTH),
        .INDEX_WIDTH(INDEX_WIDTH),
        .FAULT_COUNT_WIDTH(COUNT_WIDTH),
        .ACCEPT_COUNT_WIDTH(COUNT_WIDTH)
    ) dut (
        .clk(clk),
        .rst(rst),
        .onehot_i(onehot),
        .input_empty_o(input_empty),
        .input_legal_o(input_legal),
        .input_multi_o(input_multi),
        .input_status_o(input_status),
        .direct_index_o(direct_index),
        .result_valid_o(result_valid),
        .result_onehot_o(result_onehot),
        .result_index_o(result_index),
        .result_ready_i(result_ready),
        .backend_fire_o(backend_fire),
        .backend_channel_o(backend_channel),
        .backend_index_o(backend_index),
        .accepted_count_o(accepted_count),
        .fault_event_o(fault_event),
        .fault_sticky_o(fault_sticky),
        .fault_kind_o(fault_kind),
        .fault_count_o(fault_count),
        .fault_clear_i(fault_clear)
    );

    initial clk = 1'b0;
    always #5 clk = ~clk;

    function integer popcount;
        input [WIDTH-1:0] value;
        integer bit_index;
        begin
            popcount = 0;
            for (bit_index = 0; bit_index < WIDTH; bit_index = bit_index + 1) begin
                popcount = popcount + value[bit_index];
            end
        end
    endfunction

    function [INDEX_WIDTH-1:0] encode_onehot;
        input [WIDTH-1:0] value;
        integer bit_index;
        begin
            encode_onehot = {INDEX_WIDTH{1'b0}};
            for (bit_index = 0; bit_index < WIDTH; bit_index = bit_index + 1) begin
                if (value[bit_index]) begin
                    encode_onehot = bit_index[INDEX_WIDTH-1:0];
                end
            end
        end
    endfunction

    task automatic check_true;
        input        condition;
        input [255:0] label;
        begin
            checks = checks + 1;
            if (condition !== 1'b1) begin
                errors = errors + 1;
                $display("FAIL t=%0t width=%0d: %s", $time, WIDTH, label);
            end
        end
    endtask

    task automatic check_eq;
        input [31:0] actual;
        input [31:0] expected;
        input [255:0] label;
        begin
            checks = checks + 1;
            if (actual !== expected) begin
                errors = errors + 1;
                $display("FAIL t=%0t width=%0d: %s actual=%0d expected=%0d",
                         $time, WIDTH, label, actual, expected);
            end
        end
    endtask

    task automatic send_cycle;
        input [WIDTH-1:0] cycle_pattern;
        input             ready_value;
        begin
            @(negedge clk);
            onehot = cycle_pattern;
            result_ready = ready_value;
            @(posedge clk);
            #1;
        end
    endtask

    task automatic confirm_cycle;
        input [WIDTH-1:0] cycle_pattern;
        begin
            @(negedge clk);
            onehot = cycle_pattern;
            result_ready = 1'b1;
            @(posedge clk);
            #1;
            result_ready = 1'b0;
        end
    endtask

    task automatic reset_dut;
        begin
            rst = 1'b1;
            result_ready = 1'b0;
            fault_clear = 1'b0;
            onehot = {WIDTH{1'b0}};
            repeat (2) @(posedge clk);
            #1;
            rst = 1'b0;
        end
    endtask

    always @(posedge clk) begin
        #1;
        if ((input_empty + input_legal + input_multi) !== 1) begin
            monitor_errors = monitor_errors + 1;
            $display("FAIL t=%0t: classification flags are not one-hot", $time);
        end
        if (result_valid === 1'b1 && popcount(result_onehot) !== 1) begin
            monitor_errors = monitor_errors + 1;
            $display("FAIL t=%0t: held result is not one-hot", $time);
        end
        if (backend_fire === 1'b1) begin
            if (popcount(backend_channel) !== 1) begin
                monitor_errors = monitor_errors + 1;
                $display("FAIL t=%0t: backend fire has non-one-hot channel", $time);
            end
            if (backend_index !== encode_onehot(backend_channel)) begin
                monitor_errors = monitor_errors + 1;
                $display("FAIL t=%0t: backend index mismatch", $time);
            end
        end
    end

    initial begin
        errors = 0;
        checks = 0;
        monitor_errors = 0;
        illegal_count = 0;
        tricky_multi = (1 << 0) | (1 << (WIDTH - 1));

        rst = 1'b1;
        result_ready = 1'b0;
        fault_clear = 1'b0;
        onehot = {WIDTH{1'b0}};
        repeat (2) @(posedge clk);

        for (pattern = 0; pattern < (1 << WIDTH); pattern = pattern + 1) begin
            onehot = pattern[WIDTH-1:0];
            #1;
            if (popcount(onehot) == 0) begin
                check_true(input_empty === 1'b1, "empty flag");
                check_true(input_legal === 1'b0, "empty legal flag");
                check_true(input_multi === 1'b0, "empty multi flag");
                check_eq(input_status, STATUS_EMPTY, "empty status");
                check_eq(direct_index, 0, "empty direct index");
            end else if (popcount(onehot) == 1) begin
                check_true(input_empty === 1'b0, "legal empty flag");
                check_true(input_legal === 1'b1, "legal flag");
                check_true(input_multi === 1'b0, "legal multi flag");
                check_eq(input_status, STATUS_LEGAL, "legal status");
                check_eq(direct_index, encode_onehot(onehot), "legal direct index");
            end else begin
                check_true(input_empty === 1'b0, "multi empty flag");
                check_true(input_legal === 1'b0, "multi legal flag");
                check_true(input_multi === 1'b1, "multi flag");
                check_eq(input_status, STATUS_MULTI, "multi status");
            end
        end

        reset_dut;

        for (pattern = 0; pattern < WIDTH; pattern = pattern + 1) begin
            channel_vector = (1 << pattern);
            send_cycle(channel_vector, 1'b1);
            check_true(backend_fire === 1'b1, "legal channel fire");
            check_eq(backend_channel, (1 << pattern), "legal backend one-hot");
            check_eq(backend_index, pattern, "legal backend index");
            check_true(result_valid === 1'b1, "legal held valid");
            check_eq(result_onehot, channel_vector, "legal held one-hot");
            check_eq(result_index, pattern, "legal held index");
            check_eq(accepted_count, pattern + 1, "accepted count per channel");
        end

        send_cycle({WIDTH{1'b0}}, 1'b1);
        check_true(result_valid === 1'b0, "consumer takes last legal result");
        check_true(backend_fire === 1'b0, "idle backend after consume");
        check_eq(accepted_count, WIDTH, "all legal channels accepted");
        check_true(fault_event === 1'b1, "empty after legal is fault event");
        check_eq(fault_kind, FAULT_KIND_EMPTY, "empty fault kind");
        check_eq(fault_count, 1, "empty fault count");

        reset_dut;

        send_cycle(4'b0011, 1'b0);
        check_true(input_multi === 1'b1, "adjacent multi input classified");
        check_true(backend_fire === 1'b0, "multi does not fire backend");
        check_true(result_valid === 1'b0, "multi creates no held selection");
        check_eq(accepted_count, 0, "multi accepted count");
        check_true(fault_event === 1'b1, "multi fault event");
        check_eq(fault_kind, FAULT_KIND_MULTI, "multi fault kind");
        check_eq(fault_count, 1, "multi fault count");
        check_true(fault_sticky === 1'b1, "multi fault sticky");

        send_cycle(4'b0100, 1'b1);
        check_true(backend_fire === 1'b1, "legal recovers immediately");
        check_eq(backend_channel, 4'b0100, "recovery backend one-hot");
        check_eq(backend_index, 2, "recovery index");
        check_eq(accepted_count, 1, "recovery accepted count");
        check_eq(fault_count, 1, "legal sample does not increment fault");

        send_cycle({WIDTH{1'b0}}, 1'b1);
        check_eq(fault_count, 2, "recovery consume empty fault count");

        reset_dut;

        send_cycle(4'b0001, 1'b0);
        check_true(result_valid === 1'b1, "channel zero held");
        check_eq(result_onehot, 4'b0001, "channel zero one-hot");
        check_eq(result_index, 0, "channel zero index");
        check_eq(accepted_count, 1, "channel zero accepted count");

        send_cycle(4'b0110, 1'b0);
        check_eq(result_onehot, 4'b0001, "multi does not replace held zero");
        check_eq(result_index, 0, "held zero index remains");
        check_true(result_valid === 1'b1, "held valid remains under multi");
        check_true(input_multi === 1'b1, "later multi is visible");
        check_true(fault_event === 1'b1, "later multi is another fault");
        check_eq(fault_kind, FAULT_KIND_MULTI, "later multi kind");
        check_eq(fault_count, 1, "later multi fault count");
        check_eq(accepted_count, 1, "later multi not accepted");

        send_cycle({WIDTH{1'b0}}, 1'b0);
        check_eq(result_onehot, 4'b0001, "empty does not replace held zero");
        check_eq(result_index, 0, "held zero survives empty");
        check_eq(fault_kind, FAULT_KIND_EMPTY, "empty fault kind");
        check_eq(fault_count, 2, "empty fault count");

        send_cycle(tricky_multi[WIDTH-1:0], 1'b0);
        check_eq(result_onehot, 4'b0001, "bit-zero multi keeps old result");
        check_eq(result_index, 0, "bit-zero multi does not encode new zero");
        check_eq(fault_kind, FAULT_KIND_MULTI, "bit-zero multi kind");
        check_eq(fault_count, 3, "bit-zero multi fault count");

        @(negedge clk);
        onehot = {WIDTH{1'b0}};
        result_ready = 1'b0;
        fault_clear = 1'b1;
        @(posedge clk);
        #1;
        fault_clear = 1'b0;
        check_eq(fault_count, 0, "fault clear count");
        check_true(fault_sticky === 1'b0, "fault clear sticky");
        check_eq(fault_kind, FAULT_KIND_NONE, "fault clear kind");
        check_eq(result_onehot, 4'b0001, "fault clear preserves selection");

        illegal_count = 0;
        for (pattern = 0; pattern < (1 << WIDTH); pattern = pattern + 1) begin
            if (popcount(pattern[WIDTH-1:0]) != 1) begin
                send_cycle(pattern[WIDTH-1:0], 1'b0);
                illegal_count = illegal_count + 1;
                check_eq(result_onehot, 4'b0001, "every illegal pattern preserves hold");
                check_eq(result_index, 0, "every illegal pattern preserves index");
                check_true(result_valid === 1'b1, "hold valid throughout illegal sweep");
                check_eq(fault_count, illegal_count, "each illegal pattern counted");
                check_true(fault_sticky === 1'b1, "sticky fault throughout sweep");
                check_true(fault_event === 1'b1, "each illegal pattern events");
                check_eq(accepted_count, 1, "illegal sweep adds no acceptance");
                check_true(backend_fire === 1'b0, "illegal sweep no backend fire");
                if (pattern == 0) begin
                    check_eq(fault_kind, FAULT_KIND_EMPTY, "sweep empty kind");
                end else begin
                    check_eq(fault_kind, FAULT_KIND_MULTI, "sweep multi kind");
                end
            end
        end

        confirm_cycle(tricky_multi[WIDTH-1:0]);
        check_true(result_valid === 1'b0, "first consumer confirms held result");
        check_eq(result_onehot, 0, "confirmed result gated off");
        check_eq(accepted_count, 1, "invalid confirmation adds no acceptance");
        check_true(backend_fire === 1'b0, "first invalid confirmation no backend");
        check_eq(fault_count, illegal_count + 1, "first consumer invalid fault counted");

        confirm_cycle({WIDTH{1'b0}});
        check_true(result_valid === 1'b0, "second consumer sees idle result");
        check_eq(accepted_count, 1, "second confirmation adds no acceptance");
        check_true(backend_fire === 1'b0, "second invalid confirmation no backend");
        check_eq(fault_count, illegal_count + 2, "second consumer invalid fault counted");

        send_cycle(4'b0001, 1'b1);
        check_eq(backend_channel, 4'b0001, "adjacent same channel first sample");
        check_eq(accepted_count, 2, "first repeated channel accepted separately");
        send_cycle(4'b0001, 1'b1);
        check_eq(backend_channel, 4'b0001, "adjacent same channel second sample");
        check_eq(accepted_count, 3, "adjacent same channel not merged");
        check_true(backend_fire === 1'b1, "second repeated channel fires");

        for (random_cycle = 0; random_cycle < 200; random_cycle = random_cycle + 1) begin
            random_value = $random;
            send_cycle(random_value[WIDTH-1:0], random_value[0]);
        end

        #10;
        if (errors == 0 && monitor_errors == 0) begin
            $display("TEST PASSED width=%0d checks=%0d", WIDTH, checks);
            $finish(0);
        end else begin
            $display("TEST FAILED width=%0d agent_errors=%0d monitor_errors=%0d",
                     WIDTH, errors, monitor_errors);
            $finish(1);
        end
    end
endmodule
