`timescale 1ns/1ps

// Bounded queue of corrected payloads awaiting background write-back.
//
// q_state == PENDING means the stored correction still owns a future storage
// write.  A same-address host write retires the entry to SKIPPED (full write)
// or MERGED (partial write), updating q_data/q_mask to the exact word and
// lane mask committed by the host.  Retired entries emit a terminal event when
// they reach the head; they never write an old corrected value to storage.
module secded_writeback_queue #(
    parameter integer DATA_WIDTH = 8,
    parameter integer ADDR_WIDTH = 4,
    parameter integer WB_DEPTH   = 4
) (
    clk_i,
    rst_i,

    push_i,
    push_addr_i,
    push_data_i,

    mark_i,
    mark_addr_i,
    mark_data_i,
    mark_mask_i,
    mark_partial_i,

    pop_i,

    full_o,
    empty_o,
    count_o,
    high_water_o,

    head_valid_o,
    head_addr_o,
    head_data_o,
    head_state_o,

    lookup_rd_addr_i,
    lookup_rd_hit_o,
    lookup_rd_data_o,

    lookup_wr_addr_i,
    lookup_wr_hit_o,
    lookup_wr_data_o,

    evt_valid_o,
    evt_addr_o,
    evt_data_o,
    evt_kind_o,
    evt_mask_o
);
    localparam integer COUNT_W = (WB_DEPTH < 2) ? 1 : $clog2(WB_DEPTH + 1);
    localparam integer PTR_W   = (WB_DEPTH <= 1) ? 1 : $clog2(WB_DEPTH);
    localparam [1:0] Q_PENDING = 2'd0;
    localparam [1:0] Q_SKIPPED = 2'd1;
    localparam [1:0] Q_MERGED  = 2'd2;
    localparam [PTR_W-1:0] PTR_LAST = WB_DEPTH - 1;
    localparam [COUNT_W-1:0] COUNT_ONE = {{(COUNT_W-1){1'b0}}, 1'b1};
    localparam [COUNT_W-1:0] DEPTH_VALUE = WB_DEPTH;

    input  wire                  clk_i;
    input  wire                  rst_i;

    input  wire                  push_i;
    input  wire [ADDR_WIDTH-1:0] push_addr_i;
    input  wire [DATA_WIDTH-1:0] push_data_i;

    input  wire                  mark_i;
    input  wire [ADDR_WIDTH-1:0] mark_addr_i;
    input  wire [DATA_WIDTH-1:0] mark_data_i;
    input  wire [DATA_WIDTH-1:0] mark_mask_i;
    input  wire                  mark_partial_i;

    input  wire                  pop_i;

    output wire                  full_o;
    output wire                  empty_o;
    output wire [COUNT_W-1:0]    count_o;
    output wire [COUNT_W-1:0]    high_water_o;

    output wire                  head_valid_o;
    output wire [ADDR_WIDTH-1:0] head_addr_o;
    output wire [DATA_WIDTH-1:0] head_data_o;
    output wire [1:0]            head_state_o;

    input  wire [ADDR_WIDTH-1:0] lookup_rd_addr_i;
    output reg                   lookup_rd_hit_o;
    output reg  [DATA_WIDTH-1:0] lookup_rd_data_o;

    input  wire [ADDR_WIDTH-1:0] lookup_wr_addr_i;
    output reg                   lookup_wr_hit_o;
    output reg  [DATA_WIDTH-1:0] lookup_wr_data_o;

    output reg                   evt_valid_o;
    output reg  [ADDR_WIDTH-1:0] evt_addr_o;
    output reg  [DATA_WIDTH-1:0] evt_data_o;
    output reg  [1:0]            evt_kind_o;
    output reg  [DATA_WIDTH-1:0] evt_mask_o;

    reg [ADDR_WIDTH-1:0] q_addr  [0:WB_DEPTH-1];
    reg [DATA_WIDTH-1:0] q_data  [0:WB_DEPTH-1];
    reg [DATA_WIDTH-1:0] q_mask  [0:WB_DEPTH-1];
    reg [1:0]            q_state [0:WB_DEPTH-1];
    reg                  q_valid [0:WB_DEPTH-1];

    reg [COUNT_W-1:0] count;
    reg [COUNT_W-1:0] high_water;
    reg [PTR_W-1:0]   head_ptr;
    reg [PTR_W-1:0]   tail_ptr;

    wire [PTR_W-1:0] head_idx = head_ptr;
    wire [PTR_W-1:0] tail_idx = tail_ptr;

    wire pop_fire  = pop_i && (count != {COUNT_W{1'b0}}) &&
                     q_valid[head_idx];
    wire push_fire = push_i && (count < DEPTH_VALUE);
    wire [COUNT_W-1:0] next_count =
        count
        + (push_fire ? COUNT_ONE : {COUNT_W{1'b0}})
        - (pop_fire  ? COUNT_ONE : {COUNT_W{1'b0}});

    always @(*) begin : queue_lookup
        integer lookup_index;
        lookup_rd_hit_o  = 1'b0;
        lookup_rd_data_o = {DATA_WIDTH{1'b0}};
        lookup_wr_hit_o  = 1'b0;
        lookup_wr_data_o = {DATA_WIDTH{1'b0}};

        for (lookup_index = 0; lookup_index < WB_DEPTH;
             lookup_index = lookup_index + 1) begin
            if (q_valid[lookup_index] &&
                (q_addr[lookup_index] == lookup_rd_addr_i)) begin
                lookup_rd_hit_o  = 1'b1;
                lookup_rd_data_o = q_data[lookup_index];
            end
            if (q_valid[lookup_index] &&
                (q_addr[lookup_index] == lookup_wr_addr_i)) begin
                lookup_wr_hit_o  = 1'b1;
                lookup_wr_data_o = q_data[lookup_index];
            end
        end
    end

    always @(posedge clk_i) begin : queue_sequential
        integer entry_index;

        evt_valid_o <= 1'b0;
        evt_addr_o  <= {ADDR_WIDTH{1'b0}};
        evt_data_o  <= {DATA_WIDTH{1'b0}};
        evt_kind_o  <= Q_PENDING;
        evt_mask_o  <= {DATA_WIDTH{1'b0}};

        if (rst_i) begin
            count      <= {COUNT_W{1'b0}};
            high_water <= {COUNT_W{1'b0}};
            head_ptr   <= {PTR_W{1'b0}};
            tail_ptr   <= {PTR_W{1'b0}};
            for (entry_index = 0; entry_index < WB_DEPTH;
                 entry_index = entry_index + 1) begin
                q_valid[entry_index] <= 1'b0;
                q_state[entry_index] <= Q_PENDING;
                q_addr[entry_index]  <= {ADDR_WIDTH{1'b0}};
                q_data[entry_index]  <= {DATA_WIDTH{1'b0}};
                q_mask[entry_index]  <= {DATA_WIDTH{1'b0}};
            end
        end else begin
            if (next_count > high_water) begin
                high_water <= next_count;
            end

            // The latest host commit wins.  A full write reports SKIPPED even
            // if an earlier partial write had produced a MERGED entry.
            if (mark_i) begin
                for (entry_index = 0; entry_index < WB_DEPTH;
                     entry_index = entry_index + 1) begin
                    if (q_valid[entry_index] &&
                        (q_addr[entry_index] == mark_addr_i)) begin
                        q_data[entry_index]  <= mark_data_i;
                        q_mask[entry_index]  <= mark_mask_i;
                        q_state[entry_index] <= mark_partial_i ?
                                                Q_MERGED : Q_SKIPPED;
                    end
                end
            end

            if (push_fire) begin
                q_valid[tail_idx] <= 1'b1;
                q_addr[tail_idx]  <= push_addr_i;
                q_data[tail_idx]  <= push_data_i;
                q_mask[tail_idx]  <= {DATA_WIDTH{1'b0}};
                q_state[tail_idx] <= Q_PENDING;
                tail_ptr <= (tail_ptr == PTR_LAST) ?
                            {PTR_W{1'b0}} : (tail_ptr + 1'b1);
            end

            if (pop_fire) begin
                evt_valid_o <= 1'b1;
                evt_addr_o  <= q_addr[head_idx];

                if (mark_i && (q_addr[head_idx] == mark_addr_i)) begin
                    evt_kind_o <= mark_partial_i ? Q_MERGED : Q_SKIPPED;
                    evt_data_o <= mark_data_i;
                    evt_mask_o <= mark_mask_i;
                end else begin
                    evt_kind_o <= q_state[head_idx];
                    evt_data_o <= q_data[head_idx];
                    evt_mask_o <= q_mask[head_idx];
                end

                q_valid[head_idx] <= 1'b0;
                head_ptr <= (head_ptr == PTR_LAST) ?
                            {PTR_W{1'b0}} : (head_ptr + 1'b1);
            end

            count <= next_count;
        end
    end

    assign full_o         = (count == DEPTH_VALUE);
    assign empty_o        = (count == {COUNT_W{1'b0}});
    assign count_o        = count;
    assign high_water_o   = high_water;
    assign head_valid_o   = (count != {COUNT_W{1'b0}}) && q_valid[head_idx];
    assign head_addr_o    = q_addr[head_idx];
    assign head_data_o    = q_data[head_idx];
    assign head_state_o   = q_state[head_idx];
endmodule
