// Tagged quality-licensed sampling channel.
//
// Each accepted sample receives a channel-owned token. A quality grant or
// cancellation is matched against the token currently owned by a WAIT slot.
// Approved samples enter a bounded FIFO of published results. The queue head is
// held until result_ready, so a later approval can never replace an unread
// published result.

module quality_sample_channel #(
    parameter integer DATA_WIDTH  = 32,
    parameter integer ID_WIDTH     = 8,
    parameter integer SLOT_COUNT   = 2
) (
    input  wire                   clk,
    input  wire                   rst_n,

    // New sample input. sample_id is a registered acceptance token.
    input  wire                   sample_valid,
    output wire                   sample_ready,
    input  wire [DATA_WIDTH-1:0]  sample_data,
    output reg                    accept_valid,
    output reg  [ID_WIDTH-1:0]    accept_id,

    // Quality comparison license/verdict for one accepted token.
    input  wire                   grant_valid,
    input  wire [ID_WIDTH-1:0]    grant_id,
    input  wire                   grant_ok,

    // Withdrawal of a still-pending sample.
    input  wire                   cancel_valid,
    input  wire [ID_WIDTH-1:0]    cancel_id,

    // Stable published-result queue head.
    output wire                   result_valid,
    input  wire                   result_ready,
    output reg  [DATA_WIDTH-1:0]  result_data,
    output reg  [ID_WIDTH-1:0]    result_id,

    // Independent one-cycle terminal/transition observations.
    output reg                    published_valid,
    output reg  [ID_WIDTH-1:0]     published_id,
    output reg                    completed_valid,
    output reg  [ID_WIDTH-1:0]     completed_id,
    output reg                    canceled_valid,
    output reg  [ID_WIDTH-1:0]     canceled_id,
    output reg                    rejected_valid,
    output reg  [ID_WIDTH-1:0]     rejected_id,

    output wire [$clog2(SLOT_COUNT+1)-1:0] occupied_count,
    output wire                   capacity_full
);

    localparam [1:0] STATE_EMPTY = 2'd0;
    localparam [1:0] STATE_WAIT  = 2'd1;
    localparam [1:0] STATE_READY = 2'd2;

    localparam integer PTR_WIDTH = (SLOT_COUNT <= 1) ? 1 : $clog2(SLOT_COUNT);
    localparam integer COUNT_WIDTH = $clog2(SLOT_COUNT + 1);

    reg [DATA_WIDTH-1:0] payload [0:SLOT_COUNT-1];
    reg [ID_WIDTH-1:0]   slot_id  [0:SLOT_COUNT-1];
    reg [1:0]            state    [0:SLOT_COUNT-1];

    reg [ID_WIDTH-1:0] next_token;

    // Circular queue storing slot indices in publication order.
    reg [PTR_WIDTH-1:0] queue_slot [0:SLOT_COUNT-1];
    reg [PTR_WIDTH-1:0] queue_head;
    reg [PTR_WIDTH-1:0] queue_tail;
    reg [COUNT_WIDTH-1:0] queue_count;

    integer occupied_integer;
    integer slot_index;
    integer alloc_slot;
    integer cancel_slot;
    integer grant_slot_raw;

    function integer first_empty_slot;
        integer index;
        begin
            first_empty_slot = -1;
            for (index = 0; index < SLOT_COUNT; index = index + 1) begin
                if ((state[index] == STATE_EMPTY) && (first_empty_slot == -1))
                    first_empty_slot = index;
            end
        end
    endfunction

    function integer find_waiting_slot;
        input [ID_WIDTH-1:0] token;
        integer index;
        begin
            find_waiting_slot = -1;
            for (index = 0; index < SLOT_COUNT; index = index + 1) begin
                if ((state[index] == STATE_WAIT) && (slot_id[index] == token) &&
                    (find_waiting_slot == -1))
                    find_waiting_slot = index;
            end
        end
    endfunction

    wire cancel_hit = cancel_valid && (cancel_slot >= 0);

    // Cancellation has atomic priority when both controls name the same pending
    // token in the same cycle. The stale grant must not revive that slot.
    wire grant_suppressed_by_cancel =
        cancel_hit && (cancel_slot == grant_slot_raw);
    wire grant_hit =
        grant_valid && (grant_slot_raw >= 0) && !grant_suppressed_by_cancel;
    wire grant_pass_hit = grant_hit && grant_ok;
    wire grant_reject_hit = grant_hit && !grant_ok;

    wire sample_fire = sample_valid && sample_ready;
    wire result_fire = result_valid && result_ready;
    wire [PTR_WIDTH-1:0] head_slot;

    assign head_slot = queue_slot[queue_head];

    assign sample_ready = (alloc_slot >= 0);
    assign result_valid = (queue_count != {COUNT_WIDTH{1'b0}});
    assign capacity_full = !sample_ready;

    always @* begin
        occupied_integer = 0;
        alloc_slot = first_empty_slot();
        cancel_slot = find_waiting_slot(cancel_id);
        grant_slot_raw = find_waiting_slot(grant_id);
        for (slot_index = 0; slot_index < SLOT_COUNT; slot_index = slot_index + 1) begin
            if (state[slot_index] != STATE_EMPTY)
                occupied_integer = occupied_integer + 1;
        end
    end

    assign occupied_count = occupied_integer[COUNT_WIDTH-1:0];

    always @* begin
        if (result_valid) begin
            result_data = payload[head_slot];
            result_id   = slot_id[head_slot];
        end else begin
            result_data = {DATA_WIDTH{1'b0}};
            result_id   = {ID_WIDTH{1'b0}};
        end
    end

    function [PTR_WIDTH-1:0] next_queue_pointer;
        input [PTR_WIDTH-1:0] pointer;
        begin
            if (pointer == SLOT_COUNT[PTR_WIDTH-1:0] - 1'b1)
                next_queue_pointer = {PTR_WIDTH{1'b0}};
            else
                next_queue_pointer = pointer + 1'b1;
        end
    endfunction

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            for (slot_index = 0; slot_index < SLOT_COUNT; slot_index = slot_index + 1) begin
                state[slot_index]      <= STATE_EMPTY;
                payload[slot_index]    <= {DATA_WIDTH{1'b0}};
                slot_id[slot_index]     <= {ID_WIDTH{1'b0}};
                queue_slot[slot_index] <= {PTR_WIDTH{1'b0}};
            end

            next_token    <= {{(ID_WIDTH-1){1'b0}}, 1'b1};
            queue_head    <= {PTR_WIDTH{1'b0}};
            queue_tail    <= {PTR_WIDTH{1'b0}};
            queue_count   <= {COUNT_WIDTH{1'b0}};

            accept_valid   <= 1'b0;
            accept_id      <= {ID_WIDTH{1'b0}};
            published_valid <= 1'b0;
            published_id   <= {ID_WIDTH{1'b0}};
            completed_valid <= 1'b0;
            completed_id   <= {ID_WIDTH{1'b0}};
            canceled_valid <= 1'b0;
            canceled_id    <= {ID_WIDTH{1'b0}};
            rejected_valid <= 1'b0;
            rejected_id    <= {ID_WIDTH{1'b0}};
        end else begin
            accept_valid    <= 1'b0;
            published_valid <= 1'b0;
            completed_valid <= 1'b0;
            canceled_valid  <= 1'b0;
            rejected_valid  <= 1'b0;

            if (sample_fire) begin
                state[alloc_slot]   <= STATE_WAIT;
                payload[alloc_slot] <= sample_data;
                slot_id[alloc_slot]  <= next_token;

                accept_id    <= next_token;
                accept_valid <= 1'b1;
                next_token   <= next_token + 1'b1;
            end

            if (cancel_hit) begin
                state[cancel_slot] <= STATE_EMPTY;
                canceled_id        <= slot_id[cancel_slot];
                canceled_valid     <= 1'b1;
            end

            if (grant_reject_hit) begin
                state[grant_slot_raw] <= STATE_EMPTY;
                rejected_id           <= slot_id[grant_slot_raw];
                rejected_valid        <= 1'b1;
            end

            if (grant_pass_hit) begin
                state[grant_slot_raw] <= STATE_READY;
                queue_slot[queue_tail] <= grant_slot_raw[PTR_WIDTH-1:0];
                queue_tail <= next_queue_pointer(queue_tail);
                published_id <= slot_id[grant_slot_raw];
                published_valid <= 1'b1;
            end

            if (result_fire) begin
                state[head_slot] <= STATE_EMPTY;
                completed_id    <= slot_id[head_slot];
                completed_valid <= 1'b1;
                queue_head      <= next_queue_pointer(queue_head);
            end

            case ({grant_pass_hit, result_fire})
                2'b10:   queue_count <= queue_count + 1'b1;
                2'b01:   queue_count <= queue_count - 1'b1;
                2'b11:   queue_count <= queue_count;
                default: queue_count <= queue_count;
            endcase
        end
    end

endmodule
