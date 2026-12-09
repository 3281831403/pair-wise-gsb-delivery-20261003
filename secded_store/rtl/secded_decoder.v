`timescale 1ns/1ps

// SECDED decoder with explicit correction provenance.
//
// Odd overall parity means one correctable bit.  A nonzero Hamming syndrome is
// the one-based Hamming position (syndrome-1 is the zero-based index); a zero
// syndrome with odd parity is the extra overall-parity bit.  Even parity with
// a nonzero syndrome means two errors and no correction.
module secded_decoder #(
    parameter integer DATA_WIDTH = 8
) (
    code_i,
    data_o,
    raw_data_o,
    corrected_code_o,
    correction_mask_o,
    syndrome_o,
    error_pos_o,
    single_err_o,
    double_err_o
);
    `include "secded_defs.vh"

    localparam integer HB      = secded_hamming_bits(DATA_WIDTH);
    localparam integer HAMM_W  = DATA_WIDTH + HB;
    localparam integer CODE_W  = HAMM_W + 1;
    localparam integer POS_W   = (CODE_W <= 1) ? 1 : $clog2(CODE_W);
    localparam [POS_W-1:0] OVERALL_POS = CODE_W - 1;
    localparam [HB-1:0]    HAMM_W_MAX  = HAMM_W;

    input  wire [CODE_W-1:0]       code_i;
    output reg  [DATA_WIDTH-1:0]   data_o;
    output reg  [DATA_WIDTH-1:0]   raw_data_o;
    output reg  [CODE_W-1:0]       corrected_code_o;
    output reg  [DATA_WIDTH-1:0]   correction_mask_o;
    output reg  [HB-1:0]           syndrome_o;
    output reg  [POS_W-1:0]        error_pos_o;
    output reg                     single_err_o;
    output reg                     double_err_o;

    integer check_index;
    integer scan_index;
    integer data_index;
    reg [HB-1:0]         syndrome;
    reg                  overall_parity;
    reg [CODE_W-1:0]     fixed_code;
    reg [DATA_WIDTH-1:0] corrected_data;
    reg [DATA_WIDTH-1:0] raw_data;

    always @(*) begin
        syndrome = {HB{1'b0}};
        for (check_index = 0; check_index < HB;
             check_index = check_index + 1) begin
            for (scan_index = 0; scan_index < HAMM_W;
                 scan_index = scan_index + 1) begin
                if (((scan_index + 1) & (1 << check_index)) != 0) begin
                    syndrome[check_index] =
                        syndrome[check_index] ^ code_i[scan_index];
                end
            end
        end

        overall_parity = 1'b0;
        for (scan_index = 0; scan_index < CODE_W;
             scan_index = scan_index + 1) begin
            overall_parity = overall_parity ^ code_i[scan_index];
        end

        fixed_code = code_i;
        // Guard the dynamic index: only a valid Hamming location is eligible.
        if (overall_parity && (syndrome != {HB{1'b0}}) &&
            (syndrome <= HAMM_W_MAX)) begin
            fixed_code[syndrome - 1] = ~code_i[syndrome - 1];
        end

        // Recompute the overall parity bit.  This also repairs a lone error in
        // that bit and leaves the payload untouched.
        fixed_code[CODE_W-1] = 1'b0;
        for (scan_index = 0; scan_index < HAMM_W;
             scan_index = scan_index + 1) begin
            fixed_code[CODE_W-1] =
                fixed_code[CODE_W-1] ^ fixed_code[scan_index];
        end

        for (data_index = 0; data_index < DATA_WIDTH;
             data_index = data_index + 1) begin
            raw_data[data_index] =
                code_i[secded_data_position(DATA_WIDTH, data_index)];
            corrected_data[data_index] =
                fixed_code[secded_data_position(DATA_WIDTH, data_index)];
        end

        raw_data_o        = raw_data;
        data_o            = corrected_data;
        corrected_code_o  = fixed_code;
        correction_mask_o = corrected_data ^ raw_data;
        syndrome_o        = syndrome;
        single_err_o      = overall_parity;
        double_err_o      = (!overall_parity) &&
                            (syndrome != {HB{1'b0}});

        if (overall_parity && (syndrome != {HB{1'b0}}) &&
            (syndrome <= HAMM_W_MAX)) begin
            error_pos_o = syndrome - 1;
        end else if (overall_parity) begin
            error_pos_o = OVERALL_POS;
        end else begin
            error_pos_o = {POS_W{1'b0}};
        end
    end
endmodule
