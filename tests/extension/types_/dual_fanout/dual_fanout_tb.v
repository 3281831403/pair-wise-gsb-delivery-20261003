`timescale 1ns/1ps

module dual_fanout_completion_pipe #(
  parameter integer WIDTH = 8,
  parameter integer LATENCY = 2
)(
  input clk,
  input rst,
  input handshake,
  input [WIDTH-1:0] seq,
  output reg done,
  output reg [WIDTH-1:0] done_seq
);
  reg [WIDTH-1:0] pipe_seq [0:LATENCY-1];
  reg [LATENCY-1:0] valid;
  integer index;

  always @(posedge clk) begin
    if (rst) begin
      valid <= {LATENCY{1'b0}};
      done <= 1'b0;
      done_seq <= {WIDTH{1'b0}};
      for (index = 0; index < LATENCY; index = index + 1)
        pipe_seq[index] <= {WIDTH{1'b0}};
    end else begin
      done <= valid[LATENCY-1];
      done_seq <= pipe_seq[LATENCY-1];
      valid <= {valid[LATENCY-2:0], handshake};
      pipe_seq[0] <= seq;
      for (index = 1; index < LATENCY; index = index + 1)
        pipe_seq[index] <= pipe_seq[index-1];
    end
  end
endmodule

module dual_fanout_replay_scenario #(
  parameter integer ITEMS = 40,
  parameter integer BURST = 24
)(
  input clk,
  input rst,
  output reg done
);
  function [31:0] pattern_value;
    input integer index;
    begin
      pattern_value = 32'h0000_0100 + (index % 6);
    end
  endfunction

  reg s_valid = 1'b0;
  reg [31:0] s_data = 32'b0;
  wire s_ready;
  wire backpressure;
  wire blocked_by_fast;
  wire blocked_by_slow;
  wire [7:0] blocked_seq;

  reg fast_enable = 1'b1;
  reg fast_ready = 1'b1;
  wire fast_valid;
  wire [31:0] fast_data;
  wire [7:0] fast_seq;
  wire fast_done;
  wire [7:0] fast_done_seq;

  reg slow_enable = 1'b1;
  reg slow_ready = 1'b1;
  wire slow_valid;
  wire [31:0] slow_data;
  wire [7:0] slow_seq;
  wire slow_done;
  wire [7:0] slow_done_seq;

  dual_fanout dut (
    .CLK(clk), .RST(rst),
    .s_valid(s_valid), .s_data(s_data), .s_ready(s_ready),
    .fast_enable(fast_enable), .fast_ready(fast_ready),
    .fast_valid(fast_valid), .fast_data(fast_data), .fast_seq(fast_seq),
    .fast_done(fast_done), .fast_done_seq(fast_done_seq),
    .slow_enable(slow_enable), .slow_ready(slow_ready),
    .slow_valid(slow_valid), .slow_data(slow_data), .slow_seq(slow_seq),
    .slow_done(slow_done), .slow_done_seq(slow_done_seq),
    .input_count(), .blocked_seq(blocked_seq), .backpressure(backpressure),
    .blocked_by_fast(blocked_by_fast), .blocked_by_slow(blocked_by_slow),
    .fast_queue_full(), .slow_queue_full(),
    .fast_recv_count(), .fast_completed_count(),
    .fast_last_recv_seq(), .fast_last_done_seq(),
    .fast_queue_count(), .fast_pending_count(), .fast_unconsumed_count(),
    .slow_recv_count(), .slow_completed_count(),
    .slow_last_recv_seq(), .slow_last_done_seq(),
    .slow_queue_count(), .slow_pending_count(), .slow_unconsumed_count()
  );

  dual_fanout_completion_pipe #(.WIDTH(8), .LATENCY(2)) fast_completion (
    .clk(clk), .rst(rst),
    .handshake(fast_valid && fast_ready), .seq(fast_seq),
    .done(fast_done), .done_seq(fast_done_seq)
  );
  dual_fanout_completion_pipe #(.WIDTH(8), .LATENCY(2)) slow_completion (
    .clk(clk), .rst(rst),
    .handshake(slow_valid && slow_ready), .seq(slow_seq),
    .done(slow_done), .done_seq(slow_done_seq)
  );

  integer cycle = 0;
  integer source_mon = 0;
  integer fast_mon = 0;
  integer slow_mon = 0;
  integer source_cycle [0:ITEMS-1];
  integer fast_cycle [0:ITEMS-1];
  integer slow_cycle [0:ITEMS-1];
  reg [7:0] fast_seq_mem [0:ITEMS-1];
  reg [31:0] fast_data_mem [0:ITEMS-1];
  reg [7:0] slow_seq_mem [0:ITEMS-1];
  reg [31:0] slow_data_mem [0:ITEMS-1];

  always @(posedge clk) cycle <= cycle + 1;

  always @(posedge clk) begin
    if (!rst) begin
      if (s_valid && s_ready) begin
        source_cycle[source_mon] = cycle;
        source_mon = source_mon + 1;
      end
      if (fast_valid && fast_ready) begin
        fast_seq_mem[fast_mon] = fast_seq;
        fast_data_mem[fast_mon] = fast_data;
        fast_cycle[fast_mon] = cycle;
        fast_mon = fast_mon + 1;
      end
      if (slow_valid && slow_ready) begin
        slow_seq_mem[slow_mon] = slow_seq;
        slow_data_mem[slow_mon] = slow_data;
        slow_cycle[slow_mon] = cycle;
        slow_mon = slow_mon + 1;
      end
    end
  end

  integer source_next = 0;
  reg source_done = 1'b0;
  always @(posedge clk) begin
    if (rst) begin
      s_valid <= 1'b0;
      s_data <= 32'b0;
      source_next <= 0;
      source_done <= 1'b0;
    end else if (!s_valid && !source_done) begin
      if (source_next < ITEMS) begin
        s_data <= pattern_value(source_next);
        s_valid <= 1'b1;
      end
    end else if (s_valid && s_ready) begin
      if (source_next == ITEMS-1) begin
        s_valid <= 1'b0;
        source_done <= 1'b1;
      end else begin
        source_next <= source_next + 1;
        s_data <= pattern_value(source_next + 1);
      end
    end
  end

  reg saw_slow_backpressure = 1'b0;
  reg [7:0] first_blocked_seq = 8'b0;
  reg [31:0] first_blocked_data = 32'b0;
  integer first_blocked_input_count = 0;
  integer first_blocked_cycle = 0;
  integer max_fast_occupancy = 0;
  integer max_slow_occupancy = 0;
  integer fast_drain_count = 0;
  integer index;

  always @(posedge clk) begin
    if (!rst) begin
      if (backpressure && blocked_by_slow && !saw_slow_backpressure) begin
        saw_slow_backpressure <= 1'b1;
        first_blocked_seq <= blocked_seq;
        first_blocked_data <= s_data;
        first_blocked_input_count <= dut.input_count;
        first_blocked_cycle <= cycle;
      end
      if (dut.fast_occupancy > max_fast_occupancy)
        max_fast_occupancy = dut.fast_occupancy;
      if (dut.slow_occupancy > max_slow_occupancy)
        max_slow_occupancy = dut.slow_occupancy;
    end
  end

  initial begin
    done = 1'b0;
    slow_ready = 1'b1;
    @(negedge rst);

    wait (slow_mon >= 2);
    @(negedge clk);
    slow_ready = 1'b0;
    @(negedge clk);
    slow_ready = 1'b1;

    wait (slow_mon >= 6);
    @(negedge clk);
    slow_ready = 1'b0;
    repeat (BURST) @(negedge clk);
    slow_ready = 1'b1;

    wait (dut.slow_completed_count == ITEMS &&
          dut.fast_completed_count == ITEMS);
    repeat (20) @(posedge clk);

    if (!saw_slow_backpressure) begin
      $display("REPLAY_FAIL: no slow backpressure");
      $fatal(1);
    end
    if (max_slow_occupancy > 8) begin
      $display("REPLAY_FAIL: slow occupancy %0d exceeds depth", max_slow_occupancy);
      $fatal(1);
    end
    if (first_blocked_seq != first_blocked_input_count[7:0]) begin
      $display("REPLAY_FAIL: blocked seq %0d != input count %0d",
               first_blocked_seq, first_blocked_input_count);
      $fatal(1);
    end
    if (first_blocked_input_count >= ITEMS ||
        first_blocked_data !== pattern_value(first_blocked_input_count)) begin
      $display("REPLAY_FAIL: blocked data not exact");
      $fatal(1);
    end

    for (index = 0; index < ITEMS; index = index + 1) begin
      if (fast_seq_mem[index] !== index[7:0] ||
          fast_data_mem[index] !== pattern_value(index)) begin
        $display("REPLAY_FAIL fast index=%0d seq=%0d data=%08x expected=%08x",
                 index, fast_seq_mem[index], fast_data_mem[index], pattern_value(index));
        $fatal(1);
      end
      if (slow_seq_mem[index] !== index[7:0] ||
          slow_data_mem[index] !== pattern_value(index)) begin
        $display("REPLAY_FAIL slow index=%0d seq=%0d data=%08x expected=%08x",
                 index, slow_seq_mem[index], slow_data_mem[index], pattern_value(index));
        $fatal(1);
      end
    end

    if (dut.input_count != ITEMS ||
        dut.fast_recv_count != ITEMS || dut.slow_recv_count != ITEMS ||
        dut.fast_completed_count != ITEMS || dut.slow_completed_count != ITEMS ||
        dut.fast_queue_count != 0 || dut.slow_queue_count != 0 ||
        dut.fast_pending_count != 0 || dut.slow_pending_count != 0 ||
        dut.fast_unconsumed_count != 0 || dut.slow_unconsumed_count != 0 ||
        dut.fast_last_recv_seq != ITEMS-1 || dut.slow_last_recv_seq != ITEMS-1 ||
        dut.fast_last_done_seq != ITEMS-1 || dut.slow_last_done_seq != ITEMS-1) begin
      $display("REPLAY_FAIL: final counters input=%0d fr=%0d sr=%0d fc=%0d sc=%0d fq=%0d sq=%0d fp=%0d sp=%0d fu=%0d su=%0d",
               dut.input_count, dut.fast_recv_count, dut.slow_recv_count,
               dut.fast_completed_count, dut.slow_completed_count,
               dut.fast_queue_count, dut.slow_queue_count,
               dut.fast_pending_count, dut.slow_pending_count,
               dut.fast_unconsumed_count, dut.slow_unconsumed_count);
      $fatal(1);
    end

    $display("METRIC_REPLAY items=%0d burst=%0d first_blocked_seq=%0d first_blocked_cycle=%0d max_fast_occupancy=%0d max_slow_occupancy=%0d",
             ITEMS, BURST, first_blocked_seq, first_blocked_cycle,
             max_fast_occupancy, max_slow_occupancy);
    $display("REPLAY_PASS");
    done = 1'b1;
  end

  initial begin
    wait (saw_slow_backpressure);
    repeat (8) @(posedge clk);
    fast_drain_count = dut.fast_recv_count;
    if (dut.fast_recv_count != dut.input_count) begin
      $display("REPLAY_FAIL: fast did not drain delivered items: recv=%0d input=%0d",
               dut.fast_recv_count, dut.input_count);
      $fatal(1);
    end
  end
endmodule

module dual_fanout_perf_scenario #(parameter integer ITEMS = 64)(
  input clk, input rst, output reg done
);
  function [31:0] pattern_value;
    input integer index;
    begin
      pattern_value = 32'h1234_0000 + index;
    end
  endfunction

  reg s_valid = 1'b0;
  reg [31:0] s_data = 32'b0;
  wire s_ready;

  dual_fanout dut (
    .CLK(clk), .RST(rst),
    .s_valid(s_valid), .s_data(s_data), .s_ready(s_ready),
    .fast_enable(1'b1), .fast_ready(1'b1),
    .fast_valid(), .fast_data(), .fast_seq(),
    .fast_done(1'b0), .fast_done_seq(8'b0),
    .slow_enable(1'b1), .slow_ready(1'b1),
    .slow_valid(), .slow_data(), .slow_seq(),
    .slow_done(1'b0), .slow_done_seq(8'b0)
  );

  integer cycle = 0;
  integer source_mon = 0;
  integer fast_mon = 0;
  integer slow_mon = 0;
  integer source_cycle [0:ITEMS-1];
  integer fast_cycle [0:ITEMS-1];
  integer slow_cycle [0:ITEMS-1];

  always @(posedge clk) cycle <= cycle + 1;

  always @(posedge clk) begin
    if (!rst) begin
      if (s_valid && s_ready) begin
        source_cycle[source_mon] = cycle;
        source_mon = source_mon + 1;
      end
      if (dut.fast_valid && dut.fast_ready) begin
        fast_cycle[fast_mon] = cycle;
        fast_mon = fast_mon + 1;
      end
      if (dut.slow_valid && dut.slow_ready) begin
        slow_cycle[slow_mon] = cycle;
        slow_mon = slow_mon + 1;
      end
    end
  end

  integer source_next = 0;
  reg source_done = 1'b0;
  always @(posedge clk) begin
    if (rst) begin
      s_valid <= 1'b0;
      s_data <= 32'b0;
      source_next <= 0;
      source_done <= 1'b0;
    end else if (!s_valid && !source_done) begin
      if (source_next < ITEMS) begin
        s_data <= pattern_value(source_next);
        s_valid <= 1'b1;
      end
    end else if (s_valid && s_ready) begin
      if (source_next == ITEMS-1) begin
        s_valid <= 1'b0;
        source_done <= 1'b1;
      end
      else begin
        source_next <= source_next + 1;
        s_data <= pattern_value(source_next + 1);
      end
    end
  end

  integer source_span;
  integer fast_span;
  integer slow_span;
  integer max_fast_latency;
  integer max_slow_latency;
  integer index;
  integer latency;

  initial begin
    done = 1'b0;
    wait (dut.input_count == ITEMS &&
          dut.fast_recv_count == ITEMS && dut.slow_recv_count == ITEMS);
    repeat (5) @(posedge clk);

    source_span = source_cycle[ITEMS-1] - source_cycle[0] + 1;
    fast_span = fast_cycle[ITEMS-1] - fast_cycle[0] + 1;
    slow_span = slow_cycle[ITEMS-1] - slow_cycle[0] + 1;
    max_fast_latency = 0;
    max_slow_latency = 0;
    for (index = 0; index < ITEMS; index = index + 1) begin
      latency = fast_cycle[index] - source_cycle[index];
      if (latency > max_fast_latency) max_fast_latency = latency;
      latency = slow_cycle[index] - source_cycle[index];
      if (latency > max_slow_latency) max_slow_latency = latency;
    end

    if (source_span != ITEMS || fast_span != ITEMS || slow_span != ITEMS) begin
      $display("PERF_FAIL: spans source=%0d fast=%0d slow=%0d items=%0d",
               source_span, fast_span, slow_span, ITEMS);
      $fatal(1);
    end
    if (ITEMS * 100 < source_span * 95) begin
      $display("PERF_FAIL: bandwidth ratio too low: %0d/%0d", ITEMS, source_span);
      $fatal(1);
    end
    if (max_fast_latency > 2 || max_slow_latency > 2) begin
      $display("PERF_FAIL: latency fast=%0d slow=%0d", max_fast_latency, max_slow_latency);
      $fatal(1);
    end

    $display("METRIC_PERF items=%0d source_span=%0d fast_span=%0d slow_span=%0d max_fast_latency=%0d max_slow_latency=%0d",
             ITEMS, source_span, fast_span, slow_span,
             max_fast_latency, max_slow_latency);
    $display("PERF_PASS");
    done = 1'b1;
  end
endmodule

module dual_fanout_single_scenario #(parameter integer ITEMS = 32)(
  input clk, input rst, output reg done
);
  function [31:0] pattern_value;
    input integer index;
    begin
      pattern_value = 32'h55AA_0000 + index;
    end
  endfunction

  reg s_valid = 1'b0;
  reg [31:0] s_data = 32'b0;
  wire s_ready;
  wire fast_valid;
  wire [31:0] fast_data;
  wire [7:0] fast_seq;
  wire fast_done;
  wire [7:0] fast_done_seq;

  dual_fanout dut (
    .CLK(clk), .RST(rst),
    .s_valid(s_valid), .s_data(s_data), .s_ready(s_ready),
    .fast_enable(1'b1), .fast_ready(1'b1),
    .fast_valid(fast_valid), .fast_data(fast_data), .fast_seq(fast_seq),
    .fast_done(fast_done), .fast_done_seq(fast_done_seq),
    .slow_enable(1'b0), .slow_ready(1'b0),
    .slow_valid(), .slow_data(), .slow_seq(),
    .slow_done(1'b0), .slow_done_seq(8'b0)
  );

  dual_fanout_completion_pipe #(.WIDTH(8), .LATENCY(2)) completion (
    .clk(clk), .rst(rst),
    .handshake(fast_valid), .seq(fast_seq),
    .done(fast_done), .done_seq(fast_done_seq)
  );

  integer cycle = 0;
  integer fast_mon = 0;
  integer fast_cycle [0:ITEMS-1];
  reg [7:0] fast_seq_mem [0:ITEMS-1];
  reg [31:0] fast_data_mem [0:ITEMS-1];
  reg final_unconsumed = 0;
  integer index;
  integer span;
  integer max_latency;
  integer interval;

  always @(posedge clk) cycle <= cycle + 1;

  always @(posedge clk) begin
    if (!rst && fast_valid) begin
      fast_seq_mem[fast_mon] = fast_seq;
      fast_data_mem[fast_mon] = fast_data;
      fast_cycle[fast_mon] = cycle;
      fast_mon = fast_mon + 1;
    end
  end

  integer source_next = 0;
  reg source_done = 1'b0;
  always @(posedge clk) begin
    if (rst) begin
      s_valid <= 1'b0;
      s_data <= 32'b0;
      source_next <= 0;
      source_done <= 1'b0;
    end else if (!s_valid && !source_done) begin
      if (source_next < ITEMS) begin
        s_data <= pattern_value(source_next);
        s_valid <= 1'b1;
      end
    end else if (s_valid && s_ready) begin
      if (source_next == ITEMS-1) begin
        s_valid <= 1'b0;
        source_done <= 1'b1;
      end
      else begin
        source_next <= source_next + 1;
        s_data <= pattern_value(source_next + 1);
      end
    end
  end

  initial begin
    done = 1'b0;
    wait (dut.fast_completed_count == ITEMS);
    repeat (10) @(posedge clk);

    span = fast_cycle[ITEMS-1] - fast_cycle[0] + 1;
    max_latency = 0;
    for (index = 0; index < ITEMS; index = index + 1) begin
      if (fast_seq_mem[index] !== index[7:0] ||
          fast_data_mem[index] !== pattern_value(index)) begin
        $display("SINGLE_FAIL data index=%0d seq=%0d", index, fast_seq_mem[index]);
        $fatal(1);
      end
    end
    for (index = 1; index < ITEMS; index = index + 1) begin
      interval = fast_cycle[index] - fast_cycle[index-1];
      if (interval > max_latency) max_latency = interval;
      if (interval != 1) begin
        $display("SINGLE_FAIL: non-consecutive receive at %0d interval=%0d",
                 index, interval);
        $fatal(1);
      end
    end

    if (span != ITEMS) begin
      $display("SINGLE_FAIL span=%0d items=%0d", span, ITEMS);
      $fatal(1);
    end
    if (dut.slow_recv_count != 0 || dut.slow_completed_count != 0 ||
        dut.slow_queue_count != 0 || dut.slow_unconsumed_count != 0) begin
      $display("SINGLE_FAIL slow side active");
      $fatal(1);
    end
    if (dut.fast_queue_count != 0 || dut.fast_pending_count != 0 ||
        dut.fast_unconsumed_count != 0) begin
      $display("SINGLE_FAIL final unconsumed=%0d pending=%0d queue=%0d",
               dut.fast_unconsumed_count, dut.fast_pending_count, dut.fast_queue_count);
      $fatal(1);
    end
    final_unconsumed = dut.fast_unconsumed_count[0];
    $display("METRIC_SINGLE items=%0d span=%0d max_interval=%0d fast_unconsumed=%0d slow_recv=%0d",
             ITEMS, span, max_latency, dut.fast_unconsumed_count, dut.slow_recv_count);
    $display("SINGLE_PASS");
    done = 1'b1;
  end
endmodule

module dual_fanout_tb;
  reg clk = 1'b0;
  reg rst = 1'b1;
  wire replay_done;
  wire perf_done;
  wire single_done;

  always #5 clk = ~clk;

  initial begin
    repeat (20) @(posedge clk);
    rst = 1'b0;
  end

  dual_fanout_replay_scenario replay_scenario (
    .clk(clk), .rst(rst), .done(replay_done));
  dual_fanout_perf_scenario perf_scenario (
    .clk(clk), .rst(rst), .done(perf_done));
  dual_fanout_single_scenario single_scenario (
    .clk(clk), .rst(rst), .done(single_done));

  initial begin
    #1_000_000;
    $display("WATCHDOG_FAIL");
    $fatal(1);
  end

  initial begin
    wait (replay_done && perf_done && single_done);
    repeat (5) @(posedge clk);
    $display("TEST_PASS");
    $finish;
  end
endmodule
