`timescale 1ns/1ps

// Systematic extended-Hamming (SECDED) encoder.
//
// The generated codeword contains Hamming check bits at zero-based positions
// 0, 1, 3, 7, ... (one-based 1, 2, 4, 8, ...), data bits in the remaining
// Hamming positions, and an even overall-parity bit in the last vector bit.
module secded_encoder #(
    parameter integer DATA_WIDTH = 8
) (
    data_i,
    code_o
);
    `include "secded_defs.vh"

    localparam integer HB      = secded_hamming_bits(DATA_WIDTH);
    localparam integer HAMM_W  = DATA_WIDTH + HB;
    localparam integer CODE_W  = HAMM_W + 1;

    input  wire [DATA_WIDTH-1:0] data_i;
    output wire [CODE_W-1:0]     code_o;

    integer data_index;
    integer check_index;
    integer scan_index;
    integer check_position;
    reg [CODE_W-1:0] codeword;

    always @(*) begin
        codeword = {CODE_W{1'b0}};

        for (data_index = 0; data_index < DATA_WIDTH;
             data_index = data_index + 1) begin
            codeword[secded_data_position(DATA_WIDTH, data_index)] =
                data_i[data_index];
        end

        // Compute each Hamming check bit over all positions that select it.
        // Check bits are built in ascending order, so lower check bits used by
        // a higher one have already been resolved.
        for (check_index = 0; check_index < HB;
             check_index = check_index + 1) begin
            check_position = (1 << check_index) - 1;
            codeword[check_position] = 1'b0;
            for (scan_index = 0; scan_index < HAMM_W;
                 scan_index = scan_index + 1) begin
                if ((scan_index != check_position) &&
                    (((scan_index + 1) & (1 << check_index)) != 0)) begin
                    codeword[check_position] =
                        codeword[check_position] ^ codeword[scan_index];
                end
            end
        end

        // Even overall parity over the complete Hamming vector.
        codeword[CODE_W-1] = 1'b0;
        for (scan_index = 0; scan_index < HAMM_W;
             scan_index = scan_index + 1) begin
            codeword[CODE_W-1] = codeword[CODE_W-1] ^ codeword[scan_index];
        end
    end

    assign code_o = codeword;
endmodule
