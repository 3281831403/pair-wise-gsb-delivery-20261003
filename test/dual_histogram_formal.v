`timescale 1ns/1ps

module dual_histogram_formal (
    input clk,
    input source0_valid,
    input [2:0] source0_class,
    input source1_valid,
    input [2:0] source1_class,
    input read_request,
    input [2:0] read_address,
    output [7:0] read_data,
    output read_valid
);

    reg rst = 1'b1;
    reg [2:0] reset_cycles = 3'd0;

    always @(posedge clk) begin
        if (reset_cycles < 3'd3) begin
            reset_cycles <= reset_cycles + 3'd1;
        end else begin
            rst <= 1'b0;
        end
    end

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

    function [7:0] saturating_add;
        input [7:0] value;
        input [1:0] increment;
        reg [8:0] sum;
        begin
            sum = {1'b0, value} + {1'b0, increment};
            saturating_add = (sum > 9'd255) ? 8'hff : sum[7:0];
        end
    endfunction

    reg [7:0] reference_count [0:7];
    reg [7:0] reference_data;
    reg reference_valid;
    reg [1:0] arrivals;
    integer bin_index;

    wire check_enabled = !rst;

    always @(posedge clk) begin
        if (rst) begin
            reference_valid <= 1'b0;
            reference_data <= 8'h00;
            for (bin_index = 0; bin_index < 8; bin_index = bin_index + 1) begin
                reference_count[bin_index] <= 8'h00;
            end
        end else begin
            reference_valid <= read_request;
            if (read_request) begin
                reference_data <= reference_count[read_address];
            end

            for (bin_index = 0; bin_index < 8; bin_index = bin_index + 1) begin
                arrivals = (source0_valid && (source0_class == bin_index[2:0])) +
                           (source1_valid && (source1_class == bin_index[2:0]));
                if (read_request && (read_address == bin_index[2:0])) begin
                    reference_count[bin_index] <= saturating_add(8'h00, arrivals);
                end else begin
                    reference_count[bin_index] <=
                        saturating_add(reference_count[bin_index], arrivals);
                end
            end
        end
    end

    always @(posedge clk) begin
        if (check_enabled) begin
            assert (read_valid == reference_valid);
            assert (read_data == reference_data);
        end
    end

    always @(posedge clk) begin
        cover (read_request && (read_address == 3'd4) &&
                source0_valid && (source0_class == 3'd4) &&
                source1_valid && (source1_class == 3'd4));
        cover (read_request && (read_address == 3'd4) &&
                source0_valid && (source0_class == 3'd4) &&
                !source1_valid);
    end
endmodule
