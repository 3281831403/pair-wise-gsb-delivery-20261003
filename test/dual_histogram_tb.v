`timescale 1ns/1ps

module dual_histogram_tb;
    localparam NUM_BINS = 8;
    localparam ADDR_WIDTH = 3;
    localparam COUNT_WIDTH = 8;

    reg clk = 1'b0;
    reg rst = 1'b1;

    reg source0_valid = 1'b0;
    reg [ADDR_WIDTH-1:0] source0_class = 3'b000;
    reg source1_valid = 1'b0;
    reg [ADDR_WIDTH-1:0] source1_class = 3'b000;

    reg read_request = 1'b0;
    reg [ADDR_WIDTH-1:0] read_address = 3'b000;
    wire [COUNT_WIDTH-1:0] read_data;
    wire read_valid;

    integer errors = 0;
    integer seed = 32'h76752;
    integer cycle;
    integer bin;
    reg [COUNT_WIDTH-1:0] model [0:NUM_BINS-1];

    reg [ADDR_WIDTH-1:0] random_class0;
    reg [ADDR_WIDTH-1:0] random_class1;
    reg [ADDR_WIDTH-1:0] random_read_addr;
    reg random_read_cycle;
    reg [COUNT_WIDTH-1:0] random_old_value;
    reg [1:0] random_arrivals;

    DualChannelHistogram dut (
        .clk(clk),
        .rst(rst),
        .source0_valid(source0_valid),
        .source0_class(source0_class),
        .source1_valid(source1_valid),
        .source1_class(source1_class),
        .read_request(read_request),
        .read_address(read_address),
        .read_data(read_data),
        .read_valid(read_valid)
    );

    always #5 clk = ~clk;

    function [COUNT_WIDTH-1:0] saturating_add;
        input [COUNT_WIDTH-1:0] value;
        input [1:0] increment;
        reg [COUNT_WIDTH:0] sum;
        begin
            sum = {1'b0, value} + {1'b0, increment};
            saturating_add = (sum > 9'd255) ? 8'hff : sum[COUNT_WIDTH-1:0];
        end
    endfunction

    task automatic check_equal;
        input [255:0] label;
        input [COUNT_WIDTH-1:0] actual;
        input [COUNT_WIDTH-1:0] expected;
        begin
            if (actual !== expected) begin
                $display("ERROR: %0s: actual=%0d expected=%0d", label, actual, expected);
                errors = errors + 1;
            end
        end
    endtask

    task automatic check_valid;
        input [255:0] label;
        input actual;
        input expected;
        begin
            if (actual !== expected) begin
                $display("ERROR: %0s: valid actual=%b expected=%b", label, actual, expected);
                errors = errors + 1;
            end
        end
    endtask

    task automatic reset_dut;
        begin
            rst = 1'b1;
            source0_valid = 1'b0;
            source1_valid = 1'b0;
            read_request = 1'b0;
            repeat (3) @(posedge clk);
            rst = 1'b0;
            @(posedge clk);
        end
    endtask

    task automatic send_sample;
        input valid0;
        input [ADDR_WIDTH-1:0] class0;
        input valid1;
        input [ADDR_WIDTH-1:0] class1;
        begin
            @(negedge clk);
            source0_valid = valid0;
            source0_class = class0;
            source1_valid = valid1;
            source1_class = class1;
            read_request = 1'b0;
            read_address = 3'b000;
            @(posedge clk);
            #1;

            if (valid0) begin
                model[class0] = saturating_add(model[class0], 2'd1);
            end
            if (valid1) begin
                model[class1] = saturating_add(model[class1], 2'd1);
            end

            source0_valid = 1'b0;
            source1_valid = 1'b0;
        end
    endtask

    task automatic read_clear_bin;
        input [ADDR_WIDTH-1:0] address;
        reg [COUNT_WIDTH-1:0] expected;
        begin
            expected = model[address];
            @(negedge clk);
            source0_valid = 1'b0;
            source1_valid = 1'b0;
            read_request = 1'b1;
            read_address = address;
            @(posedge clk);
            #1;

            check_valid("read response valid", read_valid, 1'b1);
            check_equal("read data", read_data, expected);
            model[address] = 8'h00;

            @(negedge clk);
            read_request = 1'b0;
            read_address = 3'b000;
            @(posedge clk);
            #1;
            check_valid("read valid deassert", read_valid, 1'b0);
        end
    endtask

    task automatic collision_read;
        input [ADDR_WIDTH-1:0] address;
        input second_source;
        input [COUNT_WIDTH-1:0] old_value;
        input [COUNT_WIDTH-1:0] new_value;
        begin
            @(negedge clk);
            source0_valid = 1'b1;
            source0_class = address;
            source1_valid = second_source;
            source1_class = address;
            read_request = 1'b1;
            read_address = address;
            @(posedge clk);
            #1;

            check_valid("collision read valid", read_valid, 1'b1);
            check_equal("collision old value", read_data, old_value);
            model[address] = new_value;

            @(negedge clk);
            read_request = 1'b0;
            read_address = 3'b000;
            source0_valid = 1'b0;
            source1_valid = 1'b0;
            @(posedge clk);
            #1;

            read_clear_bin(address);
            check_equal("collision retained new value", read_data, new_value);
        end
    endtask

    initial begin
        for (bin = 0; bin < NUM_BINS; bin = bin + 1) begin
            model[bin] = 8'h00;
        end

        reset_dut;
        check_valid("initial no-read state", read_valid, 1'b0);
        check_equal("initial zero data", read_data, 8'h00);
        read_clear_bin(3'd0);

        send_sample(1'b1, 3'd2, 1'b1, 3'd2);
        read_clear_bin(3'd2);

        send_sample(1'b1, 3'd3, 1'b1, 3'd5);
        read_clear_bin(3'd3);
        read_clear_bin(3'd5);

        read_clear_bin(3'd1);
        read_clear_bin(3'd4);
        read_clear_bin(3'd6);
        read_clear_bin(3'd7);

        for (cycle = 0; cycle < 7; cycle = cycle + 1) begin
            send_sample(1'b1, 3'd4, 1'b0, 3'd0);
        end
        collision_read(3'd4, 1'b1, 8'd7, 8'd2);

        for (cycle = 0; cycle < 3; cycle = cycle + 1) begin
            send_sample(1'b1, 3'd6, 1'b1, 3'd6);
        end
        collision_read(3'd6, 1'b0, 8'd6, 8'd1);

        for (cycle = 0; cycle < 127; cycle = cycle + 1) begin
            send_sample(1'b1, 3'd7, 1'b1, 3'd7);
        end
        send_sample(1'b1, 3'd7, 1'b1, 3'd7);
        read_clear_bin(3'd7);

        for (cycle = 0; cycle < 127; cycle = cycle + 1) begin
            send_sample(1'b1, 3'd7, 1'b1, 3'd7);
        end
        send_sample(1'b1, 3'd7, 1'b0, 3'd0);
        send_sample(1'b1, 3'd7, 1'b1, 3'd1);
        read_clear_bin(3'd7);
        read_clear_bin(3'd1);

        for (bin = 0; bin < NUM_BINS; bin = bin + 1) begin
            read_clear_bin(bin[ADDR_WIDTH-1:0]);
        end

        for (cycle = 0; cycle < 5000; cycle = cycle + 1) begin
            random_class0 = $random(seed) & 3'h7;
            random_class1 = $random(seed) & 3'h7;
            random_read_cycle = (($random(seed) & 3'h7) == 3'h0);
            random_read_addr = $random(seed) & 3'h7;
            random_old_value = model[random_read_addr];

            @(negedge clk);
            source0_valid = 1'b1;
            source0_class = random_class0;
            source1_valid = 1'b1;
            source1_class = random_class1;
            read_request = random_read_cycle;
            read_address = random_read_addr;
            @(posedge clk);
            #1;

            if (random_read_cycle) begin
                check_valid("random read valid", read_valid, 1'b1);
                check_equal("random read old value", read_data, random_old_value);
                random_arrivals = (random_class0 == random_read_addr) +
                                  (random_class1 == random_read_addr);
                model[random_read_addr] =
                    saturating_add(8'h00, random_arrivals);
            end

            for (bin = 0; bin < NUM_BINS; bin = bin + 1) begin
                if (random_read_cycle && bin == random_read_addr) begin
                    // The read-clear branch already retained this cycle's arrivals.
                end else begin
                    random_arrivals = (random_class0 == bin[ADDR_WIDTH-1:0]) +
                                      (random_class1 == bin[ADDR_WIDTH-1:0]);
                    model[bin] =
                        saturating_add(model[bin], random_arrivals);
                end
            end
        end

        @(negedge clk);
        source0_valid = 1'b0;
        source1_valid = 1'b0;
        read_request = 1'b0;
        @(posedge clk);
        #1;

        for (bin = 0; bin < NUM_BINS; bin = bin + 1) begin
            read_clear_bin(bin[ADDR_WIDTH-1:0]);
        end

        if (errors == 0) begin
            $display("DUAL_HISTOGRAM_TB_PASSED");
        end else begin
            $display("DUAL_HISTOGRAM_TB_FAILED: %0d error(s)", errors);
        end
        $finish;
    end

    initial begin
        #2_000_000;
        $display("DUAL_HISTOGRAM_TB_TIMEOUT");
        $finish;
    end
endmodule
