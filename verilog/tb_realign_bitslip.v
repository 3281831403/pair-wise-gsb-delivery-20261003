// Waveform/check bench for the Migen-generated RelockBitSlip_8.
// The Python verification flow exports build/realign_bitslip/RelockBitSlip.v
// with module name RelockBitSlip and runs this bench through Yosys sim.
`timescale 1ns/1ps

module tb_realign_bitslip(
    input clk
);

    reg [7:0] i = 8'hA5;
    reg request = 1'b0;
    reg [2:0] request_position = 3'd0;
    integer cycle = 0;

    wire [7:0] o;
    wire [2:0] position;
    wire valid;
    wire first;
    wire [7:0] first_data;
    wire busy;

    RelockBitSlip dut (
        .i(i),
        .o(o),
        .position(position),
        .request(request),
        .request_position(request_position),
        .valid(valid),
        .first(first),
        .first_data(first_data),
        .busy(busy),
        .sys_clk(clk),
        .sys_rst(1'b0)
    );

    always @(negedge clk) begin
        case (cycle)
            0: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            1: begin i <= 8'h5A; request <= 1'b0; request_position <= 3'd0; end
            2: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            3: begin i <= 8'h5A; request <= 1'b0; request_position <= 3'd0; end
            4: begin i <= 8'h10; request <= 1'b0; request_position <= 3'd0; end
            5: begin i <= 8'h20; request <= 1'b0; request_position <= 3'd0; end
            6: begin i <= 8'h30; request <= 1'b0; request_position <= 3'd0; end
            7: begin i <= 8'h40; request <= 1'b0; request_position <= 3'd0; end
            8: begin i <= 8'h50; request <= 1'b1; request_position <= 3'd3; end
            9: begin i <= 8'h60; request <= 1'b1; request_position <= 3'd6; end
            10: begin i <= 8'h70; request <= 1'b1; request_position <= 3'd0; end
            11: begin i <= 8'h80; request <= 1'b0; request_position <= 3'd0; end
            12: begin i <= 8'hC3; request <= 1'b0; request_position <= 3'd0; end
            13: begin i <= 8'h3C; request <= 1'b0; request_position <= 3'd0; end
            14: begin i <= 8'h0F; request <= 1'b0; request_position <= 3'd0; end
            15: begin i <= 8'hF0; request <= 1'b0; request_position <= 3'd0; end
            16: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            17: begin i <= 8'h5A; request <= 1'b0; request_position <= 3'd0; end
            18: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            19: begin i <= 8'h5A; request <= 1'b0; request_position <= 3'd0; end
            20: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            21: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            22: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            23: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            24: begin i <= 8'hA5; request <= 1'b1; request_position <= 3'd0; end
            25: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            26: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            27: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            28: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            29: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            30: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            31: begin i <= 8'hA5; request <= 1'b0; request_position <= 3'd0; end
            default: begin
                i <= 8'h00;
                request <= 1'b0;
                request_position <= 3'd0;
            end
        endcase
        cycle <= cycle + 1;
    end

`ifdef REALIGN_DUMP_VCD
    initial begin
        $dumpfile("realign_boundary.vcd");
        $dumpvars(0, tb_realign_bitslip);
    end
`endif

endmodule
