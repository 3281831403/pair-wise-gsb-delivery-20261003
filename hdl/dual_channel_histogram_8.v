`default_nettype none

`define STRINGIFY(x) `"x`"
`define ASSERT(__condition) \
    if (!(__condition)) begin \
        $fatal(1, "Assertion failed: %s", `STRINGIFY(__condition)); \
    end

module DualChannelHistogram(
    input wire clk,
    input wire[2:0] read_address,
    output reg[7:0] read_data,
    input wire read_request,
    output reg read_valid,
    input wire rst,
    input wire[2:0] source0_class,
    input wire source0_valid,
    input wire[2:0] source1_class,
    input wire source1_valid);
reg[7:0] count[7:0];

always @(posedge clk) begin
    if (rst) begin
        read_valid <= 'h0;
        read_data <= 'h0;
        count[0] <= 'h0;
        count[1] <= 'h0;
        count[2] <= 'h0;
        count[3] <= 'h0;
        count[4] <= 'h0;
        count[5] <= 'h0;
        count[6] <= 'h0;
        count[7] <= 'h0;
    end else begin
        read_valid <= read_request;
        if (read_request) begin
            read_data <= count[read_address];
        end
        if (read_request & (read_address == 3'h0)) begin
            count[0] <= ((source0_valid & (source0_class == 3'h0)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h0)) ? 8'h1 : 8'h0);
        end else begin
            count[0] <= ((((source0_valid & (source0_class == 3'h0)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h0)) ? 8'h1 : 8'h0)) > (8'hff - count[0])) ? 8'hff : (count[0] + ((source0_valid & (source0_class == 3'h0)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h0)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 3'h1)) begin
            count[1] <= ((source0_valid & (source0_class == 3'h1)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h1)) ? 8'h1 : 8'h0);
        end else begin
            count[1] <= ((((source0_valid & (source0_class == 3'h1)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h1)) ? 8'h1 : 8'h0)) > (8'hff - count[1])) ? 8'hff : (count[1] + ((source0_valid & (source0_class == 3'h1)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h1)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 3'h2)) begin
            count[2] <= ((source0_valid & (source0_class == 3'h2)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h2)) ? 8'h1 : 8'h0);
        end else begin
            count[2] <= ((((source0_valid & (source0_class == 3'h2)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h2)) ? 8'h1 : 8'h0)) > (8'hff - count[2])) ? 8'hff : (count[2] + ((source0_valid & (source0_class == 3'h2)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h2)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 3'h3)) begin
            count[3] <= ((source0_valid & (source0_class == 3'h3)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h3)) ? 8'h1 : 8'h0);
        end else begin
            count[3] <= ((((source0_valid & (source0_class == 3'h3)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h3)) ? 8'h1 : 8'h0)) > (8'hff - count[3])) ? 8'hff : (count[3] + ((source0_valid & (source0_class == 3'h3)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h3)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 3'h4)) begin
            count[4] <= ((source0_valid & (source0_class == 3'h4)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h4)) ? 8'h1 : 8'h0);
        end else begin
            count[4] <= ((((source0_valid & (source0_class == 3'h4)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h4)) ? 8'h1 : 8'h0)) > (8'hff - count[4])) ? 8'hff : (count[4] + ((source0_valid & (source0_class == 3'h4)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h4)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 3'h5)) begin
            count[5] <= ((source0_valid & (source0_class == 3'h5)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h5)) ? 8'h1 : 8'h0);
        end else begin
            count[5] <= ((((source0_valid & (source0_class == 3'h5)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h5)) ? 8'h1 : 8'h0)) > (8'hff - count[5])) ? 8'hff : (count[5] + ((source0_valid & (source0_class == 3'h5)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h5)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 3'h6)) begin
            count[6] <= ((source0_valid & (source0_class == 3'h6)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h6)) ? 8'h1 : 8'h0);
        end else begin
            count[6] <= ((((source0_valid & (source0_class == 3'h6)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h6)) ? 8'h1 : 8'h0)) > (8'hff - count[6])) ? 8'hff : (count[6] + ((source0_valid & (source0_class == 3'h6)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h6)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 3'h7)) begin
            count[7] <= ((source0_valid & (source0_class == 3'h7)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h7)) ? 8'h1 : 8'h0);
        end else begin
            count[7] <= ((((source0_valid & (source0_class == 3'h7)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h7)) ? 8'h1 : 8'h0)) > (8'hff - count[7])) ? 8'hff : (count[7] + ((source0_valid & (source0_class == 3'h7)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 3'h7)) ? 8'h1 : 8'h0));
        end
    end
end
endmodule
