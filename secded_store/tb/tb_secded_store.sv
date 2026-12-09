`timescale 1ns/1ps

`ifndef SECDED_WB_DEPTH
`define SECDED_WB_DEPTH 4
`endif

module tb_secded_store;
    `include "secded_defs.vh"

    localparam integer DATA_WIDTH = 8;
    localparam integer ADDR_WIDTH = 4;
    localparam integer WB_DEPTH   = `SECDED_WB_DEPTH;
    localparam integer HB         = secded_hamming_bits(DATA_WIDTH);
    localparam integer HAMM_W     = DATA_WIDTH + HB;
    localparam integer CODE_W     = HAMM_W + 1;
    localparam integer POS_W      = (CODE_W <= 1) ? 1 : $clog2(CODE_W);
    localparam integer QCNT_W     = (WB_DEPTH < 2) ? 1 : $clog2(WB_DEPTH + 1);

    localparam [1:0] RD_OK            = 2'd0;
    localparam [1:0] RD_CORRECTED     = 2'd1;
    localparam [1:0] RD_UNCORRECTABLE = 2'd2;

    localparam [1:0] WR_DIRECT     = 2'd0;
    localparam [1:0] WR_SUPERSEDED = 2'd1;
    localparam [1:0] WR_MERGED     = 2'd2;

    localparam [1:0] BASE_CLEAN     = 2'd0;
    localparam [1:0] BASE_CORRECTED = 2'd1;
    localparam [1:0] BASE_DED       = 2'd2;

    localparam [1:0] Q_PENDING = 2'd0;
    localparam [1:0] Q_SKIPPED = 2'd1;
    localparam [1:0] Q_MERGED  = 2'd2;

    localparam [1:0] WB_APPLIED = 2'd0;
    localparam [1:0] WB_SKIPPED = 2'd1;
    localparam [1:0] WB_MERGED  = 2'd2;

    localparam [1:0] SRC_USER = 2'd0;
    localparam [1:0] SRC_WB   = 2'd1;

    localparam [ADDR_WIDTH-1:0] A_MERGE  = 4'h1;
    localparam [ADDR_WIDTH-1:0] A_FULL   = 4'h2;
    localparam [ADDR_WIDTH-1:0] A_DED    = 4'h3;
    localparam [ADDR_WIDTH-1:0] A_CLEAN  = 4'h4;
    localparam [ADDR_WIDTH-1:0] A_COLL   = 4'h5;
    localparam [ADDR_WIDTH-1:0] A_COLLQ  = 4'h6;
    localparam [ADDR_WIDTH-1:0] A_ISO    = 4'h7;
    localparam [ADDR_WIDTH-1:0] A_ISO2   = 4'h9;
    localparam [ADDR_WIDTH-1:0] A_STALL  = 4'h0;
    localparam [ADDR_WIDTH-1:0] A_LAT    = 4'hd;
    localparam [ADDR_WIDTH-1:0] A_LATENT = 4'hc;
    localparam [ADDR_WIDTH-1:0] A_ORDER  = 4'he;
    localparam [ADDR_WIDTH-1:0] A_ORDER2 = 4'hf;
    localparam [ADDR_WIDTH-1:0] SAT_BASE = 4'h8;
    localparam [ADDR_WIDTH-1:0] A_FRESH  = SAT_BASE + WB_DEPTH;

    logic clk = 1'b0;
    logic rst_i = 1'b1;
    always #5 clk = ~clk;

    logic                    rd_req_valid_i = 1'b0;
    wire                     rd_req_ready_o;
    logic [ADDR_WIDTH-1:0]   rd_addr_i = '0;
    wire                     rd_rsp_valid_o;
    wire  [ADDR_WIDTH-1:0]   rd_rsp_addr_o;
    wire  [DATA_WIDTH-1:0]   rd_rsp_data_o;
    wire  [DATA_WIDTH-1:0]   rd_rsp_raw_data_o;
    wire  [1:0]              rd_rsp_status_o;
    wire  [DATA_WIDTH-1:0]   rd_rsp_repair_mask_o;
    wire  [HB-1:0]           rd_rsp_syndrome_o;
    wire  [POS_W-1:0]        rd_rsp_error_pos_o;
    wire                     rd_rsp_collision_o;
    wire  [DATA_WIDTH-1:0]   rd_rsp_write_mask_o;

    logic                    wr_req_valid_i = 1'b0;
    wire                     wr_req_ready_o;
    logic [ADDR_WIDTH-1:0]   wr_addr_i = '0;
    logic [DATA_WIDTH-1:0]   wr_data_i = '0;
    logic [DATA_WIDTH-1:0]   wr_mask_i = '0;
    wire                     wr_rsp_valid_o;
    wire  [ADDR_WIDTH-1:0]   wr_rsp_addr_o;
    wire  [1:0]              wr_rsp_action_o;
    wire  [1:0]              wr_rsp_base_status_o;

    wire  [QCNT_W-1:0]       wq_count_o;
    wire  [QCNT_W-1:0]       wq_high_water_o;
    wire                     wq_full_o;
    wire                     wq_empty_o;
    wire                     wq_head_valid_o;
    wire  [ADDR_WIDTH-1:0]   wq_head_addr_o;
    wire  [DATA_WIDTH-1:0]   wq_head_data_o;
    wire  [1:0]              wq_head_state_o;

    wire                     wb_evt_valid_o;
    wire  [ADDR_WIDTH-1:0]   wb_evt_addr_o;
    wire  [DATA_WIDTH-1:0]   wb_evt_data_o;
    wire  [1:0]              wb_evt_kind_o;
    wire  [DATA_WIDTH-1:0]   wb_evt_write_mask_o;

    wire                     dbg_mem_wr_valid_o;
    wire  [ADDR_WIDTH-1:0]   dbg_mem_wr_addr_o;
    wire  [CODE_W-1:0]       dbg_mem_wr_code_o;
    wire  [1:0]              dbg_mem_wr_source_o;

    wire  [31:0] cycle_count_o;
    wire  [31:0] perf_rd_accepted_o;
    wire  [31:0] perf_rd_stalls_o;
    wire  [31:0] perf_corrected_reads_o;
    wire  [31:0] perf_uncorrectable_reads_o;
    wire  [31:0] perf_collisions_o;
    wire  [31:0] perf_repairs_queued_o;
    wire  [31:0] perf_wr_accepted_o;
    wire  [31:0] perf_wr_merged_o;
    wire  [31:0] perf_wr_superseded_o;
    wire  [31:0] perf_wr_base_uncorrectable_o;
    wire  [31:0] perf_wb_applied_o;
    wire  [31:0] perf_wb_skipped_o;
    wire  [31:0] perf_wb_merged_o;

    string vcd_path;
    initial begin
        if (!$value$plusargs("VCD_FILE=%s", vcd_path))
            vcd_path = "waveforms/tb_secded_store.vcd";
        $dumpfile(vcd_path);
        $dumpvars(0, tb_secded_store);
    end

    secded_store #(
        .DATA_WIDTH(DATA_WIDTH),
        .ADDR_WIDTH(ADDR_WIDTH),
        .WB_DEPTH  (WB_DEPTH)
    ) dut (
        .clk_i                  (clk),
        .rst_i                  (rst_i),
        .rd_req_valid_i         (rd_req_valid_i),
        .rd_req_ready_o         (rd_req_ready_o),
        .rd_addr_i              (rd_addr_i),
        .rd_rsp_valid_o          (rd_rsp_valid_o),
        .rd_rsp_addr_o           (rd_rsp_addr_o),
        .rd_rsp_data_o           (rd_rsp_data_o),
        .rd_rsp_raw_data_o       (rd_rsp_raw_data_o),
        .rd_rsp_status_o         (rd_rsp_status_o),
        .rd_rsp_repair_mask_o    (rd_rsp_repair_mask_o),
        .rd_rsp_syndrome_o       (rd_rsp_syndrome_o),
        .rd_rsp_error_pos_o      (rd_rsp_error_pos_o),
        .rd_rsp_collision_o      (rd_rsp_collision_o),
        .rd_rsp_write_mask_o     (rd_rsp_write_mask_o),
        .wr_req_valid_i         (wr_req_valid_i),
        .wr_req_ready_o         (wr_req_ready_o),
        .wr_addr_i              (wr_addr_i),
        .wr_data_i              (wr_data_i),
        .wr_mask_i              (wr_mask_i),
        .wr_rsp_valid_o          (wr_rsp_valid_o),
        .wr_rsp_addr_o           (wr_rsp_addr_o),
        .wr_rsp_action_o         (wr_rsp_action_o),
        .wr_rsp_base_status_o    (wr_rsp_base_status_o),
        .wq_count_o              (wq_count_o),
        .wq_high_water_o         (wq_high_water_o),
        .wq_full_o               (wq_full_o),
        .wq_empty_o              (wq_empty_o),
        .wq_head_valid_o         (wq_head_valid_o),
        .wq_head_addr_o          (wq_head_addr_o),
        .wq_head_data_o          (wq_head_data_o),
        .wq_head_state_o         (wq_head_state_o),
        .wb_evt_valid_o          (wb_evt_valid_o),
        .wb_evt_addr_o           (wb_evt_addr_o),
        .wb_evt_data_o           (wb_evt_data_o),
        .wb_evt_kind_o           (wb_evt_kind_o),
        .wb_evt_write_mask_o     (wb_evt_write_mask_o),
        .dbg_mem_wr_valid_o      (dbg_mem_wr_valid_o),
        .dbg_mem_wr_addr_o       (dbg_mem_wr_addr_o),
        .dbg_mem_wr_code_o       (dbg_mem_wr_code_o),
        .dbg_mem_wr_source_o     (dbg_mem_wr_source_o),
        .cycle_count_o           (cycle_count_o),
        .perf_rd_accepted_o      (perf_rd_accepted_o),
        .perf_rd_stalls_o        (perf_rd_stalls_o),
        .perf_corrected_reads_o  (perf_corrected_reads_o),
        .perf_uncorrectable_reads_o(perf_uncorrectable_reads_o),
        .perf_collisions_o       (perf_collisions_o),
        .perf_repairs_queued_o   (perf_repairs_queued_o),
        .perf_wr_accepted_o      (perf_wr_accepted_o),
        .perf_wr_merged_o        (perf_wr_merged_o),
        .perf_wr_superseded_o    (perf_wr_superseded_o),
        .perf_wr_base_uncorrectable_o(perf_wr_base_uncorrectable_o),
        .perf_wb_applied_o       (perf_wb_applied_o),
        .perf_wb_skipped_o       (perf_wb_skipped_o),
        .perf_wb_merged_o        (perf_wb_merged_o)
    );

    logic [DATA_WIDTH-1:0] backdoor_data = '0;
    wire  [CODE_W-1:0]     backdoor_code;
    secded_encoder #(
        .DATA_WIDTH(DATA_WIDTH)
    ) u_backdoor_encoder (
        .data_i(backdoor_data),
        .code_o(backdoor_code)
    );

    integer errors = 0;
    integer checks = 0;
    integer pos_d0;
    integer pos_d1;
    integer pos_d3;
    integer pos_d5;
    integer pos_d7;
    integer pos_check_p3;
    integer loop_index;
    integer rlat;
    integer wlat;
    integer latency_min;
    integer latency_max;
    integer latency_sum;
    integer stall_before;
    logic [CODE_W-1:0] injected_code;
    logic [DATA_WIDTH-1:0] sat_pattern;

    task automatic check_true(input logic condition, input string message);
        begin
            checks = checks + 1;
            if (condition !== 1'b1) begin
                errors = errors + 1;
                $display("FAIL t=%0t %s", $time, message);
            end
        end
    endtask

    task automatic inject(
        input [ADDR_WIDTH-1:0] addr,
        input [DATA_WIDTH-1:0] data,
        input [CODE_W-1:0]     flip
    );
        begin
            backdoor_data = data;
            #1;
            dut.storage_mem[addr] = backdoor_code ^ flip;
        end
    endtask

    task automatic check_storage(
        input [ADDR_WIDTH-1:0] addr,
        input [DATA_WIDTH-1:0] data,
        input string           label
    );
        begin
            backdoor_data = data;
            #1;
            check_true(dut.storage_mem[addr] === backdoor_code, label);
        end
    endtask

    task automatic read_check(
        input  [ADDR_WIDTH-1:0] addr,
        input  [DATA_WIDTH-1:0] expected_data,
        input  [DATA_WIDTH-1:0] expected_raw,
        input  [1:0]            expected_status,
        input  [DATA_WIDTH-1:0] expected_mask,
        input  integer          expected_pos,
        input  logic            expected_collision,
        input  [DATA_WIDTH-1:0] expected_write_mask,
        output integer          latency_cycles
    );
        integer timeout;
        integer start_cycles;
        begin
            timeout = 0;
            while ((rd_req_ready_o !== 1'b1) && (timeout < 100)) begin
                @(posedge clk);
                #1;
                timeout = timeout + 1;
            end
            check_true(rd_req_ready_o === 1'b1, "read ready");

            @(negedge clk);
            start_cycles = cycle_count_o;
            rd_req_valid_i = 1'b1;
            rd_addr_i = addr;

            @(posedge clk);
            #1;
            rd_req_valid_i = 1'b0;
            rd_addr_i = '0;
            latency_cycles = cycle_count_o - start_cycles;

            check_true(rd_rsp_valid_o === 1'b1, "read response valid");
            if (rd_rsp_valid_o === 1'b1) begin
                check_true(rd_rsp_addr_o === addr, "read response address");
                check_true(rd_rsp_data_o === expected_data,
                    $sformatf("read data got=%02x exp=%02x",
                              rd_rsp_data_o, expected_data));
                check_true(rd_rsp_raw_data_o === expected_raw,
                    $sformatf("read raw got=%02x exp=%02x",
                              rd_rsp_raw_data_o, expected_raw));
                check_true(rd_rsp_status_o === expected_status,
                    $sformatf("read status got=%0d exp=%0d",
                              rd_rsp_status_o, expected_status));
                check_true(rd_rsp_repair_mask_o === expected_mask,
                    $sformatf("repair mask got=%02x exp=%02x",
                              rd_rsp_repair_mask_o, expected_mask));
                check_true(rd_rsp_error_pos_o === expected_pos[POS_W-1:0],
                    $sformatf("error pos got=%0d exp=%0d",
                              rd_rsp_error_pos_o, expected_pos));
                check_true(rd_rsp_collision_o === expected_collision,
                           "read collision marker");
                check_true(rd_rsp_write_mask_o === expected_write_mask,
                           "read collision write mask");
                $display("READ  t=%0t addr=%02x data=%02x raw=%02x status=%0d mask=%02x pos=%0d coll=%b wmask=%02x lat=%0d",
                         $time, addr, rd_rsp_data_o, rd_rsp_raw_data_o,
                         rd_rsp_status_o, rd_rsp_repair_mask_o,
                         rd_rsp_error_pos_o, rd_rsp_collision_o,
                         rd_rsp_write_mask_o, latency_cycles);
            end
        end
    endtask

    task automatic write_check(
        input  [ADDR_WIDTH-1:0] addr,
        input  [DATA_WIDTH-1:0] data,
        input  [DATA_WIDTH-1:0] mask,
        input  [1:0]            expected_action,
        input  [1:0]            expected_base_status,
        output integer          latency_cycles
    );
        integer start_cycles;
        begin
            @(negedge clk);
            start_cycles = cycle_count_o;
            wr_req_valid_i = 1'b1;
            wr_addr_i = addr;
            wr_data_i = data;
            wr_mask_i = mask;

            @(posedge clk);
            #1;
            wr_req_valid_i = 1'b0;
            wr_addr_i = '0;
            wr_data_i = '0;
            wr_mask_i = '0;
            latency_cycles = cycle_count_o - start_cycles;

            check_true(wr_rsp_valid_o === 1'b1, "write response valid");
            check_true(wr_rsp_addr_o === addr, "write response address");
            check_true(wr_rsp_action_o === expected_action,
                $sformatf("write action got=%0d exp=%0d",
                          wr_rsp_action_o, expected_action));
            check_true(wr_rsp_base_status_o === expected_base_status,
                $sformatf("write base status got=%0d exp=%0d",
                          wr_rsp_base_status_o, expected_base_status));
            check_true(dbg_mem_wr_valid_o === 1'b1, "user memory write pulse");
            check_true(dbg_mem_wr_addr_o === addr, "user memory write address");
            check_true(dbg_mem_wr_source_o === SRC_USER, "user write source");
            $display("WRITE t=%0t addr=%02x data=%02x mask=%02x action=%0d base=%0d code=%h lat=%0d",
                     $time, addr, data, mask, wr_rsp_action_o,
                     wr_rsp_base_status_o, dbg_mem_wr_code_o, latency_cycles);
        end
    endtask

    task automatic read_write_collision(
        input  [ADDR_WIDTH-1:0] addr,
        input  [DATA_WIDTH-1:0] write_data,
        input  [DATA_WIDTH-1:0] write_mask,
        input  [DATA_WIDTH-1:0] expected_data,
        input  [1:0]            expected_action,
        input  [1:0]            expected_base_status,
        input  logic            expect_event,
        input  [1:0]            expected_event_kind,
        input  [DATA_WIDTH-1:0] expected_event_data,
        input  [DATA_WIDTH-1:0] expected_event_mask,
        input  [QCNT_W-1:0]     expected_count,
        output integer          latency_cycles
    );
        integer start_cycles;
        begin
            @(negedge clk);
            start_cycles = cycle_count_o;
            rd_req_valid_i = 1'b1;
            rd_addr_i = addr;
            wr_req_valid_i = 1'b1;
            wr_addr_i = addr;
            wr_data_i = write_data;
            wr_mask_i = write_mask;

            @(posedge clk);
            #1;
            rd_req_valid_i = 1'b0;
            rd_addr_i = '0;
            wr_req_valid_i = 1'b0;
            wr_addr_i = '0;
            wr_data_i = '0;
            wr_mask_i = '0;
            latency_cycles = cycle_count_o - start_cycles;

            check_true(rd_rsp_valid_o === 1'b1, "collision read valid");
            check_true(rd_rsp_addr_o === addr, "collision read address");
            check_true(rd_rsp_data_o === expected_data,
                $sformatf("collision read data got=%02x exp=%02x",
                          rd_rsp_data_o, expected_data));
            check_true(rd_rsp_raw_data_o === expected_data,
                       "collision raw mirrors committed word");
            check_true(rd_rsp_status_o === RD_OK, "collision status OK");
            check_true(rd_rsp_repair_mask_o === {DATA_WIDTH{1'b0}},
                       "collision clears repair mask");
            check_true(rd_rsp_syndrome_o === {HB{1'b0}},
                       "collision clears syndrome");
            check_true(rd_rsp_error_pos_o === {POS_W{1'b0}},
                       "collision clears error position");
            check_true(rd_rsp_collision_o === 1'b1, "collision marker");
            check_true(rd_rsp_write_mask_o === write_mask,
                       "collision reports write mask");
            check_true(wr_rsp_valid_o === 1'b1, "collision write valid");
            check_true(wr_rsp_action_o === expected_action,
                       "collision write action");
            check_true(wr_rsp_base_status_o === expected_base_status,
                       "collision write base status");
            check_true(dbg_mem_wr_valid_o === 1'b1, "collision memory write");
            check_true(dbg_mem_wr_addr_o === addr, "collision write address");
            check_true(dbg_mem_wr_source_o === SRC_USER,
                       "collision write source");
            check_true(wq_count_o === expected_count,
                       "collision queue count");

            if (expect_event) begin
                check_true(wb_evt_valid_o === 1'b1, "collision event valid");
                check_true(wb_evt_addr_o === addr, "collision event address");
                check_true(wb_evt_kind_o === expected_event_kind,
                           "collision event kind");
                check_true(wb_evt_data_o === expected_event_data,
                           "collision event data");
                check_true(wb_evt_write_mask_o === expected_event_mask,
                           "collision event mask");
                $display("EVENT t=%0t addr=%02x kind=%0d data=%02x wmask=%02x",
                         $time, wb_evt_addr_o, wb_evt_kind_o,
                         wb_evt_data_o, wb_evt_write_mask_o);
            end else begin
                check_true(wb_evt_valid_o === 1'b0,
                           "collision emits no event");
            end
            $display("COLL  t=%0t addr=%02x data=%02x status=%0d coll=%b wmask=%02x action=%0d",
                     $time, addr, rd_rsp_data_o, rd_rsp_status_o,
                     rd_rsp_collision_o, rd_rsp_write_mask_o,
                     wr_rsp_action_o);
        end
    endtask

    task automatic read_with_stall_write(
        input  [ADDR_WIDTH-1:0] read_addr,
        input  [DATA_WIDTH-1:0] expected_data,
        input  [DATA_WIDTH-1:0] expected_raw,
        input  [1:0]            expected_status,
        input  [DATA_WIDTH-1:0] expected_mask,
        input  integer          expected_pos,
        input  [ADDR_WIDTH-1:0] stall_addr,
        input  [DATA_WIDTH-1:0] stall_data,
        output integer          latency_cycles
    );
        integer timeout;
        integer start_cycles;
        begin
            timeout = 0;
            while ((rd_req_ready_o !== 1'b1) && (timeout < 100)) begin
                @(posedge clk);
                #1;
                timeout = timeout + 1;
            end
            check_true(rd_req_ready_o === 1'b1, "stall-read ready");

            @(negedge clk);
            start_cycles = cycle_count_o;
            rd_req_valid_i = 1'b1;
            rd_addr_i = read_addr;
            wr_req_valid_i = 1'b1;
            wr_addr_i = stall_addr;
            wr_data_i = stall_data;
            wr_mask_i = {DATA_WIDTH{1'b1}};

            @(posedge clk);
            #1;
            rd_req_valid_i = 1'b0;
            rd_addr_i = '0;
            wr_req_valid_i = 1'b0;
            wr_addr_i = '0;
            wr_data_i = '0;
            wr_mask_i = '0;
            latency_cycles = cycle_count_o - start_cycles;

            check_true(rd_rsp_valid_o === 1'b1, "stall-read response");
            check_true(rd_rsp_addr_o === read_addr, "stall-read address");
            check_true(rd_rsp_data_o === expected_data, "stall-read data");
            check_true(rd_rsp_raw_data_o === expected_raw, "stall-read raw");
            check_true(rd_rsp_status_o === expected_status, "stall-read status");
            check_true(rd_rsp_repair_mask_o === expected_mask,
                       "stall-read mask");
            check_true(rd_rsp_error_pos_o === expected_pos[POS_W-1:0],
                       "stall-read position");
            check_true(rd_rsp_collision_o === 1'b0,
                       "stall-read is not a same-address collision");
            check_true(wr_rsp_valid_o === 1'b1, "stall write response");
            check_true(wr_rsp_addr_o === stall_addr, "stall write address");
            check_true(dbg_mem_wr_valid_o === 1'b1, "stall write pulse");
            check_true(dbg_mem_wr_addr_o === stall_addr,
                       "stall write address pulse");
            check_true(dbg_mem_wr_source_o === SRC_USER,
                       "stall write source");
            $display("FILL  t=%0t read=%02x data=%02x status=%0d mask=%02x | stall=%02x lat=%0d",
                     $time, read_addr, rd_rsp_data_o, rd_rsp_status_o,
                     rd_rsp_repair_mask_o, stall_addr, latency_cycles);
        end
    endtask

    task automatic check_event_now(
        input [ADDR_WIDTH-1:0] expected_addr,
        input [1:0]            expected_kind,
        input [DATA_WIDTH-1:0] expected_data,
        input [DATA_WIDTH-1:0] expected_mask
    );
        begin
            check_true(wb_evt_valid_o === 1'b1, "write-back event valid");
            if (wb_evt_valid_o === 1'b1) begin
                check_true(wb_evt_addr_o === expected_addr, "event address");
                check_true(wb_evt_kind_o === expected_kind,
                    $sformatf("event kind got=%0d exp=%0d",
                              wb_evt_kind_o, expected_kind));
                check_true(wb_evt_data_o === expected_data,
                    $sformatf("event data got=%02x exp=%02x",
                              wb_evt_data_o, expected_data));
                check_true(wb_evt_write_mask_o === expected_mask,
                    $sformatf("event mask got=%02x exp=%02x",
                              wb_evt_write_mask_o, expected_mask));
                $display("EVENT t=%0t addr=%02x kind=%0d data=%02x wmask=%02x q=%0d",
                         $time, wb_evt_addr_o, wb_evt_kind_o,
                         wb_evt_data_o, wb_evt_write_mask_o, wq_count_o);
            end
        end
    endtask

    task automatic wait_event(
        input [ADDR_WIDTH-1:0] expected_addr,
        input [1:0]            expected_kind,
        input [DATA_WIDTH-1:0] expected_data,
        input [DATA_WIDTH-1:0] expected_mask
    );
        integer timeout;
        begin
            timeout = 0;
            while (!((wb_evt_valid_o === 1'b1) &&
                     (wb_evt_addr_o === expected_addr) &&
                     (wb_evt_kind_o === expected_kind) &&
                     (wb_evt_data_o === expected_data) &&
                     (wb_evt_write_mask_o === expected_mask)) &&
                   (timeout < 80)) begin
                @(posedge clk);
                #1;
                timeout = timeout + 1;
            end
            check_event_now(expected_addr, expected_kind, expected_data,
                            expected_mask);
        end
    endtask

    task automatic blocked_read_probe(
        input [ADDR_WIDTH-1:0] addr,
        input [ADDR_WIDTH-1:0] stall_addr,
        input [DATA_WIDTH-1:0] stall_data,
        input integer          cycles
    );
        integer cycle_index;
        begin
            @(negedge clk);
            rd_req_valid_i = 1'b1;
            rd_addr_i = addr;
            wr_req_valid_i = 1'b1;
            wr_addr_i = stall_addr;
            wr_data_i = stall_data;
            wr_mask_i = {DATA_WIDTH{1'b1}};

            for (cycle_index = 0; cycle_index < cycles;
                 cycle_index = cycle_index + 1) begin
                @(posedge clk);
                #1;
                check_true(rd_req_ready_o === 1'b0,
                           "full queue backpressures fresh correction");
                check_true(rd_rsp_valid_o === 1'b0,
                           "backpressured read has no response");
            end

            rd_req_valid_i = 1'b0;
            rd_addr_i = '0;
            wr_req_valid_i = 1'b0;
            wr_addr_i = '0;
            wr_data_i = '0;
            wr_mask_i = '0;
            $display("BLOCK t=%0t addr=%02x stalls=%0d ready=%b",
                     $time, addr, perf_rd_stalls_o, rd_req_ready_o);
        end
    endtask

    initial begin
        errors = 0;
        checks = 0;
        latency_min = 999;
        latency_max = 0;
        latency_sum = 0;

        repeat (4) @(posedge clk);
        @(negedge clk);
        rst_i = 1'b0;
        repeat (2) @(posedge clk);

        pos_d0      = secded_data_position(DATA_WIDTH, 0);
        pos_d1      = secded_data_position(DATA_WIDTH, 1);
        pos_d3      = secded_data_position(DATA_WIDTH, 3);
        pos_d5      = secded_data_position(DATA_WIDTH, 5);
        pos_d7      = secded_data_position(DATA_WIDTH, 7);
        pos_check_p3 = (1 << 3) - 1;
        $display("GEOMETRY dw=%0d hb=%0d code_w=%0d pos_d0=%0d pos_d1=%0d pos_d3=%0d pos_d5=%0d pos_d7=%0d check_p3=%0d depth=%0d",
                 DATA_WIDTH, HB, CODE_W, pos_d0, pos_d1, pos_d3, pos_d5,
                 pos_d7, pos_check_p3, WB_DEPTH);

        // --------------------------------------------------------- clean group
        $display("GROUP clean addr=%02x", A_CLEAN);
        inject(A_CLEAN, 8'hC3, {CODE_W{1'b0}});
        read_check(A_CLEAN, 8'hC3, 8'hC3, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);
        check_true(wq_count_o === {QCNT_W{1'b0}},
                   "clean read queues nothing");
        check_true(wq_head_valid_o === 1'b0, "clean read has no queue head");
        read_check(A_CLEAN, 8'hC3, 8'hC3, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // --------------- partial write repairs a latent single-bit error
        $display("GROUP latent-partial addr=%02x", A_LATENT);
        inject(A_LATENT, 8'h96, (1 << pos_d7));
        write_check(A_LATENT, 8'h0A, 8'h0F,
                    WR_MERGED, BASE_CORRECTED, wlat);
        check_true(wb_evt_valid_o === 1'b0,
                   "latent partial write has no queued event");
        check_true(wq_count_o === {QCNT_W{1'b0}},
                   "latent partial write creates no queue entry");
        check_storage(A_LATENT, 8'h9A,
                      "latent partial merge stores 9A");
        read_check(A_LATENT, 8'h9A, 8'h9A, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // ----------------------- single data error + partial head conflict
        $display("GROUP single-data/partial conflict addr=%02x", A_MERGE);
        inject(A_MERGE, 8'hA5, (1 << pos_d7));
        read_check(A_MERGE, 8'hA5, 8'h25, RD_CORRECTED, 8'h80,
                   pos_d7, 1'b0, 8'h00, rlat);
        check_true(wq_count_o === 1, "single data repair queued");
        check_true(wq_head_addr_o === A_MERGE, "partial conflict is head");
        check_true(wq_head_data_o === 8'hA5, "queue holds repaired A5");
        check_true(wq_head_state_o === Q_PENDING, "head is pending");
        write_check(A_MERGE, 8'h00, 8'h0F, WR_MERGED, BASE_CORRECTED, wlat);
        check_event_now(A_MERGE, WB_MERGED, 8'hA0, 8'h0F);
        check_true(wq_count_o === {QCNT_W{1'b0}},
                   "partial conflict retires queue entry");
        check_storage(A_MERGE, 8'hA0, "partial merge storage is A0");
        $display("ATTRIB addr=%02x raw=25 repaired=A5 repair_mask=80 d7 wmask=0F new_low=0 final=A0",
                 A_MERGE);
        read_check(A_MERGE, 8'hA0, 8'hA0, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // ----------------------- single check-bit error + full head conflict
        $display("GROUP single-check/full conflict addr=%02x", A_FULL);
        inject(A_FULL, 8'h5A, (1 << pos_check_p3));
        read_check(A_FULL, 8'h5A, 8'h5A, RD_CORRECTED, 8'h00,
                   pos_check_p3, 1'b0, 8'h00, rlat);
        check_true(wq_count_o === 1, "check-bit repair queued");
        check_true(wq_head_addr_o === A_FULL, "full conflict is head");
        write_check(A_FULL, 8'h3C, 8'hFF, WR_SUPERSEDED, BASE_CLEAN, wlat);
        check_event_now(A_FULL, WB_SKIPPED, 8'h3C, 8'hFF);
        check_true(wq_count_o === {QCNT_W{1'b0}},
                   "full conflict retires queue entry");
        check_storage(A_FULL, 8'h3C,
                      "host full write survives stale correction");
        read_check(A_FULL, 8'h3C, 8'h3C, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // ------------------------------------------------------- double group
        $display("GROUP double-error addr=%02x", A_DED);
        inject(A_DED, 8'h96, (1 << pos_check_p3) | (1 << pos_d7));
        read_check(A_DED, 8'h16, 8'h16, RD_UNCORRECTABLE, 8'h00,
                   0, 1'b0, 8'h00, rlat);
        check_true(wq_count_o === {QCNT_W{1'b0}},
                   "double error never queues a repair");
        check_true(wq_head_valid_o === 1'b0,
                   "double error has no queue head");
        repeat (2) @(posedge clk);
        #1;
        check_true(wb_evt_valid_o === 1'b0,
                   "double error emits no write-back event");
        write_check(A_DED, 8'hE7, 8'hFF, WR_DIRECT, BASE_CLEAN, wlat);
        read_check(A_DED, 8'hE7, 8'hE7, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // ------------------------- same-cycle full read/write write-first
        $display("GROUP same-cycle/full addr=%02x", A_COLL);
        inject(A_COLL, 8'h77, (1 << pos_d0));
        read_write_collision(A_COLL, 8'h11, 8'hFF, 8'h11,
                             WR_DIRECT, BASE_CLEAN, 1'b0,
                             WB_APPLIED, 8'h00, 8'h00, 0, rlat);
        check_true(wq_count_o === {QCNT_W{1'b0}},
                   "same-cycle full collision queues nothing");
        check_storage(A_COLL, 8'h11, "collision committed 11");
        read_check(A_COLL, 8'h11, 8'h11, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // -------------------- same-cycle partial over a pending correction
        $display("GROUP same-cycle/partial-with-repair addr=%02x", A_COLLQ);
        inject(A_COLLQ, 8'hB4, (1 << pos_d1));
        read_check(A_COLLQ, 8'hB4, 8'hB6, RD_CORRECTED, 8'h02,
                   pos_d1, 1'b0, 8'h00, rlat);
        check_true(wq_count_o === 1, "partial collision repair queued");
        check_true(wq_head_addr_o === A_COLLQ,
                   "partial collision repair is head");
        read_write_collision(A_COLLQ, 8'h0A, 8'h0F, 8'hBA,
                             WR_MERGED, BASE_CORRECTED, 1'b1,
                             WB_MERGED, 8'hBA, 8'h0F, 0, rlat);
        check_storage(A_COLLQ, 8'hBA,
                      "collision partial merge storage is BA");
        read_check(A_COLLQ, 8'hBA, 8'hBA, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // ------------------------------------ conflict isolation by address
        $display("GROUP isolation addr=%02x/%02x", A_ISO, A_ISO2);
        inject(A_ISO, 8'h69, (1 << pos_d3));
        read_check(A_ISO, 8'h69, 8'h61, RD_CORRECTED, 8'h08,
                   pos_d3, 1'b0, 8'h00, rlat);
        check_true(wq_count_o === 1, "isolation first repair queued");

        if (WB_DEPTH >= 2) begin
            inject(A_ISO2, 8'hB4, (1 << pos_d5));
            read_with_stall_write(A_ISO2, 8'hB4, 8'h94, RD_CORRECTED,
                                  8'h20, pos_d5, A_STALL, 8'h5A, rlat);
            check_true(wq_count_o === 2, "isolation second repair queued");
            check_true(wq_head_addr_o === A_ISO,
                       "first isolation address remains head");

            write_check(A_ISO, 8'hE1, 8'hFF,
                        WR_SUPERSEDED, BASE_CLEAN, wlat);
            check_event_now(A_ISO, WB_SKIPPED, 8'hE1, 8'hFF);
            check_true(wq_count_o === 1,
                       "conflict retires only the matching address");
            check_storage(A_ISO, 8'hE1, "conflict address holds E1");

            wait_event(A_ISO2, WB_APPLIED, 8'hB4, 8'h00);
            check_true(dbg_mem_wr_valid_o === 1'b1,
                       "other-address memory write pulse");
            check_true(dbg_mem_wr_source_o === SRC_WB,
                       "other-address write is background repair");
            check_storage(A_ISO2, 8'hB4,
                          "other-address correction is independent");
            read_check(A_ISO, 8'hE1, 8'hE1, RD_OK, 8'h00, 0, 1'b0,
                       8'h00, rlat);
            read_check(A_ISO2, 8'hB4, 8'hB4, RD_OK, 8'h00, 0, 1'b0,
                       8'h00, rlat);
        end else begin
            write_check(A_ISO, 8'hE1, 8'hFF,
                        WR_SUPERSEDED, BASE_CLEAN, wlat);
            check_event_now(A_ISO, WB_SKIPPED, 8'hE1, 8'hFF);
            check_storage(A_ISO, 8'hE1, "depth1 conflict holds E1");

            inject(A_ISO2, 8'hB4, (1 << pos_d5));
            read_check(A_ISO2, 8'hB4, 8'h94, RD_CORRECTED, 8'h20,
                       pos_d5, 1'b0, 8'h00, rlat);
            wait_event(A_ISO2, WB_APPLIED, 8'hB4, 8'h00);
            check_storage(A_ISO2, 8'hB4,
                          "depth1 other correction writes back");
            read_check(A_ISO, 8'hE1, 8'hE1, RD_OK, 8'h00, 0, 1'b0,
                       8'h00, rlat);
            read_check(A_ISO2, 8'hB4, 8'hB4, RD_OK, 8'h00, 0, 1'b0,
                       8'h00, rlat);
        end

        // ---------------- non-head queue entry: latest host commit wins
        if (WB_DEPTH >= 2) begin
            $display("GROUP queued-order addr=%02x/%02x",
                     A_ORDER, A_ORDER2);
            inject(A_ORDER, 8'h3C, (1 << pos_d0));
            read_check(A_ORDER, 8'h3C, 8'h3D, RD_CORRECTED, 8'h01,
                       pos_d0, 1'b0, 8'h00, rlat);

            inject(A_ORDER2, 8'h55, (1 << pos_d0));
            read_with_stall_write(A_ORDER2, 8'h55, 8'h54, RD_CORRECTED,
                                  8'h01, pos_d0, A_STALL, 8'h5A, rlat);
            check_true(wq_count_o === 2, "ordered pair queued");
            check_true(wq_head_addr_o === A_ORDER,
                       "ordered first entry remains head");

            // Partial commit to a non-head entry retires it as MERGED.
            write_check(A_ORDER2, 8'h0A, 8'h0F,
                        WR_MERGED, BASE_CORRECTED, wlat);
            check_true(wb_evt_valid_o === 1'b0,
                       "non-head partial write emits no immediate event");
            check_storage(A_ORDER2, 8'h5A,
                          "non-head partial commit stores 5A");

            // A later full commit to the same entry supersedes the partial.
            write_check(A_ORDER2, 8'h33, 8'hFF,
                        WR_SUPERSEDED, BASE_CLEAN, wlat);
            check_true(wb_evt_valid_o === 1'b0,
                       "non-head full write emits no immediate event");
            check_storage(A_ORDER2, 8'h33,
                          "latest full commit stores 33");

            // Retire the head, then the non-head entry reports the latest
            // commit, not the stale partial or the old correction.
            write_check(A_ORDER, 8'h44, 8'hFF,
                        WR_SUPERSEDED, BASE_CLEAN, wlat);
            check_event_now(A_ORDER, WB_SKIPPED, 8'h44, 8'hFF);
            check_true(wq_count_o === 1,
                       "ordered pair retired one entry");
            wait_event(A_ORDER2, WB_SKIPPED, 8'h33, 8'hFF);
            check_storage(A_ORDER, 8'h44, "ordered head stores latest 44");
            check_storage(A_ORDER2, 8'h33,
                          "ordered tail stores latest 33");
            read_check(A_ORDER, 8'h44, 8'h44, RD_OK, 8'h00, 0, 1'b0,
                       8'h00, rlat);
            read_check(A_ORDER2, 8'h33, 8'h33, RD_OK, 8'h00, 0, 1'b0,
                       8'h00, rlat);
        end

        // --------------------------------------- full depth and backpressure
        $display("GROUP saturation depth=%0d", WB_DEPTH);
        for (loop_index = 0; loop_index < WB_DEPTH;
             loop_index = loop_index + 1) begin
            sat_pattern = 8'h40 + loop_index[7:0];
            inject(SAT_BASE + loop_index[ADDR_WIDTH-1:0], sat_pattern,
                   (1 << pos_d0));
            read_with_stall_write(
                SAT_BASE + loop_index[ADDR_WIDTH-1:0],
                sat_pattern, sat_pattern ^ 8'h01, RD_CORRECTED,
                8'h01, pos_d0, A_STALL, 8'h5A, rlat);
            check_true(wq_count_o === loop_index + 1,
                       "saturation queue count");
            check_true(wq_head_addr_o === SAT_BASE,
                       "saturation preserves FIFO head");
        end
        check_true(wq_full_o === 1'b1, "queue reaches full");
        check_true(wq_count_o === WB_DEPTH, "queue count equals depth");
        check_true(wq_high_water_o === WB_DEPTH,
                   "measured queue high water equals depth");
        $display("METRIC wq_depth_parameter %0d", WB_DEPTH);
        $display("METRIC wq_max_count_observed %0d", wq_high_water_o);

        inject(A_FRESH, 8'h7E, (1 << pos_d0));
        stall_before = perf_rd_stalls_o;
        blocked_read_probe(A_FRESH, A_STALL, 8'h5A, 3);
        check_true(perf_rd_stalls_o > stall_before,
                   "backpressure cycles are counted");

        for (loop_index = 0; loop_index < WB_DEPTH;
             loop_index = loop_index + 1) begin
            sat_pattern = 8'h40 + loop_index[7:0];
            wait_event(SAT_BASE + loop_index[ADDR_WIDTH-1:0],
                       WB_APPLIED, sat_pattern, 8'h00);
            check_true(dbg_mem_wr_valid_o === 1'b1,
                       "drained entry writes memory");
            check_true(dbg_mem_wr_source_o === SRC_WB,
                       "drained entry source is write-back");
            check_storage(SAT_BASE + loop_index[ADDR_WIDTH-1:0],
                          sat_pattern, "drained entry repaired");
            check_true(wq_count_o === (WB_DEPTH - loop_index - 1),
                       "FIFO drains in order");
        end
        check_true(wq_empty_o === 1'b1, "queue empty after drain");

        read_check(A_FRESH, 8'h7E, 8'h7F, RD_CORRECTED, 8'h01,
                   pos_d0, 1'b0, 8'h00, rlat);
        wait_event(A_FRESH, WB_APPLIED, 8'h7E, 8'h00);
        check_storage(A_FRESH, 8'h7E,
                      "fresh post-full correction writes back");
        read_check(A_FRESH, 8'h7E, 8'h7E, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // ---------------------------------------------------- latency metrics
        for (loop_index = 0; loop_index < 8; loop_index = loop_index + 1) begin
            read_check(A_CLEAN, 8'hC3, 8'hC3, RD_OK, 8'h00, 0, 1'b0,
                       8'h00, rlat);
            check_true(rlat == 1, "normal read latency is one cycle");
            latency_sum = latency_sum + rlat;
            if (rlat < latency_min) latency_min = rlat;
            if (rlat > latency_max) latency_max = rlat;
        end
        for (loop_index = 0; loop_index < 8; loop_index = loop_index + 1) begin
            write_check(A_LAT, 8'h10 + loop_index[7:0], 8'hFF,
                        WR_DIRECT, BASE_CLEAN, wlat);
            check_true(wlat == 1, "normal write latency is one cycle");
            latency_sum = latency_sum + wlat;
            if (wlat < latency_min) latency_min = wlat;
            if (wlat > latency_max) latency_max = wlat;
        end
        read_check(A_LAT, 8'h17, 8'h17, RD_OK, 8'h00, 0, 1'b0,
                   8'h00, rlat);

        // Let one-cycle event counters observe their final registered pulse.
        repeat (2) @(posedge clk);
        #1;

        check_true(perf_uncorrectable_reads_o == 1,
                   "exactly one DED read");
        check_true(perf_collisions_o >= 2, "both collision classes seen");
        check_true(perf_wb_merged_o >= 2, "merge events seen");
        check_true(perf_wb_skipped_o >= 2, "skipped events seen");
        check_true(perf_wb_applied_o >= (WB_DEPTH + 1),
                   "background applied events seen");
        check_true(perf_rd_stalls_o > 0, "read stalls seen");
        check_true(perf_wr_base_uncorrectable_o == 0,
                   "no partial write uses a DED base in this run");
        check_true(wq_count_o === {QCNT_W{1'b0}}, "final queue empty");
        check_true(wq_full_o === 1'b0, "final queue not full");
        check_true(wq_high_water_o === WB_DEPTH,
                   "final high water matches configured depth");
        check_true(latency_min == 1, "minimum measured latency");
        check_true(latency_max == 1, "maximum measured latency");

        $display("METRIC regular_access_latency_min_cycles %0d", latency_min);
        $display("METRIC regular_access_latency_max_cycles %0d", latency_max);
        $display("METRIC regular_access_latency_average_cycles %0d",
                 latency_sum / 16);
        $display("METRIC checks %0d", checks);
        $display("METRIC perf_reads %0d", perf_rd_accepted_o);
        $display("METRIC perf_writes %0d", perf_wr_accepted_o);
        $display("METRIC perf_corrected %0d", perf_corrected_reads_o);
        $display("METRIC perf_uncorrectable %0d",
                 perf_uncorrectable_reads_o);
        $display("METRIC perf_collisions %0d", perf_collisions_o);
        $display("METRIC perf_repairs_queued %0d", perf_repairs_queued_o);
        $display("METRIC perf_wb_applied %0d", perf_wb_applied_o);
        $display("METRIC perf_wb_skipped %0d", perf_wb_skipped_o);
        $display("METRIC perf_wb_merged %0d", perf_wb_merged_o);
        $display("METRIC perf_rd_stalls %0d", perf_rd_stalls_o);

        if (errors == 0) begin
            $display("SYSTEM PASS depth=%0d checks=%0d", WB_DEPTH, checks);
            $finish(0);
        end
        $display("SYSTEM FAIL depth=%0d errors=%0d checks=%0d",
                 WB_DEPTH, errors, checks);
        $finish(1);
    end
endmodule
