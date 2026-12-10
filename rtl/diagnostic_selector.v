`timescale 1ns/1ps

module diagnostic_selector #(
    parameter integer WIDTH = 4,
    parameter integer INDEX_WIDTH = (WIDTH <= 1) ? 1 : $clog2(WIDTH),
    parameter integer FAULT_COUNT_WIDTH = 4,
    parameter integer ACCEPT_COUNT_WIDTH = 8
) (
    input  wire                              clk,
    input  wire                              rst,
    input  wire [WIDTH-1:0]                  onehot_i,

    output wire                              input_empty_o,
    output wire                              input_legal_o,
    output wire                              input_multi_o,
    output wire [1:0]                        input_status_o,
    output wire [INDEX_WIDTH-1:0]            direct_index_o,

    output wire                              result_valid_o,
    output wire [WIDTH-1:0]                  result_onehot_o,
    output wire [INDEX_WIDTH-1:0]            result_index_o,
    input  wire                              result_ready_i,

    output reg                               backend_fire_o,
    output wire [WIDTH-1:0]                  backend_channel_o,
    output wire [INDEX_WIDTH-1:0]            backend_index_o,
    output reg  [ACCEPT_COUNT_WIDTH-1:0]     accepted_count_o,

    output reg                               fault_event_o,
    output reg                               fault_sticky_o,
    output reg  [1:0]                        fault_kind_o,
    output reg  [FAULT_COUNT_WIDTH-1:0]      fault_count_o,
    input  wire                              fault_clear_i
);

    localparam [1:0] INPUT_STATUS_EMPTY = 2'd0;
    localparam [1:0] INPUT_STATUS_LEGAL = 2'd1;
    localparam [1:0] INPUT_STATUS_MULTI = 2'd2;

    localparam [1:0] FAULT_KIND_NONE  = 2'd0;
    localparam [1:0] FAULT_KIND_EMPTY = 2'd1;
    localparam [1:0] FAULT_KIND_MULTI = 2'd2;

    function [INDEX_WIDTH-1:0] encode_onehot;
        input [WIDTH-1:0] value;
        integer channel;
        begin
            encode_onehot = {INDEX_WIDTH{1'b0}};
            for (channel = 0; channel < WIDTH; channel = channel + 1) begin
                if (value[channel]) begin
                    encode_onehot = channel[INDEX_WIDTH-1:0];
                end
            end
        end
    endfunction

    wire input_is_empty  = (onehot_i == {WIDTH{1'b0}});
    wire input_has_bit   = |onehot_i;
    wire input_is_multi  = |(onehot_i & (onehot_i - 1'b1));
    wire input_is_legal  = input_has_bit && !input_is_multi;
    wire input_is_invalid = input_is_empty || input_is_multi;

    reg [WIDTH-1:0] held_onehot_q;
    reg             held_valid_q;

    wire consumer_take_w = held_valid_q && result_ready_i;
    wire accept_w        = input_is_legal && (!held_valid_q || result_ready_i);

    assign input_empty_o     = input_is_empty;
    assign input_legal_o     = input_is_legal;
    assign input_multi_o     = input_is_multi;
    assign input_status_o    = input_is_empty ? INPUT_STATUS_EMPTY :
                               input_is_legal ? INPUT_STATUS_LEGAL :
                                                 INPUT_STATUS_MULTI;
    assign direct_index_o    = encode_onehot(onehot_i);

    assign result_valid_o    = held_valid_q;
    assign result_onehot_o   = held_valid_q ? held_onehot_q : {WIDTH{1'b0}};
    assign result_index_o    = result_valid_o ? encode_onehot(held_onehot_q) :
                                                 {INDEX_WIDTH{1'b0}};
    assign backend_channel_o = backend_fire_o ? held_onehot_q :
                                                {WIDTH{1'b0}};
    assign backend_index_o  = encode_onehot(backend_channel_o);

    always @(posedge clk) begin
        if (rst) begin
            held_valid_q        <= 1'b0;
            held_onehot_q        <= {WIDTH{1'b0}};
            backend_fire_o       <= 1'b0;
            accepted_count_o     <= {ACCEPT_COUNT_WIDTH{1'b0}};
            fault_event_o        <= 1'b0;
            fault_sticky_o       <= 1'b0;
            fault_kind_o         <= FAULT_KIND_NONE;
            fault_count_o        <= {FAULT_COUNT_WIDTH{1'b0}};
        end else begin
            backend_fire_o <= accept_w;
            fault_event_o   <= input_is_invalid;

            if (accept_w) begin
                held_valid_q      <= 1'b1;
                held_onehot_q     <= onehot_i;
                if (accepted_count_o != {ACCEPT_COUNT_WIDTH{1'b1}}) begin
                    accepted_count_o <= accepted_count_o + 1'b1;
                end
            end else begin
                if (consumer_take_w) begin
                    held_valid_q <= 1'b0;
                end
            end

            if (fault_clear_i) begin
                fault_sticky_o <= 1'b0;
                fault_kind_o   <= FAULT_KIND_NONE;
                fault_count_o  <= {FAULT_COUNT_WIDTH{1'b0}};
            end else if (input_is_invalid) begin
                fault_sticky_o <= 1'b1;
                fault_kind_o   <= input_is_empty ? FAULT_KIND_EMPTY :
                                                   FAULT_KIND_MULTI;
                if (fault_count_o != {FAULT_COUNT_WIDTH{1'b1}}) begin
                    fault_count_o <= fault_count_o + 1'b1;
                end
            end
        end
    end

endmodule
