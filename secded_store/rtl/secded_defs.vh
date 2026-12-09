// SECDED geometry helpers shared by the encoder, decoder and testbenches.
//
// Extended Hamming layout uses one-based check positions 1, 2, 4, 8, ...,
// data in the remaining positions, and one final even-parity bit.  Expressions
// below use zero-based vector indices.

function integer secded_hamming_bits;
    input integer data_width;
    integer m;
    begin : secded_hamming_bits_body
        m = 1;
        while ((data_width + m + 1) > (1 << m)) begin
            m = m + 1;
        end
        secded_hamming_bits = m;
    end
endfunction

function integer secded_hamming_width;
    input integer data_width;
    begin : secded_hamming_width_body
        secded_hamming_width = data_width + secded_hamming_bits(data_width);
    end
endfunction

function integer secded_code_width;
    input integer data_width;
    begin : secded_code_width_body
        secded_code_width = secded_hamming_width(data_width) + 1;
    end
endfunction

function integer secded_data_position;
    input integer data_width;
    input integer data_index;
    integer hamming_bits;
    integer scan_index;
    integer one_based_position;
    integer seen_data;
    integer result;
    begin : secded_data_position_body
        hamming_bits = secded_hamming_bits(data_width);
        seen_data    = 0;
        result       = 0;
        for (scan_index = 0;
             scan_index < (data_width + hamming_bits);
             scan_index = scan_index + 1) begin
            one_based_position = scan_index + 1;
            if ((one_based_position & (one_based_position - 1)) != 0) begin
                if (seen_data == data_index) begin
                    result = scan_index;
                end
                seen_data = seen_data + 1;
            end
        end
        secded_data_position = result;
    end
endfunction
