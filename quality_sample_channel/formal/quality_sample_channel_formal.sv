`timescale 1ns/1ps

module quality_sample_channel_formal #(
    parameter int DATA_WIDTH  = 8,
    parameter int ID_WIDTH    = 8,
    parameter int SLOT_COUNT  = 2,
    parameter int HIST_DEPTH  = 32
) (
    input  wire                   clk,
    input  wire                   sample_valid,
    input  wire [DATA_WIDTH-1:0]  sample_data,
    input  wire                   grant_valid,
    input  wire [ID_WIDTH-1:0]    grant_id,
    input  wire                   grant_ok,
    input  wire                   cancel_valid,
    input  wire [ID_WIDTH-1:0]    cancel_id,
    input  wire                   result_ready
);

    reg [1:0] reset_count = 2'd0;
    always @(posedge clk)
        reset_count <= reset_count + 2'd1;

    wire rst_n = (reset_count >= 2'd2);

    wire sample_ready;
    wire accept_valid;
    wire [ID_WIDTH-1:0] accept_id;

    wire result_valid;
    wire [DATA_WIDTH-1:0] result_data;
    wire [ID_WIDTH-1:0] result_id;

    wire published_valid;
    wire [ID_WIDTH-1:0] published_id;
    wire completed_valid;
    wire [ID_WIDTH-1:0] completed_id;
    wire canceled_valid;
    wire [ID_WIDTH-1:0] canceled_id;
    wire rejected_valid;
    wire [ID_WIDTH-1:0] rejected_id;

    wire [$clog2(SLOT_COUNT+1)-1:0] occupied_count;
    wire capacity_full;

    quality_sample_channel #(
        .DATA_WIDTH(DATA_WIDTH),
        .ID_WIDTH(ID_WIDTH),
        .SLOT_COUNT(SLOT_COUNT)
    ) dut (
        .clk(clk),
        .rst_n(rst_n),
        .sample_valid(sample_valid),
        .sample_ready(sample_ready),
        .sample_data(sample_data),
        .accept_valid(accept_valid),
        .accept_id(accept_id),
        .grant_valid(grant_valid),
        .grant_id(grant_id),
        .grant_ok(grant_ok),
        .cancel_valid(cancel_valid),
        .cancel_id(cancel_id),
        .result_valid(result_valid),
        .result_ready(result_ready),
        .result_data(result_data),
        .result_id(result_id),
        .published_valid(published_valid),
        .published_id(published_id),
        .completed_valid(completed_valid),
        .completed_id(completed_id),
        .canceled_valid(canceled_valid),
        .canceled_id(canceled_id),
        .rejected_valid(rejected_valid),
        .rejected_id(rejected_id),
        .occupied_count(occupied_count),
        .capacity_full(capacity_full)
    );

    // The DUT emits the accepted token one cycle after the input handshake.
    // Hold the sampled payload until that token pulse is recorded.
    reg [DATA_WIDTH-1:0] pending_sample_data;
    always @(posedge clk) begin
        if (!rst_n)
            pending_sample_data <= '0;
        else if (sample_valid && sample_ready)
            pending_sample_data <= sample_data;
    end

    reg [ID_WIDTH-1:0] accepted_id [0:HIST_DEPTH-1];
    reg [DATA_WIDTH-1:0] accepted_data [0:HIST_DEPTH-1];
    reg accepted_valid [0:HIST_DEPTH-1];
    reg [$clog2(HIST_DEPTH)-1:0] accepted_ptr;

    reg [ID_WIDTH-1:0] canceled_history [0:HIST_DEPTH-1];
    reg canceled_history_valid [0:HIST_DEPTH-1];
    reg [$clog2(HIST_DEPTH)-1:0] canceled_ptr;

    integer history_index;

    always @(posedge clk) begin
        if (!rst_n) begin
            accepted_ptr <= '0;
            canceled_ptr <= '0;
            for (history_index = 0; history_index < HIST_DEPTH;
                 history_index = history_index + 1) begin
                accepted_id[history_index] <= '0;
                accepted_data[history_index] <= '0;
                accepted_valid[history_index] <= 1'b0;
                canceled_history[history_index] <= '0;
                canceled_history_valid[history_index] <= 1'b0;
            end
        end else begin
            if (accept_valid) begin
                accepted_id[accepted_ptr] <= accept_id;
                accepted_data[accepted_ptr] <= pending_sample_data;
                accepted_valid[accepted_ptr] <= 1'b1;
                accepted_ptr <= accepted_ptr + 1'b1;
            end

            if (canceled_valid) begin
                canceled_history[canceled_ptr] <= canceled_id;
                canceled_history_valid[canceled_ptr] <= 1'b1;
                canceled_ptr <= canceled_ptr + 1'b1;
            end
        end
    end

    reg result_known;
    reg result_matches_accepted_payload;
    reg result_token_was_canceled;
    always @* begin
        result_known = 1'b0;
        result_matches_accepted_payload = 1'b0;
        result_token_was_canceled = 1'b0;
        for (history_index = 0; history_index < HIST_DEPTH;
             history_index = history_index + 1) begin
            if (accepted_valid[history_index] &&
                (accepted_id[history_index] == result_id)) begin
                result_known = 1'b1;
                if (accepted_data[history_index] == result_data)
                    result_matches_accepted_payload = 1'b1;
            end
            if (canceled_history_valid[history_index] &&
                (canceled_history[history_index] == result_id))
                result_token_was_canceled = 1'b1;
        end
    end

    always @(posedge clk) begin
        if (rst_n) begin
            assert (occupied_count <= SLOT_COUNT);
            assert (!capacity_full || !sample_ready);

            if (result_valid) begin
                assert (result_known);
                assert (result_matches_accepted_payload);
                assert (!result_token_was_canceled);
            end

            if (result_valid && $past(result_valid) && !result_ready) begin
                assert (result_data == $past(result_data));
                assert (result_id == $past(result_id));
            end

            if (canceled_valid) begin
                assert (!published_valid || (published_id != canceled_id));
            end
        end
    end

    cover property (rst_n && accept_valid);
    cover property (rst_n && published_valid);
    cover property (rst_n && canceled_valid);
    cover property (rst_n && completed_valid);
    cover property (rst_n && result_valid && !result_ready);

endmodule
