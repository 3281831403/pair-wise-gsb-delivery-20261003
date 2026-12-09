`timescale 1ns/1ps

// Small SECDED-protected store with a bounded correction write-back queue.
//
// Normal read latency is one clock after an accepted request.  A clean read
// returns OK.  A single-bit error returns the corrected payload plus raw data,
// correction mask, syndrome and error position, and queues one background
// repair.  A double-bit error returns UNCORRECTABLE and never queues a write.
//
// Host writes always own the one storage write port.  A same-address write at
// a queued correction retires that entry as SKIPPED (full write) or MERGED
// (partial write); the stale correction can never overwrite the host commit.
// A same-cycle read/write to one address is write-first, returns the exact
// committed word, reports OK with collision=1, and leaves no correction flag.
//
// Storage keeps one codeword per location.  No data-width shadow RAM or
// duplicated correction array is instantiated.
module secded_store #(
    parameter integer DATA_WIDTH = 8,
    parameter integer ADDR_WIDTH = 4,
    parameter integer WB_DEPTH   = 4
) (
    clk_i,
    rst_i,

    rd_req_valid_i,
    rd_req_ready_o,
    rd_addr_i,
    rd_rsp_valid_o,
    rd_rsp_addr_o,
    rd_rsp_data_o,
    rd_rsp_raw_data_o,
    rd_rsp_status_o,
    rd_rsp_repair_mask_o,
    rd_rsp_syndrome_o,
    rd_rsp_error_pos_o,
    rd_rsp_collision_o,
    rd_rsp_write_mask_o,

    wr_req_valid_i,
    wr_req_ready_o,
    wr_addr_i,
    wr_data_i,
    wr_mask_i,
    wr_rsp_valid_o,
    wr_rsp_addr_o,
    wr_rsp_action_o,
    wr_rsp_base_status_o,

    wq_count_o,
    wq_high_water_o,
    wq_full_o,
    wq_empty_o,
    wq_head_valid_o,
    wq_head_addr_o,
    wq_head_data_o,
    wq_head_state_o,

    wb_evt_valid_o,
    wb_evt_addr_o,
    wb_evt_data_o,
    wb_evt_kind_o,
    wb_evt_write_mask_o,

    dbg_rd_fixed_code_o,
    dbg_rd_queue_data_o,
    dbg_wr_raw_data_o,
    dbg_wr_fixed_code_o,
    dbg_wr_repair_mask_o,
    dbg_wr_syndrome_o,
    dbg_wr_error_pos_o,

    dbg_mem_wr_valid_o,
    dbg_mem_wr_addr_o,
    dbg_mem_wr_code_o,
    dbg_mem_wr_source_o,

    cycle_count_o,
    perf_rd_accepted_o,
    perf_rd_stalls_o,
    perf_corrected_reads_o,
    perf_uncorrectable_reads_o,
    perf_collisions_o,
    perf_repairs_queued_o,
    perf_wr_accepted_o,
    perf_wr_merged_o,
    perf_wr_superseded_o,
    perf_wr_base_uncorrectable_o,
    perf_wb_applied_o,
    perf_wb_skipped_o,
    perf_wb_merged_o
);
    `include "secded_defs.vh"

    localparam integer HB       = secded_hamming_bits(DATA_WIDTH);
    localparam integer HAMM_W   = DATA_WIDTH + HB;
    localparam integer CODE_W   = HAMM_W + 1;
    localparam integer POS_W    = (CODE_W <= 1) ? 1 : $clog2(CODE_W);
    localparam integer QCNT_W   = (WB_DEPTH < 2) ? 1 : $clog2(WB_DEPTH + 1);
    localparam integer MEM_WORD = (1 << ADDR_WIDTH);

    localparam [1:0] RD_OK            = 2'd0;
    localparam [1:0] RD_CORRECTED     = 2'd1;
    localparam [1:0] RD_UNCORRECTABLE = 2'd2;

    localparam [1:0] WR_DIRECT    = 2'd0;
    localparam [1:0] WR_SUPERSEDED = 2'd1;
    localparam [1:0] WR_MERGED    = 2'd2;

    localparam [1:0] BASE_CLEAN    = 2'd0;
    localparam [1:0] BASE_CORRECTED = 2'd1;
    localparam [1:0] BASE_DED      = 2'd2;

    localparam [1:0] Q_PENDING  = 2'd0;

    localparam [1:0] WB_APPLIED = 2'd0;
    localparam [1:0] WB_SKIPPED = 2'd1;
    localparam [1:0] WB_MERGED  = 2'd2;

    localparam [1:0] SRC_USER = 2'd0;
    localparam [1:0] SRC_WB   = 2'd1;

    input  wire                    clk_i;
    input  wire                    rst_i;

    input  wire                    rd_req_valid_i;
    output wire                    rd_req_ready_o;
    input  wire [ADDR_WIDTH-1:0]   rd_addr_i;
    output reg                     rd_rsp_valid_o;
    output reg  [ADDR_WIDTH-1:0]   rd_rsp_addr_o;
    output reg  [DATA_WIDTH-1:0]   rd_rsp_data_o;
    output reg  [DATA_WIDTH-1:0]   rd_rsp_raw_data_o;
    output reg  [1:0]              rd_rsp_status_o;
    output reg  [DATA_WIDTH-1:0]   rd_rsp_repair_mask_o;
    output reg  [HB-1:0]           rd_rsp_syndrome_o;
    output reg  [POS_W-1:0]        rd_rsp_error_pos_o;
    output reg                     rd_rsp_collision_o;
    output reg  [DATA_WIDTH-1:0]   rd_rsp_write_mask_o;

    input  wire                    wr_req_valid_i;
    output wire                    wr_req_ready_o;
    input  wire [ADDR_WIDTH-1:0]   wr_addr_i;
    input  wire [DATA_WIDTH-1:0]   wr_data_i;
    input  wire [DATA_WIDTH-1:0]   wr_mask_i;
    output reg                     wr_rsp_valid_o;
    output reg  [ADDR_WIDTH-1:0]   wr_rsp_addr_o;
    output reg  [1:0]              wr_rsp_action_o;
    output reg  [1:0]              wr_rsp_base_status_o;

    output wire [QCNT_W-1:0]       wq_count_o;
    output wire [QCNT_W-1:0]       wq_high_water_o;
    output wire                    wq_full_o;
    output wire                    wq_empty_o;
    output wire                    wq_head_valid_o;
    output wire [ADDR_WIDTH-1:0]   wq_head_addr_o;
    output wire [DATA_WIDTH-1:0]   wq_head_data_o;
    output wire [1:0]              wq_head_state_o;

    output wire                    wb_evt_valid_o;
    output wire [ADDR_WIDTH-1:0]   wb_evt_addr_o;
    output wire [DATA_WIDTH-1:0]   wb_evt_data_o;
    output wire [1:0]              wb_evt_kind_o;
    output wire [DATA_WIDTH-1:0]   wb_evt_write_mask_o;

    output wire [CODE_W-1:0]       dbg_rd_fixed_code_o;
    output wire [DATA_WIDTH-1:0]   dbg_rd_queue_data_o;
    output wire [DATA_WIDTH-1:0]   dbg_wr_raw_data_o;
    output wire [CODE_W-1:0]       dbg_wr_fixed_code_o;
    output wire [DATA_WIDTH-1:0]   dbg_wr_repair_mask_o;
    output wire [HB-1:0]           dbg_wr_syndrome_o;
    output wire [POS_W-1:0]         dbg_wr_error_pos_o;

    output reg                     dbg_mem_wr_valid_o;
    output reg  [ADDR_WIDTH-1:0]   dbg_mem_wr_addr_o;
    output reg  [CODE_W-1:0]       dbg_mem_wr_code_o;
    output reg  [1:0]              dbg_mem_wr_source_o;

    output reg  [31:0]             cycle_count_o;
    output reg  [31:0]             perf_rd_accepted_o;
    output reg  [31:0]             perf_rd_stalls_o;
    output reg  [31:0]             perf_corrected_reads_o;
    output reg  [31:0]             perf_uncorrectable_reads_o;
    output reg  [31:0]             perf_collisions_o;
    output reg  [31:0]             perf_repairs_queued_o;
    output reg  [31:0]             perf_wr_accepted_o;
    output reg  [31:0]             perf_wr_merged_o;
    output reg  [31:0]             perf_wr_superseded_o;
    output reg  [31:0]             perf_wr_base_uncorrectable_o;
    output reg  [31:0]             perf_wb_applied_o;
    output reg  [31:0]             perf_wb_skipped_o;
    output reg  [31:0]             perf_wb_merged_o;

    reg [CODE_W-1:0] storage_mem [0:MEM_WORD-1];

    // ------------------------------------------------------------------ decode
    wire [CODE_W-1:0] rd_code = storage_mem[rd_addr_i];
    wire [CODE_W-1:0] wr_code = storage_mem[wr_addr_i];

    wire [DATA_WIDTH-1:0] rd_dec_data;
    wire [DATA_WIDTH-1:0] rd_raw_data;
    wire [CODE_W-1:0]     rd_fixed_code;
    wire [DATA_WIDTH-1:0] rd_correction_mask;
    wire [HB-1:0]          rd_syndrome;
    wire [POS_W-1:0]       rd_error_pos;
    wire                   rd_single;
    wire                   rd_double;

    secded_decoder #(
        .DATA_WIDTH(DATA_WIDTH)
    ) rd_decoder (
        .code_i           (rd_code),
        .data_o           (rd_dec_data),
        .raw_data_o       (rd_raw_data),
        .corrected_code_o (rd_fixed_code),
        .correction_mask_o(rd_correction_mask),
        .syndrome_o       (rd_syndrome),
        .error_pos_o      (rd_error_pos),
        .single_err_o     (rd_single),
        .double_err_o     (rd_double)
    );

    wire [DATA_WIDTH-1:0] wr_raw_data;
    wire [DATA_WIDTH-1:0] wr_dec_data;
    wire [CODE_W-1:0]     wr_fixed_code;
    wire [DATA_WIDTH-1:0] wr_correction_mask;
    wire [HB-1:0]          wr_syndrome;
    wire [POS_W-1:0]       wr_error_pos;
    wire                   wr_single;
    wire                   wr_double;

    secded_decoder #(
        .DATA_WIDTH(DATA_WIDTH)
    ) wr_decoder (
        .code_i           (wr_code),
        .data_o           (wr_dec_data),
        .raw_data_o       (wr_raw_data),
        .corrected_code_o (wr_fixed_code),
        .correction_mask_o(wr_correction_mask),
        .syndrome_o       (wr_syndrome),
        .error_pos_o      (wr_error_pos),
        .single_err_o     (wr_single),
        .double_err_o     (wr_double)
    );

    // ------------------------------------------------------------- access rules
    wire [DATA_WIDTH-1:0] MASK_ZERO = {DATA_WIDTH{1'b0}};
    wire [DATA_WIDTH-1:0] MASK_ONES = {DATA_WIDTH{1'b1}};

    wire wr_effective = wr_req_valid_i && (wr_mask_i != MASK_ZERO);
    wire wr_full      = (wr_mask_i == MASK_ONES);
    wire wr_partial   = wr_effective && !wr_full;

    wire rd_wr_same_addr = rd_req_valid_i && wr_effective &&
                           (rd_addr_i == wr_addr_i);

    wire q_rd_hit;
    wire [DATA_WIDTH-1:0] q_rd_data;
    wire q_wr_hit;
    wire [DATA_WIDTH-1:0] q_wr_data;

    assign rd_req_ready_o = !wq_full_o || q_rd_hit || !rd_single ||
                            rd_wr_same_addr;
    assign wr_req_ready_o = 1'b1;

    wire rd_accept    = rd_req_valid_i && rd_req_ready_o;
    wire rd_collision = rd_accept && rd_wr_same_addr;
    wire q_push       = rd_accept && !rd_collision && rd_single && !q_rd_hit;

    // A pending head keeps the storage port until no host write is active.  A
    // retired head needs no storage write and can drain immediately.
    wire q_pop = wq_head_valid_o &&
                 ((wq_head_state_o != Q_PENDING) ||
                  !wr_effective ||
                  (wq_head_addr_o == wr_addr_i));

    // ----------------------------------------------------------- write assembly
    // Partial-write base: newest host commit in the queue, otherwise the
    // corrected payload decoded from the single stored codeword.
    wire [DATA_WIDTH-1:0] write_base = q_wr_hit ? q_wr_data : wr_dec_data;
    wire [DATA_WIDTH-1:0] write_committed;

    genvar bit_index;
    generate
        for (bit_index = 0; bit_index < DATA_WIDTH;
             bit_index = bit_index + 1) begin : write_merge_bits
            assign write_committed[bit_index] =
                wr_mask_i[bit_index] ? wr_data_i[bit_index] :
                                       write_base[bit_index];
        end
    endgenerate

    wire [DATA_WIDTH-1:0] encoder_data =
        wr_effective ? write_committed : wq_head_data_o;
    wire [CODE_W-1:0] encoder_code;

    secded_encoder #(
        .DATA_WIDTH(DATA_WIDTH)
    ) write_encoder (
        .data_i(encoder_data),
        .code_o(encoder_code)
    );

    reg [1:0] wr_action_comb;
    reg [1:0] wr_base_status_comb;
    always @(*) begin
        wr_action_comb     = WR_DIRECT;
        wr_base_status_comb = BASE_CLEAN;
        if (wr_effective) begin
            if (wr_partial) begin
                wr_action_comb = WR_MERGED;
                if (q_wr_hit)
                    wr_base_status_comb = BASE_CORRECTED;
                else if (wr_double)
                    wr_base_status_comb = BASE_DED;
                else if (wr_single)
                    wr_base_status_comb = BASE_CORRECTED;
                else
                    wr_base_status_comb = BASE_CLEAN;
            end else begin
                wr_action_comb = q_wr_hit ? WR_SUPERSEDED : WR_DIRECT;
                wr_base_status_comb = BASE_CLEAN;
            end
        end
    end

    // ------------------------------------------------------------- write port
    wire wb_fire = wq_head_valid_o && (wq_head_state_o == Q_PENDING) &&
                   !wr_effective;

    always @(posedge clk_i) begin
        if (wr_effective) begin
            storage_mem[wr_addr_i] <= encoder_code;
        end else if (wb_fire) begin
            storage_mem[wq_head_addr_o] <= encoder_code;
        end
    end

    // --------------------------------------------------------------- queue
    secded_writeback_queue #(
        .DATA_WIDTH(DATA_WIDTH),
        .ADDR_WIDTH(ADDR_WIDTH),
        .WB_DEPTH  (WB_DEPTH)
    ) writeback_queue (
        .clk_i             (clk_i),
        .rst_i             (rst_i),
        .push_i            (q_push),
        .push_addr_i       (rd_addr_i),
        .push_data_i       (rd_dec_data),
        .mark_i            (wr_effective),
        .mark_addr_i       (wr_addr_i),
        .mark_data_i       (write_committed),
        .mark_mask_i       (wr_mask_i),
        .mark_partial_i    (wr_partial),
        .pop_i             (q_pop),
        .full_o            (wq_full_o),
        .empty_o           (wq_empty_o),
        .count_o           (wq_count_o),
        .high_water_o      (wq_high_water_o),
        .head_valid_o      (wq_head_valid_o),
        .head_addr_o       (wq_head_addr_o),
        .head_data_o       (wq_head_data_o),
        .head_state_o      (wq_head_state_o),
        .lookup_rd_addr_i  (rd_addr_i),
        .lookup_rd_hit_o   (q_rd_hit),
        .lookup_rd_data_o  (q_rd_data),
        .lookup_wr_addr_i  (wr_addr_i),
        .lookup_wr_hit_o   (q_wr_hit),
        .lookup_wr_data_o  (q_wr_data),
        .evt_valid_o       (wb_evt_valid_o),
        .evt_addr_o        (wb_evt_addr_o),
        .evt_data_o        (wb_evt_data_o),
        .evt_kind_o        (wb_evt_kind_o),
        .evt_mask_o        (wb_evt_write_mask_o)
    );

    // ------------------------------------------------------------ response regs
    always @(posedge clk_i) begin
        if (rst_i) begin
            rd_rsp_valid_o        <= 1'b0;
            rd_rsp_addr_o         <= {ADDR_WIDTH{1'b0}};
            rd_rsp_data_o         <= {DATA_WIDTH{1'b0}};
            rd_rsp_raw_data_o     <= {DATA_WIDTH{1'b0}};
            rd_rsp_status_o       <= RD_OK;
            rd_rsp_repair_mask_o  <= {DATA_WIDTH{1'b0}};
            rd_rsp_syndrome_o     <= {HB{1'b0}};
            rd_rsp_error_pos_o    <= {POS_W{1'b0}};
            rd_rsp_collision_o    <= 1'b0;
            rd_rsp_write_mask_o   <= {DATA_WIDTH{1'b0}};

            wr_rsp_valid_o        <= 1'b0;
            wr_rsp_addr_o         <= {ADDR_WIDTH{1'b0}};
            wr_rsp_action_o       <= WR_DIRECT;
            wr_rsp_base_status_o  <= BASE_CLEAN;

            dbg_mem_wr_valid_o    <= 1'b0;
            dbg_mem_wr_addr_o     <= {ADDR_WIDTH{1'b0}};
            dbg_mem_wr_code_o     <= {CODE_W{1'b0}};
            dbg_mem_wr_source_o   <= SRC_USER;

            cycle_count_o         <= 32'd0;
            perf_rd_accepted_o    <= 32'd0;
            perf_rd_stalls_o      <= 32'd0;
            perf_corrected_reads_o<= 32'd0;
            perf_uncorrectable_reads_o <= 32'd0;
            perf_collisions_o     <= 32'd0;
            perf_repairs_queued_o <= 32'd0;
            perf_wr_accepted_o    <= 32'd0;
            perf_wr_merged_o      <= 32'd0;
            perf_wr_superseded_o  <= 32'd0;
            perf_wr_base_uncorrectable_o <= 32'd0;
            perf_wb_applied_o     <= 32'd0;
            perf_wb_skipped_o     <= 32'd0;
            perf_wb_merged_o      <= 32'd0;
        end else begin
            cycle_count_o       <= cycle_count_o + 32'd1;
            rd_rsp_valid_o      <= 1'b0;
            wr_rsp_valid_o      <= wr_req_valid_i;
            wr_rsp_addr_o       <= wr_addr_i;
            wr_rsp_action_o     <= wr_action_comb;
            wr_rsp_base_status_o<= wr_base_status_comb;
            dbg_mem_wr_valid_o  <= 1'b0;

            // Read response: fixed one-cycle latency from an accepted request.
            if (rd_accept) begin
                rd_rsp_valid_o       <= 1'b1;
                rd_rsp_addr_o        <= rd_addr_i;
                rd_rsp_collision_o   <= rd_collision;
                rd_rsp_write_mask_o  <= rd_collision ? wr_mask_i :
                                                        {DATA_WIDTH{1'b0}};

                if (rd_collision) begin
                    // Write-first: the read observes exactly the word the host
                    // committed this cycle and carries no stale ECC status.
                    rd_rsp_data_o        <= write_committed;
                    rd_rsp_raw_data_o    <= write_committed;
                    rd_rsp_status_o      <= RD_OK;
                    rd_rsp_repair_mask_o <= {DATA_WIDTH{1'b0}};
                    rd_rsp_syndrome_o    <= {HB{1'b0}};
                    rd_rsp_error_pos_o   <= {POS_W{1'b0}};
                end else begin
                    rd_rsp_data_o        <= rd_dec_data;
                    rd_rsp_raw_data_o    <= rd_raw_data;
                    rd_rsp_status_o      <= rd_single ? RD_CORRECTED :
                                            rd_double ? RD_UNCORRECTABLE :
                                                        RD_OK;
                    rd_rsp_repair_mask_o <= rd_correction_mask;
                    rd_rsp_syndrome_o    <= rd_syndrome;
                    rd_rsp_error_pos_o   <= rd_error_pos;
                end
            end else begin
                // Do not leave any stale provenance behind on an idle cycle.
                rd_rsp_addr_o        <= {ADDR_WIDTH{1'b0}};
                rd_rsp_data_o        <= {DATA_WIDTH{1'b0}};
                rd_rsp_raw_data_o    <= {DATA_WIDTH{1'b0}};
                rd_rsp_status_o      <= RD_OK;
                rd_rsp_repair_mask_o <= {DATA_WIDTH{1'b0}};
                rd_rsp_syndrome_o    <= {HB{1'b0}};
                rd_rsp_error_pos_o   <= {POS_W{1'b0}};
                rd_rsp_collision_o   <= 1'b0;
                rd_rsp_write_mask_o  <= {DATA_WIDTH{1'b0}};
            end

            if (rd_req_valid_i && !rd_req_ready_o)
                perf_rd_stalls_o <= perf_rd_stalls_o + 32'd1;

            if (rd_accept) begin
                perf_rd_accepted_o <= perf_rd_accepted_o + 32'd1;
                if (rd_collision)
                    perf_collisions_o <= perf_collisions_o + 32'd1;
                else if (rd_single)
                    perf_corrected_reads_o <= perf_corrected_reads_o + 32'd1;
                else if (rd_double)
                    perf_uncorrectable_reads_o <=
                        perf_uncorrectable_reads_o + 32'd1;
            end

            if (q_push) begin
                perf_repairs_queued_o <= perf_repairs_queued_o + 32'd1;
            end

            if (wr_effective) begin
                perf_wr_accepted_o <= perf_wr_accepted_o + 32'd1;
                if (wr_partial)
                    perf_wr_merged_o <= perf_wr_merged_o + 32'd1;
                if (q_wr_hit && !wr_partial)
                    perf_wr_superseded_o <= perf_wr_superseded_o + 32'd1;
                if (wr_partial && !q_wr_hit && wr_double)
                    perf_wr_base_uncorrectable_o <=
                        perf_wr_base_uncorrectable_o + 32'd1;
            end

            // Event counters observe the pulse registered on the previous edge.
            if (wb_evt_valid_o) begin
                case (wb_evt_kind_o)
                    WB_APPLIED: perf_wb_applied_o <=
                        perf_wb_applied_o + 32'd1;
                    WB_SKIPPED: perf_wb_skipped_o <=
                        perf_wb_skipped_o + 32'd1;
                    WB_MERGED:  perf_wb_merged_o <=
                        perf_wb_merged_o + 32'd1;
                    default: begin
                    end
                endcase
            end

            if (wr_effective) begin
                dbg_mem_wr_valid_o <= 1'b1;
                dbg_mem_wr_addr_o  <= wr_addr_i;
                dbg_mem_wr_code_o  <= encoder_code;
                dbg_mem_wr_source_o<= SRC_USER;
            end else if (wb_fire) begin
                dbg_mem_wr_valid_o <= 1'b1;
                dbg_mem_wr_addr_o  <= wq_head_addr_o;
                dbg_mem_wr_code_o  <= encoder_code;
                dbg_mem_wr_source_o<= SRC_WB;
            end
        end
    end

    // Decode provenance exposed for waveform-based state inspection.
    assign dbg_rd_fixed_code_o   = rd_fixed_code;
    assign dbg_rd_queue_data_o    = q_rd_data;
    assign dbg_wr_raw_data_o      = wr_raw_data;
    assign dbg_wr_fixed_code_o    = wr_fixed_code;
    assign dbg_wr_repair_mask_o   = wr_correction_mask;
    assign dbg_wr_syndrome_o      = wr_syndrome;
    assign dbg_wr_error_pos_o     = wr_error_pos;
endmodule
