`timescale 1ns/1ps

module axi_stream_frame_acceptor #(
  parameter integer DATA_WIDTH        = 32,
  parameter integer DEPTH             = 8,
  parameter integer MIN_FRAME_WORDS   = 1,
  parameter integer MAX_FRAME_WORDS   = 64,
  parameter integer FRAME_ID_WIDTH    = 8,
  parameter integer COUNT_WIDTH       = 5,
  parameter integer LENGTH_WIDTH      = 16,
  parameter integer FRAME_LENGTH_MODE = 0
) (
  input  wire                          CLK,
  input  wire                          RST,

  input  wire [DATA_WIDTH-1:0]         S_TDATA,
  input  wire                          S_TVALID,
  output wire                          S_TREADY,
  input  wire                          S_TLAST,
  input  wire [LENGTH_WIDTH-1:0]       S_FRAME_LENGTH,

  output wire [DATA_WIDTH-1:0]         M_TDATA,
  output wire                          M_TVALID,
  input  wire                          M_TREADY,
  output wire                          M_TLAST,
  output wire [FRAME_ID_WIDTH-1:0]     M_FRAME_ID,

  output wire [COUNT_WIDTH-1:0]        OCCUPANCY,
  output wire [COUNT_WIDTH-1:0]        FREE_WORDS,
  output wire                          FRAME_ACTIVE,
  output wire [LENGTH_WIDTH-1:0]       FRAME_WORD_COUNT,
  output wire [FRAME_ID_WIDTH-1:0]     CURRENT_FRAME_ID,

  output reg                           STATUS_EVENT,
  output reg  [2:0]                    STATUS_CODE,
  output reg                           STATUS_LATCHED,
  output reg                           EARLY_END,
  output reg                           LENGTH_TOO_LONG,
  output reg                           NO_SPACE,
  output reg  [FRAME_ID_WIDTH-1:0]     STATUS_FRAME_ID,
  output reg  [LENGTH_WIDTH-1:0]       STATUS_LENGTH,
  input  wire                          STATUS_CLEAR,

  output reg                           FRAME_ACCEPTED_EVENT,
  output reg                           FRAME_REJECTED_EVENT
);

  localparam [2:0] CODE_OK         = 3'd0;
  localparam [2:0] CODE_EARLY_END = 3'd1;
  localparam [2:0] CODE_TOO_LONG   = 3'd2;
  localparam [2:0] CODE_NO_SPACE   = 3'd3;

  localparam integer ENTRY_WIDTH = DATA_WIDTH + FRAME_ID_WIDTH + 1;
  localparam [COUNT_WIDTH-1:0] DEPTH_VALUE = DEPTH;
  localparam [COUNT_WIDTH-1:0] DEPTH_MASK = DEPTH_VALUE - 1'b1;
  localparam [LENGTH_WIDTH-1:0] MIN_LENGTH_VALUE = MIN_FRAME_WORDS;
  localparam [LENGTH_WIDTH-1:0] MAX_LENGTH_VALUE = MAX_FRAME_WORDS;

  reg [ENTRY_WIDTH-1:0] storage [0:DEPTH-1];
  reg [COUNT_WIDTH-1:0] write_pointer;
  reg [COUNT_WIDTH-1:0] read_pointer;
  reg [COUNT_WIDTH-1:0] occupancy;

  reg                   in_frame;
  reg                   discard_frame;
  reg [LENGTH_WIDTH-1:0] frame_count;
  reg [LENGTH_WIDTH-1:0] declared_length;
  reg [FRAME_ID_WIDTH-1:0] current_frame_id;
  reg [FRAME_ID_WIDTH-1:0] next_frame_id;
  reg                   frame_early_flag;
  reg                   frame_long_flag;
  reg                   frame_space_flag;

  wire [COUNT_WIDTH-1:0] write_address = write_pointer & DEPTH_MASK;
  wire [COUNT_WIDTH-1:0] read_address  = read_pointer  & DEPTH_MASK;
  wire [ENTRY_WIDTH-1:0] head_entry   = storage[read_address];

  assign M_TDATA     = head_entry[DATA_WIDTH-1:0];
  assign M_TLAST     = head_entry[DATA_WIDTH];
  assign M_FRAME_ID  = head_entry[DATA_WIDTH + 1 +: FRAME_ID_WIDTH];
  assign M_TVALID    = (occupancy != {COUNT_WIDTH{1'b0}});

  assign OCCUPANCY   = occupancy;
  assign FREE_WORDS  = DEPTH_VALUE - occupancy;
  assign FRAME_ACTIVE = in_frame;
  assign FRAME_WORD_COUNT = frame_count;
  assign CURRENT_FRAME_ID = in_frame ? current_frame_id : next_frame_id;

  wire output_handshake = M_TVALID & M_TREADY;
  wire fifo_has_slot    = (occupancy < DEPTH_VALUE);
  wire fifo_can_accept  = fifo_has_slot || output_handshake;

  wire frame_start_beat = S_TVALID && !in_frame;
  wire start_declared_early =
      (FRAME_LENGTH_MODE != 0) && (S_FRAME_LENGTH < MIN_LENGTH_VALUE);
  wire start_declared_long =
      (FRAME_LENGTH_MODE != 0) && (S_FRAME_LENGTH > MAX_LENGTH_VALUE);
  wire start_no_space =
      (FRAME_LENGTH_MODE != 0) && !fifo_can_accept;
  wire start_rejected = frame_start_beat &&
      (start_declared_early || start_declared_long || start_no_space);
  wire frame_rejected = discard_frame || start_rejected;

  assign S_TREADY = frame_rejected ? 1'b1 : fifo_can_accept;

  wire input_handshake = S_TVALID & S_TREADY;
  wire fifo_push       = input_handshake && !frame_rejected;
  wire fifo_pop        = output_handshake;

  wire [LENGTH_WIDTH-1:0] length_after_beat =
      in_frame ? (frame_count + 1'b1) : {{(LENGTH_WIDTH-1){1'b0}}, 1'b1};

  wire frame_end = input_handshake && S_TLAST;
  wire end_early = frame_early_flag ||
      (frame_start_beat && start_declared_early) ||
      (length_after_beat < MIN_LENGTH_VALUE) ||
      ((FRAME_LENGTH_MODE != 0) &&
       (length_after_beat < declared_length));
  wire end_long  = frame_long_flag ||
      (frame_start_beat && start_declared_long) ||
      (length_after_beat > MAX_LENGTH_VALUE);
  wire end_space = frame_space_flag ||
      (frame_start_beat && start_no_space);

  wire [2:0] end_code =
      end_space ? CODE_NO_SPACE :
      end_long  ? CODE_TOO_LONG :
      end_early ? CODE_EARLY_END : CODE_OK;

  wire [FRAME_ID_WIDTH-1:0] ending_frame_id =
      in_frame ? current_frame_id : next_frame_id;

  wire [ENTRY_WIDTH-1:0] write_entry = {
      frame_start_beat ? next_frame_id : current_frame_id,
      S_TLAST,
      S_TDATA
  };

  always @(posedge CLK) begin
    if (RST) begin
      write_pointer          <= {COUNT_WIDTH{1'b0}};
      read_pointer           <= {COUNT_WIDTH{1'b0}};
      occupancy              <= {COUNT_WIDTH{1'b0}};
      in_frame               <= 1'b0;
      discard_frame          <= 1'b0;
      frame_count            <= {LENGTH_WIDTH{1'b0}};
      declared_length        <= {LENGTH_WIDTH{1'b0}};
      current_frame_id       <= {FRAME_ID_WIDTH{1'b0}};
      next_frame_id          <= {{(FRAME_ID_WIDTH-1){1'b0}}, 1'b1};
      frame_early_flag       <= 1'b0;
      frame_long_flag        <= 1'b0;
      frame_space_flag       <= 1'b0;

      STATUS_EVENT           <= 1'b0;
      STATUS_CODE            <= CODE_OK;
      STATUS_LATCHED         <= 1'b0;
      EARLY_END              <= 1'b0;
      LENGTH_TOO_LONG        <= 1'b0;
      NO_SPACE               <= 1'b0;
      STATUS_FRAME_ID        <= {FRAME_ID_WIDTH{1'b0}};
      STATUS_LENGTH          <= {LENGTH_WIDTH{1'b0}};
      FRAME_ACCEPTED_EVENT   <= 1'b0;
      FRAME_REJECTED_EVENT   <= 1'b0;
    end else if (STATUS_CLEAR) begin
      STATUS_EVENT           <= 1'b0;
      STATUS_CODE            <= CODE_OK;
      STATUS_LATCHED         <= 1'b0;
      EARLY_END              <= 1'b0;
      LENGTH_TOO_LONG        <= 1'b0;
      NO_SPACE               <= 1'b0;
      STATUS_FRAME_ID        <= {FRAME_ID_WIDTH{1'b0}};
      STATUS_LENGTH          <= {LENGTH_WIDTH{1'b0}};
      FRAME_ACCEPTED_EVENT   <= 1'b0;
      FRAME_REJECTED_EVENT   <= 1'b0;
    end else begin
      STATUS_EVENT         <= frame_end;
      FRAME_ACCEPTED_EVENT <= frame_end && (end_code == CODE_OK);
      FRAME_REJECTED_EVENT <= frame_end && (end_code != CODE_OK);

      if (fifo_push) begin
        storage[write_address] <= write_entry;
        write_pointer          <= write_pointer + 1'b1;
      end

      if (fifo_push && fifo_pop) begin
        occupancy <= occupancy;
      end else if (fifo_push) begin
        occupancy <= occupancy + 1'b1;
      end else if (fifo_pop) begin
        occupancy <= occupancy - 1'b1;
      end

      if (fifo_pop) begin
        read_pointer <= read_pointer + 1'b1;
      end

      if (input_handshake) begin
        if (frame_start_beat) begin
          frame_count         <= 1'b1;
          declared_length     <= S_FRAME_LENGTH;
          current_frame_id    <= next_frame_id;
          frame_early_flag    <= start_declared_early;
          frame_long_flag     <= start_declared_long;
          frame_space_flag    <= start_no_space;
          discard_frame       <= start_rejected && !S_TLAST;

          if (S_TLAST) begin
            in_frame      <= 1'b0;
            discard_frame <= 1'b0;
            next_frame_id <= next_frame_id + 1'b1;
          end else begin
            in_frame <= 1'b1;
          end
        end else begin
          frame_count <= frame_count + 1'b1;
          if (length_after_beat > MAX_LENGTH_VALUE) begin
            frame_long_flag <= 1'b1;
          end

          if (S_TLAST) begin
            in_frame      <= 1'b0;
            discard_frame <= 1'b0;
            next_frame_id <= next_frame_id + 1'b1;
          end
        end
      end

      if (frame_end) begin
        STATUS_CODE     <= end_code;
        STATUS_FRAME_ID <= ending_frame_id;
        STATUS_LENGTH   <= length_after_beat;

        if (end_early) begin
          EARLY_END <= 1'b1;
        end
        if (end_long) begin
          LENGTH_TOO_LONG <= 1'b1;
        end
        if (end_space) begin
          NO_SPACE <= 1'b1;
        end
        if (end_code != CODE_OK) begin
          STATUS_LATCHED <= 1'b1;
        end
      end
    end
  end

endmodule
