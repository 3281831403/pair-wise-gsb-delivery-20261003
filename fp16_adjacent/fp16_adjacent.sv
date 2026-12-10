// Half-precision (IEEE 754 binary16) adjacent-code walker.
//
// Direction:
//   dir = 1'b1 : move toward +infinity
//   dir = 1'b0 : move toward -infinity
//
// The comparable codes are ordered as one contiguous rank sequence:
//   -Inf(0xFC00) ... -0(0x8000), +0(0x0000) ... +Inf(0x7C00)
// The two zero encodings are separate adjacent nodes.  This keeps the
// sign/direction crossing visible in the waveform even though both decode to
// numerical zero.  NaN encodings are unordered and are passed through
// unchanged with FP16_STATUS_UNORDERED.  Moving outward from an infinity
// endpoint holds that payload and reports FP16_STATUS_AT_END.

`timescale 1ns/1ps

module fp16_adjacent_core (
  input  wire [15:0] code,
  input  wire        dir,
  output reg  [15:0] next_code,
  output reg  [1:0]  status
);

  localparam [1:0] FP16_STATUS_OK         = 2'd0;
  localparam [1:0] FP16_STATUS_AT_END   = 2'd1;
  localparam [1:0] FP16_STATUS_UNORDERED = 2'd2;

  wire        sign        = code[15];
  wire [4:0]  exponent    = code[14:10];
  wire        fraction_nz = |code[9:0];
  wire        is_nan      = (exponent == 5'h1F) && fraction_nz;
  wire        is_inf      = (exponent == 5'h1F) && !fraction_nz;

  reg  [15:0] rank;
  reg  [15:0] next_rank;
  reg         outward_at_end;

  always @* begin
    if (sign)
      rank = 16'hFFFF - code;
    else
      rank = 16'h8000 + code;
  end

  always @* begin
    next_code = code;
    status = FP16_STATUS_OK;
    next_rank = rank;
    outward_at_end = 1'b0;

    if (is_nan) begin
      next_code = code;
      status = FP16_STATUS_UNORDERED;
    end else if (is_inf) begin
      // Positive infinity is the high end; negative infinity is the low end.
      outward_at_end = (dir && !sign) || (!dir && sign);
      if (outward_at_end) begin
        next_code = code;
        status = FP16_STATUS_AT_END;
      end else begin
        if (dir)
          next_rank = rank + 16'd1;
        else
          next_rank = rank - 16'd1;

        if (next_rank >= 16'h8000)
          next_code = next_rank - 16'h8000;
        else
          next_code = 16'hFFFF - next_rank;
        status = FP16_STATUS_OK;
      end
    end else begin
      if (dir)
        next_rank = rank + 16'd1;
      else
        next_rank = rank - 16'd1;

      if (next_rank >= 16'h8000)
        next_code = next_rank - 16'h8000;
      else
        next_code = 16'hFFFF - next_rank;
      status = FP16_STATUS_OK;
    end
  end

endmodule

module fp16_adjacent #(
  parameter integer PIPELINE_STAGES = 3
) (
  input  wire        clk,
  input  wire        rst_n,

  input  wire        s_valid,
  output wire        s_ready,
  input  wire [15:0] s_code,
  input  wire        s_dir,

  output wire        m_valid,
  input  wire        m_ready,
  output wire [15:0] m_code,
  output wire [1:0]  m_status
);

  wire [15:0] core_code;
  wire [1:0]  core_status;

  fp16_adjacent_core u_core (
    .code(s_code),
    .dir(s_dir),
    .next_code(core_code),
    .status(core_status)
  );

  // The default three registers give a fixed, direction-independent pipeline
  // delay.  A blocked output stalls the complete elastic pipeline so the
  // currently exposed code/status pair cannot move.
  reg [15:0] stage_code [0:PIPELINE_STAGES-1];
  reg [1:0]  stage_status [0:PIPELINE_STAGES-1];
  reg        stage_valid [0:PIPELINE_STAGES-1];

  wire output_stall = stage_valid[PIPELINE_STAGES-1] && !m_ready;
  wire pipe_advance = !output_stall;

  assign s_ready = pipe_advance;
  assign m_valid = stage_valid[PIPELINE_STAGES-1];
  assign m_code = stage_code[PIPELINE_STAGES-1];
  assign m_status = stage_status[PIPELINE_STAGES-1];

  integer stage;
  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (stage = 0; stage < PIPELINE_STAGES; stage = stage + 1) begin
        stage_valid[stage] <= 1'b0;
        stage_code[stage] <= 16'h0000;
        stage_status[stage] <= 2'd0;
      end
    end else if (pipe_advance) begin
      for (stage = PIPELINE_STAGES - 1; stage > 0; stage = stage - 1) begin
        stage_valid[stage] <= stage_valid[stage - 1];
        stage_code[stage] <= stage_code[stage - 1];
        stage_status[stage] <= stage_status[stage - 1];
      end

      stage_valid[0] <= s_valid && s_ready;
      stage_code[0] <= core_code;
      stage_status[0] <= core_status;
    end
  end

endmodule
