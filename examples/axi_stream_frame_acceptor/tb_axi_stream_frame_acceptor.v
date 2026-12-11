`timescale 1ns/1ps

module tb_axi_stream_frame_acceptor;

  parameter integer DATA_WIDTH        = 32;
  parameter integer FRAME_ID_WIDTH      = 8;
  parameter integer DEPTH              = 8;
  parameter integer TEST_CASE          = 0;
  parameter integer MIN_FRAME_WORDS   = 1;
  parameter integer MAX_FRAME_WORDS   = 64;
  parameter integer FRAME_LENGTH_MODE = 0;
  parameter integer LENGTH_WIDTH       = 16;

  localparam integer MAX_RECORDS = 4096;
  localparam [2:0] CODE_OK       = 3'd0;
  localparam [2:0] CODE_EARLY_END = 3'd1;
  localparam [2:0] CODE_TOO_LONG  = 3'd2;
  localparam [2:0] CODE_NO_SPACE   = 3'd3;

  reg CLK = 1'b0;
  reg RST = 1'b1;
  always #5 CLK = ~CLK;

  reg [DATA_WIDTH-1:0] S_TDATA = {DATA_WIDTH{1'b0}};
  reg                   S_TVALID = 1'b0;
  wire                  S_TREADY;
  reg                   S_TLAST = 1'b0;
  reg [LENGTH_WIDTH-1:0] S_FRAME_LENGTH = {LENGTH_WIDTH{1'b0}};

  wire [DATA_WIDTH-1:0] M_TDATA;
  wire                  M_TVALID;
  reg                   M_TREADY = 1'b0;
  wire                  M_TLAST;
  wire [FRAME_ID_WIDTH-1:0] M_FRAME_ID;

  wire [4:0] OCCUPANCY;
  wire [4:0] FREE_WORDS;
  wire       FRAME_ACTIVE;
  wire [LENGTH_WIDTH-1:0] FRAME_WORD_COUNT;
  wire [FRAME_ID_WIDTH-1:0] CURRENT_FRAME_ID;
  wire       STATUS_EVENT;
  wire [2:0] STATUS_CODE;
  wire       STATUS_LATCHED;
  wire       EARLY_END;
  wire       LENGTH_TOO_LONG;
  wire       NO_SPACE;
  wire [FRAME_ID_WIDTH-1:0] STATUS_FRAME_ID;
  wire [LENGTH_WIDTH-1:0] STATUS_LENGTH;
  reg        STATUS_CLEAR = 1'b0;
  wire       FRAME_ACCEPTED_EVENT;
  wire       FRAME_REJECTED_EVENT;

  axi_stream_frame_acceptor #(
    .DATA_WIDTH(DATA_WIDTH),
    .DEPTH(DEPTH),
    .MIN_FRAME_WORDS(MIN_FRAME_WORDS),
    .MAX_FRAME_WORDS(MAX_FRAME_WORDS),
    .FRAME_ID_WIDTH(FRAME_ID_WIDTH),
    .COUNT_WIDTH(5),
    .LENGTH_WIDTH(LENGTH_WIDTH),
    .FRAME_LENGTH_MODE(FRAME_LENGTH_MODE)
  ) dut (
    .CLK(CLK),
    .RST(RST),
    .S_TDATA(S_TDATA),
    .S_TVALID(S_TVALID),
    .S_TREADY(S_TREADY),
    .S_TLAST(S_TLAST),
    .S_FRAME_LENGTH(S_FRAME_LENGTH),
    .M_TDATA(M_TDATA),
    .M_TVALID(M_TVALID),
    .M_TREADY(M_TREADY),
    .M_TLAST(M_TLAST),
    .M_FRAME_ID(M_FRAME_ID),
    .OCCUPANCY(OCCUPANCY),
    .FREE_WORDS(FREE_WORDS),
    .FRAME_ACTIVE(FRAME_ACTIVE),
    .FRAME_WORD_COUNT(FRAME_WORD_COUNT),
    .CURRENT_FRAME_ID(CURRENT_FRAME_ID),
    .STATUS_EVENT(STATUS_EVENT),
    .STATUS_CODE(STATUS_CODE),
    .STATUS_LATCHED(STATUS_LATCHED),
    .EARLY_END(EARLY_END),
    .LENGTH_TOO_LONG(LENGTH_TOO_LONG),
    .NO_SPACE(NO_SPACE),
    .STATUS_FRAME_ID(STATUS_FRAME_ID),
    .STATUS_LENGTH(STATUS_LENGTH),
    .STATUS_CLEAR(STATUS_CLEAR),
    .FRAME_ACCEPTED_EVENT(FRAME_ACCEPTED_EVENT),
    .FRAME_REJECTED_EVENT(FRAME_REJECTED_EVENT)
  );

  integer errors = 0;
  integer checks = 0;
  integer out_count = 0;
  integer mon_cycle = 0;
  integer throughput_id = -1;
  integer throughput_previous_cycle = -1;
  integer first_latency_id = -1;
  integer input_first_cycle = -1;
  integer measured_first_latency = -1;

  reg [DATA_WIDTH-1:0] expected_data [0:MAX_RECORDS-1];
  reg [FRAME_ID_WIDTH-1:0] expected_id [0:MAX_RECORDS-1];
  reg                   expected_last [0:MAX_RECORDS-1];
  integer expected_count = 0;

  reg [DATA_WIDTH-1:0] send_data [0:MAX_RECORDS-1];
  integer send_busy = 0;

  function [DATA_WIDTH-1:0] pattern_word;
    input integer seed;
    input integer index;
    reg [DATA_WIDTH-1:0] offset;
    begin
      offset = index * 32'h00010001;
      pattern_word = seed[DATA_WIDTH-1:0] + offset;
    end
  endfunction

  task automatic check_condition;
    input integer condition;
    input [511:0] message;
    begin
      checks = checks + 1;
      if (condition !== 1) begin
        errors = errors + 1;
        $display("ERROR: %0s", message);
      end
    end
  endtask

  task automatic expect_word;
    input [DATA_WIDTH-1:0] data;
    input [FRAME_ID_WIDTH-1:0] frame_id;
    input                   last;
    begin
      if (expected_count >= MAX_RECORDS) begin
        errors = errors + 1;
        $display("ERROR: expected record overflow");
      end else begin
        expected_data[expected_count] = data;
        expected_id[expected_count] = frame_id;
        expected_last[expected_count] = last;
        expected_count = expected_count + 1;
      end
    end
  endtask

  task automatic expect_pattern_frame;
    input integer length;
    input [FRAME_ID_WIDTH-1:0] frame_id;
    input integer seed;
    integer index;
    begin
      for (index = 0; index < length; index = index + 1) begin
        expect_word(pattern_word(seed, index), frame_id,
                    (index == length - 1));
      end
    end
  endtask

  task automatic send_loaded_frame;
    input integer length;
    input integer declared_length;
    integer index;
    begin
      send_busy = 1;
      for (index = 0; index < length; index = index + 1) begin
        @(negedge CLK);
        S_TVALID = 1'b1;
        S_TDATA = send_data[index];
        S_TLAST = (index == length - 1);
        S_FRAME_LENGTH = declared_length[LENGTH_WIDTH-1:0];
        @(posedge CLK);
        while (S_TREADY !== 1'b1) begin
          @(posedge CLK);
        end
      end
      @(negedge CLK);
      S_TVALID = 1'b0;
      S_TLAST = 1'b0;
      S_FRAME_LENGTH = {LENGTH_WIDTH{1'b0}};
      S_TDATA = {DATA_WIDTH{1'b0}};
      send_busy = 0;
    end
  endtask

  task automatic send_pattern_frame;
    input integer length;
    input integer seed;
    input integer declared_length;
    integer index;
    begin
      for (index = 0; index < length; index = index + 1) begin
        send_data[index] = pattern_word(seed, index);
      end
      send_loaded_frame(length, declared_length);
    end
  endtask

  task automatic set_m_ready;
    input value;
    begin
      @(negedge CLK);
      M_TREADY = value;
    end
  endtask

  task automatic wait_output_drained;
    integer timeout;
    begin
      timeout = 0;
      while ((OCCUPANCY != 0) && (timeout < 20000)) begin
        @(posedge CLK);
        timeout = timeout + 1;
      end
      check_condition(OCCUPANCY == 0, "output did not drain");
    end
  endtask

  task automatic pulse_status_clear;
    begin
      @(negedge CLK);
      STATUS_CLEAR = 1'b1;
      @(posedge CLK);
      @(negedge CLK);
      STATUS_CLEAR = 1'b0;
    end
  endtask

  always @(posedge CLK) begin
    if (!RST && (M_TVALID && M_TREADY)) begin
      if (out_count >= expected_count) begin
        errors = errors + 1;
        $display("ERROR: unexpected output word %0d data=%08x id=%02x last=%1b",
                 out_count, M_TDATA, M_FRAME_ID, M_TLAST);
      end else begin
        check_condition(M_TDATA === expected_data[out_count],
                        "output data mismatch");
        check_condition(M_FRAME_ID === expected_id[out_count],
                        "output frame id mismatch");
        check_condition(M_TLAST === expected_last[out_count],
                        "output last marker mismatch");
      end

      if ((throughput_id >= 0) && (M_FRAME_ID == throughput_id)) begin
        if ((throughput_previous_cycle >= 0) &&
            (mon_cycle != throughput_previous_cycle + 1)) begin
          errors = errors + 1;
          $display("ERROR: throughput gap for frame %0d at cycle %0d",
                   throughput_id, mon_cycle);
        end
        throughput_previous_cycle = mon_cycle;
      end

      if ((first_latency_id >= 0) &&
          (M_FRAME_ID == first_latency_id) &&
          (input_first_cycle >= 0) &&
          (measured_first_latency < 0)) begin
        measured_first_latency = mon_cycle - input_first_cycle;
        check_condition(measured_first_latency <= 2,
                        "first word latency is at most two cycles");
        $display("FIRST_WORD_LATENCY frame=%0d cycles=%0d",
                 first_latency_id, measured_first_latency);
      end

      out_count = out_count + 1;
    end
    if (!RST && (S_TVALID && S_TREADY) &&
        (first_latency_id >= 0) &&
        (CURRENT_FRAME_ID == first_latency_id) &&
        (input_first_cycle < 0)) begin
      input_first_cycle = mon_cycle;
    end
    mon_cycle = mon_cycle + 1;
  end

  task automatic run_functional;
    integer stall_length;
    reg [DATA_WIDTH-1:0] duplicate_word;
    begin
      M_TREADY = 1'b1;
      duplicate_word = 32'hC0FF_EE00;

      send_data[0] = 32'h1111_1111;
      send_data[1] = 32'h2222_2222;
      send_data[2] = duplicate_word;
      expect_word(32'h1111_1111, 8'd1, 1'b0);
      expect_word(32'h2222_2222, 8'd1, 1'b0);
      expect_word(duplicate_word, 8'd1, 1'b1);
      send_loaded_frame(3, 3);
      wait_output_drained();

      send_data[0] = duplicate_word;
      send_data[1] = 32'h3333_3333;
      send_data[2] = 32'h4444_4444;
      expect_word(duplicate_word, 8'd2, 1'b0);
      expect_word(32'h3333_3333, 8'd2, 1'b0);
      expect_word(32'h4444_4444, 8'd2, 1'b1);
      send_loaded_frame(3, 3);
      wait_output_drained();

      check_condition(FREE_WORDS == DEPTH, "free words after drained frames");

      set_m_ready(1'b0);
      expect_pattern_frame(DEPTH, 8'd3, 32'h0000_0100);
      send_pattern_frame(DEPTH, 32'h0000_0100, DEPTH);
      check_condition(OCCUPANCY == DEPTH, "exact depth frame filled FIFO");
      check_condition(S_TREADY == 1'b0, "full FIFO deasserts ready");
      check_condition(FREE_WORDS == 0, "zero free words at exact capacity");

      set_m_ready(1'b1);
      wait_output_drained();
      check_condition(FREE_WORDS == DEPTH,
                      "free space is restored after exact frame");
      check_condition(out_count == 2 * 3 + DEPTH,
                      "exact depth frame output count");

      stall_length = DEPTH + 4;
      expect_pattern_frame(stall_length, 8'd4, 32'h0000_0200);
      send_stall_frame(stall_length, 32'h0000_0200, DEPTH);
      wait_output_drained();

      throughput_id = 8'd5;
      throughput_previous_cycle = -1;
      first_latency_id = 8'd5;
      input_first_cycle = -1;
      measured_first_latency = -1;
      expect_pattern_frame(16, 8'd5, 32'h0000_0300);
      send_pattern_frame(16, 32'h0000_0300, 16);
      wait_output_drained();
      throughput_id = -1;
      first_latency_id = -1;
      check_condition(measured_first_latency >= 0,
                      "first-word latency was measured");

      check_condition(out_count == 2 * 3 + DEPTH + stall_length + 16,
                      "functional output count");
    end
  endtask

  task automatic send_stall_frame;
    input integer length;
    input integer seed;
    input integer stall_index;
    integer index;
    begin
      M_TREADY = 1'b0;
      for (index = 0; index < length; index = index + 1) begin
        send_data[index] = pattern_word(seed, index);
      end

      for (index = 0; index < stall_index; index = index + 1) begin
        @(negedge CLK);
        S_TVALID = 1'b1;
        S_TDATA = send_data[index];
        S_TLAST = 1'b0;
        S_FRAME_LENGTH = length[LENGTH_WIDTH-1:0];
        @(posedge CLK);
        while (S_TREADY !== 1'b1) begin
          @(posedge CLK);
        end
      end

      @(negedge CLK);
      S_TVALID = 1'b1;
      S_TDATA = send_data[stall_index];
      S_TLAST = 1'b0;
      S_FRAME_LENGTH = length[LENGTH_WIDTH-1:0];
      @(posedge CLK);
      repeat (8) @(posedge CLK);

      check_condition(OCCUPANCY == DEPTH, "stall filled physical storage");
      check_condition(S_TVALID === 1'b1, "stalled source remains valid");
      check_condition(S_TREADY === 1'b0, "stalled sink applies backpressure");
      check_condition(S_TLAST === 1'b0, "stall occurs before frame tail");
      check_condition(S_TDATA === pattern_word(seed, stall_index),
                      "stalled word and ownership remain stable");

      @(negedge CLK);
      M_TREADY = 1'b1;
      @(posedge CLK);
      while (S_TREADY !== 1'b1) begin
        @(posedge CLK);
      end

      for (index = stall_index + 1; index < length; index = index + 1) begin
        @(negedge CLK);
        S_TVALID = 1'b1;
        S_TDATA = send_data[index];
        S_TLAST = (index == length - 1);
        S_FRAME_LENGTH = length[LENGTH_WIDTH-1:0];
        @(posedge CLK);
        while (S_TREADY !== 1'b1) begin
          @(posedge CLK);
        end
      end

      @(negedge CLK);
      S_TVALID = 1'b0;
      S_TLAST = 1'b0;
      S_FRAME_LENGTH = {LENGTH_WIDTH{1'b0}};
      S_TDATA = {DATA_WIDTH{1'b0}};
    end
  endtask

  task automatic run_early_end;
    begin
      M_TREADY = 1'b1;

      expect_pattern_frame(4, 8'd1, 32'h0000_0010);
      send_pattern_frame(4, 32'h0000_0010, 4);
      check_condition(STATUS_CODE == CODE_OK, "minimum-length frame accepted");
      check_condition(EARLY_END === 1'b0, "good frame has no early status");
      pulse_status_clear();

      expect_pattern_frame(2, 8'd2, 32'h0000_0020);
      send_pattern_frame(2, 32'h0000_0020, 2);
      check_condition(EARLY_END === 1'b1, "early termination latched");
      check_condition(STATUS_CODE == 3'd1, "early termination code");
      check_condition(STATUS_LENGTH == 2, "early frame length");
      check_condition(STATUS_FRAME_ID == 8'd2, "early frame id");
      check_condition(LENGTH_TOO_LONG === 1'b0, "early is not too long");
      check_condition(NO_SPACE === 1'b0, "early is not no space");
      pulse_status_clear();

      expect_pattern_frame(4, 8'd3, 32'h0000_0030);
      send_pattern_frame(4, 32'h0000_0030, 4);
      check_condition(STATUS_CODE == CODE_OK, "legal frame after early error");
      check_condition(EARLY_END === 1'b0, "early latch cleared for recovery");
      check_condition(STATUS_FRAME_ID == 8'd3, "next frame id continues");
      wait_output_drained();
      check_condition(out_count == 10, "early test output count");
    end
  endtask

  task automatic run_length_too_long;
    begin
      M_TREADY = 1'b1;

      expect_pattern_frame(MAX_FRAME_WORDS, 8'd1, 32'h0000_0040);
      send_pattern_frame(MAX_FRAME_WORDS, 32'h0000_0040, MAX_FRAME_WORDS);
      check_condition(STATUS_CODE == CODE_OK, "maximum-length frame accepted");
      check_condition(LENGTH_TOO_LONG === 1'b0, "maximum length is legal");
      pulse_status_clear();

      expect_pattern_frame(MAX_FRAME_WORDS + 2, 8'd2, 32'h0000_0050);
      send_pattern_frame(MAX_FRAME_WORDS + 2, 32'h0000_0050,
                         MAX_FRAME_WORDS);
      check_condition(LENGTH_TOO_LONG === 1'b1, "overlong frame latched");
      check_condition(STATUS_CODE == 3'd2, "too-long code");
      check_condition(STATUS_LENGTH == MAX_FRAME_WORDS + 2,
                      "overlong actual length");
      check_condition(STATUS_FRAME_ID == 8'd2, "overlong frame id");
      check_condition(EARLY_END === 1'b0, "overlong is not early");
      check_condition(NO_SPACE === 1'b0, "overlong is not no space");
      pulse_status_clear();

      expect_pattern_frame(3, 8'd3, 32'h0000_0060);
      send_pattern_frame(3, 32'h0000_0060, 3);
      check_condition(STATUS_CODE == CODE_OK, "legal frame after long error");
      check_condition(LENGTH_TOO_LONG === 1'b0, "long latch cleared");
      wait_output_drained();
      check_condition(out_count == MAX_FRAME_WORDS + (MAX_FRAME_WORDS + 2) + 3,
                      "long test output count");
    end
  endtask

  task automatic run_no_space;
    begin
      M_TREADY = 1'b0;

      expect_pattern_frame(DEPTH, 8'd1, 32'h0000_0070);
      send_pattern_frame(DEPTH, 32'h0000_0070, DEPTH);
      check_condition(OCCUPANCY == DEPTH, "holder occupies physical capacity");
      check_condition(M_TVALID === 1'b1, "blocked holder remains at output");
      check_condition(M_FRAME_ID == 8'd1, "holder ownership preserved");
      check_condition(M_TLAST === 1'b0, "holder first output is not tail");

      send_data[0] = 32'hBADC_0DE0;
      send_loaded_frame(1, 1);
      check_condition(NO_SPACE === 1'b1, "insufficient space latched");
      check_condition(STATUS_CODE == 3'd3, "no-space code");
      check_condition(STATUS_FRAME_ID == 8'd2, "rejected frame id");
      check_condition(STATUS_LENGTH == 1, "rejected length recorded");
      check_condition(OCCUPANCY == DEPTH, "rejected word did not overwrite");
      check_condition(M_FRAME_ID == 8'd1, "old ownership unchanged");
      pulse_status_clear();

      set_m_ready(1'b1);
      wait_output_drained();
      check_condition(out_count == DEPTH, "only holder reached output");

      expect_pattern_frame(3, 8'd3, 32'h0000_0080);
      send_pattern_frame(3, 32'h0000_0080, 3);
      check_condition(STATUS_CODE == CODE_OK, "legal frame after space reject");
      check_condition(NO_SPACE === 1'b0, "space latch cleared");
      check_condition(STATUS_FRAME_ID == 8'd3, "new legal frame id");
      wait_output_drained();
      check_condition(out_count == DEPTH + 3, "space recovery output count");
    end
  endtask

  initial begin
    repeat (8) @(posedge CLK);
    RST = 1'b0;
    repeat (4) @(posedge CLK);

    case (TEST_CASE)
      0: run_functional();
      1: run_early_end();
      2: run_length_too_long();
      3: run_no_space();
      default: begin
        errors = errors + 1;
        $display("ERROR: unknown TEST_CASE %0d", TEST_CASE);
      end
    endcase

    repeat (20) @(posedge CLK);
    wait_output_drained();

    if ((out_count != expected_count) || (errors != 0)) begin
      $display("AXI_FRAME_ACCEPTOR_TEST_FAILED case=%0d depth=%0d checks=%0d errors=%0d out=%0d expected=%0d",
               TEST_CASE, DEPTH, checks, errors, out_count, expected_count);
      $finish(1);
    end

    $display("AXI_FRAME_ACCEPTOR_TEST_PASSED case=%0d depth=%0d checks=%0d words=%0d",
             TEST_CASE, DEPTH, checks, out_count);
    $finish(0);
  end

  initial begin
    #2_000_000;
    $display("AXI_FRAME_ACCEPTOR_TEST_TIMEOUT case=%0d depth=%0d", TEST_CASE, DEPTH);
    $finish(2);
  end

endmodule
