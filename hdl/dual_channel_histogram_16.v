`default_nettype none

`define STRINGIFY(x) `"x`"
`define ASSERT(__condition) \
    if (!(__condition)) begin \
        $fatal(1, "Assertion failed: %s", `STRINGIFY(__condition)); \
    end

module DualChannelHistogram16(
    input wire clk,
    input wire[3:0] read_address,
    output reg[7:0] read_data,
    input wire read_request,
    output reg read_valid,
    input wire rst,
    input wire[3:0] source0_class,
    input wire source0_valid,
    input wire[3:0] source1_class,
    input wire source1_valid);
reg[7:0] count[15:0];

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
        count[8] <= 'h0;
        count[9] <= 'h0;
        count[10] <= 'h0;
        count[11] <= 'h0;
        count[12] <= 'h0;
        count[13] <= 'h0;
        count[14] <= 'h0;
        count[15] <= 'h0;
    end else begin
        read_valid <= read_request;
        if (read_request) begin
            read_data <= count[read_address];
        end
        if (read_request & (read_address == 4'h0)) begin
            count[0] <= ((source0_valid & (source0_class == 4'h0)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h0)) ? 8'h1 : 8'h0);
        end else begin
            count[0] <= ((((source0_valid & (source0_class == 4'h0)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h0)) ? 8'h1 : 8'h0)) > (8'hff - count[0])) ? 8'hff : (count[0] + ((source0_valid & (source0_class == 4'h0)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h0)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h1)) begin
            count[1] <= ((source0_valid & (source0_class == 4'h1)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h1)) ? 8'h1 : 8'h0);
        end else begin
            count[1] <= ((((source0_valid & (source0_class == 4'h1)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h1)) ? 8'h1 : 8'h0)) > (8'hff - count[1])) ? 8'hff : (count[1] + ((source0_valid & (source0_class == 4'h1)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h1)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h2)) begin
            count[2] <= ((source0_valid & (source0_class == 4'h2)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h2)) ? 8'h1 : 8'h0);
        end else begin
            count[2] <= ((((source0_valid & (source0_class == 4'h2)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h2)) ? 8'h1 : 8'h0)) > (8'hff - count[2])) ? 8'hff : (count[2] + ((source0_valid & (source0_class == 4'h2)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h2)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h3)) begin
            count[3] <= ((source0_valid & (source0_class == 4'h3)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h3)) ? 8'h1 : 8'h0);
        end else begin
            count[3] <= ((((source0_valid & (source0_class == 4'h3)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h3)) ? 8'h1 : 8'h0)) > (8'hff - count[3])) ? 8'hff : (count[3] + ((source0_valid & (source0_class == 4'h3)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h3)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h4)) begin
            count[4] <= ((source0_valid & (source0_class == 4'h4)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h4)) ? 8'h1 : 8'h0);
        end else begin
            count[4] <= ((((source0_valid & (source0_class == 4'h4)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h4)) ? 8'h1 : 8'h0)) > (8'hff - count[4])) ? 8'hff : (count[4] + ((source0_valid & (source0_class == 4'h4)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h4)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h5)) begin
            count[5] <= ((source0_valid & (source0_class == 4'h5)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h5)) ? 8'h1 : 8'h0);
        end else begin
            count[5] <= ((((source0_valid & (source0_class == 4'h5)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h5)) ? 8'h1 : 8'h0)) > (8'hff - count[5])) ? 8'hff : (count[5] + ((source0_valid & (source0_class == 4'h5)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h5)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h6)) begin
            count[6] <= ((source0_valid & (source0_class == 4'h6)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h6)) ? 8'h1 : 8'h0);
        end else begin
            count[6] <= ((((source0_valid & (source0_class == 4'h6)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h6)) ? 8'h1 : 8'h0)) > (8'hff - count[6])) ? 8'hff : (count[6] + ((source0_valid & (source0_class == 4'h6)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h6)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h7)) begin
            count[7] <= ((source0_valid & (source0_class == 4'h7)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h7)) ? 8'h1 : 8'h0);
        end else begin
            count[7] <= ((((source0_valid & (source0_class == 4'h7)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h7)) ? 8'h1 : 8'h0)) > (8'hff - count[7])) ? 8'hff : (count[7] + ((source0_valid & (source0_class == 4'h7)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h7)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h8)) begin
            count[8] <= ((source0_valid & (source0_class == 4'h8)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h8)) ? 8'h1 : 8'h0);
        end else begin
            count[8] <= ((((source0_valid & (source0_class == 4'h8)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h8)) ? 8'h1 : 8'h0)) > (8'hff - count[8])) ? 8'hff : (count[8] + ((source0_valid & (source0_class == 4'h8)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h8)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'h9)) begin
            count[9] <= ((source0_valid & (source0_class == 4'h9)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h9)) ? 8'h1 : 8'h0);
        end else begin
            count[9] <= ((((source0_valid & (source0_class == 4'h9)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h9)) ? 8'h1 : 8'h0)) > (8'hff - count[9])) ? 8'hff : (count[9] + ((source0_valid & (source0_class == 4'h9)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'h9)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'ha)) begin
            count[10] <= ((source0_valid & (source0_class == 4'ha)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'ha)) ? 8'h1 : 8'h0);
        end else begin
            count[10] <= ((((source0_valid & (source0_class == 4'ha)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'ha)) ? 8'h1 : 8'h0)) > (8'hff - count[10])) ? 8'hff : (count[10] + ((source0_valid & (source0_class == 4'ha)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'ha)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'hb)) begin
            count[11] <= ((source0_valid & (source0_class == 4'hb)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hb)) ? 8'h1 : 8'h0);
        end else begin
            count[11] <= ((((source0_valid & (source0_class == 4'hb)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hb)) ? 8'h1 : 8'h0)) > (8'hff - count[11])) ? 8'hff : (count[11] + ((source0_valid & (source0_class == 4'hb)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hb)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'hc)) begin
            count[12] <= ((source0_valid & (source0_class == 4'hc)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hc)) ? 8'h1 : 8'h0);
        end else begin
            count[12] <= ((((source0_valid & (source0_class == 4'hc)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hc)) ? 8'h1 : 8'h0)) > (8'hff - count[12])) ? 8'hff : (count[12] + ((source0_valid & (source0_class == 4'hc)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hc)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'hd)) begin
            count[13] <= ((source0_valid & (source0_class == 4'hd)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hd)) ? 8'h1 : 8'h0);
        end else begin
            count[13] <= ((((source0_valid & (source0_class == 4'hd)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hd)) ? 8'h1 : 8'h0)) > (8'hff - count[13])) ? 8'hff : (count[13] + ((source0_valid & (source0_class == 4'hd)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hd)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'he)) begin
            count[14] <= ((source0_valid & (source0_class == 4'he)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'he)) ? 8'h1 : 8'h0);
        end else begin
            count[14] <= ((((source0_valid & (source0_class == 4'he)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'he)) ? 8'h1 : 8'h0)) > (8'hff - count[14])) ? 8'hff : (count[14] + ((source0_valid & (source0_class == 4'he)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'he)) ? 8'h1 : 8'h0));
        end
        if (read_request & (read_address == 4'hf)) begin
            count[15] <= ((source0_valid & (source0_class == 4'hf)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hf)) ? 8'h1 : 8'h0);
        end else begin
            count[15] <= ((((source0_valid & (source0_class == 4'hf)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hf)) ? 8'h1 : 8'h0)) > (8'hff - count[15])) ? 8'hff : (count[15] + ((source0_valid & (source0_class == 4'hf)) ? 8'h1 : 8'h0) + ((source1_valid & (source1_class == 4'hf)) ? 8'h1 : 8'h0));
        end
    end
end
endmodule
