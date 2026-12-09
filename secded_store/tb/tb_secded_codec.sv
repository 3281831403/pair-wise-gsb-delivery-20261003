`timescale 1ns/1ps

module tb_secded_codec;
    `include "secded_defs.vh"

    localparam integer DATA_WIDTH = 8;
    localparam integer HB         = secded_hamming_bits(DATA_WIDTH);
    localparam integer HAMM_W     = DATA_WIDTH + HB;
    localparam integer CODE_W     = HAMM_W + 1;
    localparam integer POS_W      = (CODE_W <= 1) ? 1 : $clog2(CODE_W);

    logic [DATA_WIDTH-1:0] enc_data;
    wire  [CODE_W-1:0]     code_word;
    logic [CODE_W-1:0]     corrupted;

    wire  [DATA_WIDTH-1:0] decoded_data;
    wire  [DATA_WIDTH-1:0] raw_data;
    wire  [CODE_W-1:0]     corrected_code;
    wire  [DATA_WIDTH-1:0] repair_mask;
    wire  [HB-1:0]         syndrome;
    wire  [POS_W-1:0]      error_pos;
    wire                   single_error;
    wire                   double_error;

    secded_encoder #(
        .DATA_WIDTH(DATA_WIDTH)
    ) u_encoder (
        .data_i(enc_data),
        .code_o(code_word)
    );

    secded_decoder #(
        .DATA_WIDTH(DATA_WIDTH)
    ) u_decoder (
        .code_i(corrupted),
        .data_o(decoded_data),
        .raw_data_o(raw_data),
        .corrected_code_o(corrected_code),
        .correction_mask_o(repair_mask),
        .syndrome_o(syndrome),
        .error_pos_o(error_pos),
        .single_err_o(single_error),
        .double_err_o(double_error)
    );

    integer errors;
    integer checks;
    integer pattern;
    integer bit_a;
    integer bit_b;
    integer data_index;
    logic [DATA_WIDTH-1:0] expected_raw;
    logic [DATA_WIDTH-1:0] expected_mask;
    logic [HB-1:0]         expected_syndrome;

    task automatic check_true(input logic condition, input string message);
        begin
            if (condition !== 1'b1) begin
                errors = errors + 1;
                $display("FAIL: %s", message);
            end
        end
    endtask

    always @(*) begin
        expected_raw = enc_data;
        for (data_index = 0; data_index < DATA_WIDTH;
             data_index = data_index + 1) begin
            if ((corrupted[secded_data_position(DATA_WIDTH, data_index)] !==
                 enc_data[data_index]))
                expected_raw[data_index] =
                    corrupted[secded_data_position(DATA_WIDTH, data_index)];
        end
        expected_mask = enc_data ^ expected_raw;
    end

    initial begin
        errors = 0;
        checks = 0;

        for (pattern = 0; pattern < (1 << DATA_WIDTH);
             pattern = pattern + 1) begin
            enc_data = pattern[DATA_WIDTH-1:0];
            #1;

            corrupted = code_word;
            #1;
            checks = checks + 1;
            check_true(syndrome == {HB{1'b0}}, "clean syndrome");
            check_true(!single_error && !double_error, "clean flags");
            check_true(decoded_data == pattern[DATA_WIDTH-1:0],
                       "clean data");
            check_true(raw_data == pattern[DATA_WIDTH-1:0], "clean raw");
            check_true(corrected_code == code_word, "clean corrected code");
            check_true(repair_mask == {DATA_WIDTH{1'b0}}, "clean mask");
            check_true(error_pos == {POS_W{1'b0}}, "clean position");

            for (bit_a = 0; bit_a < CODE_W; bit_a = bit_a + 1) begin
                corrupted = code_word ^ (1 << bit_a);
                #1;
                checks = checks + 1;
                expected_syndrome = (bit_a < HAMM_W) ?
                                    (bit_a + 1) : {HB{1'b0}};
                check_true(single_error && !double_error,
                           "single flags");
                check_true(decoded_data == pattern[DATA_WIDTH-1:0],
                           "single corrected data");
                check_true(raw_data == expected_raw, "single raw data");
                check_true(repair_mask == expected_mask, "single mask");
                check_true(corrected_code == code_word,
                           "single corrected code");
                check_true(syndrome == expected_syndrome,
                           "single syndrome");
                check_true(error_pos == bit_a[POS_W-1:0],
                           "single error position");
            end

            for (bit_a = 0; bit_a < CODE_W; bit_a = bit_a + 1) begin
                for (bit_b = bit_a + 1; bit_b < CODE_W;
                     bit_b = bit_b + 1) begin
                    corrupted = code_word ^
                                ((1 << bit_a) | (1 << bit_b));
                    #1;
                    checks = checks + 1;
                    check_true(!single_error && double_error,
                               "double flags");
                    check_true(decoded_data == expected_raw,
                               "double returns raw data");
                    check_true(raw_data == expected_raw, "double raw");
                    check_true(repair_mask == {DATA_WIDTH{1'b0}},
                               "double makes no payload repair");
                    check_true(corrected_code == corrupted,
                               "double leaves code unchanged");
                    check_true(error_pos == {POS_W{1'b0}},
                               "double position");
                end
            end
        end

        $display("METRIC codec_patterns %0d", (1 << DATA_WIDTH));
        $display("METRIC codec_code_width %0d", CODE_W);
        $display("METRIC codec_checks %0d", checks);
        if (errors == 0) begin
            $display("CODEC PASS checks=%0d data_width=%0d code_width=%0d",
                     checks, DATA_WIDTH, CODE_W);
            $finish(0);
        end
        $display("CODEC FAIL errors=%0d checks=%0d", errors, checks);
        $finish(1);
    end
endmodule
