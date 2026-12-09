

module top
(
  input CLK,
  input RST,
  input tj_left_valid,
  output tj_left_ready,
  input [8-1:0] tj_left_tag,
  input [8-1:0] tj_left_data,
  output tj_left_error,
  input tj_right_valid,
  output tj_right_ready,
  input [8-1:0] tj_right_tag,
  input [8-1:0] tj_right_data,
  output tj_right_error,
  output tj_out_valid,
  input tj_out_ready,
  output [8-1:0] tj_out_tag,
  output [8-1:0] tj_out_left_data,
  output [8-1:0] tj_out_right_data,
  output [16-1:0] tj_out_data,
  output [2-1:0] tj_out_count,
  output [3-1:0] tj_occupancy,
  input tj_cancel_valid,
  input [8-1:0] tj_cancel_tag,
  input [2-1:0] tj_cancel_side
);

  reg tj_left_mem_valid_0;
  reg tj_left_mem_valid_1;
  reg [8-1:0] tj_left_mem_tag_0;
  reg [8-1:0] tj_left_mem_tag_1;
  reg [8-1:0] tj_left_mem_data_0;
  reg [8-1:0] tj_left_mem_data_1;
  reg tj_right_mem_valid_0;
  reg tj_right_mem_valid_1;
  reg [8-1:0] tj_right_mem_tag_0;
  reg [8-1:0] tj_right_mem_tag_1;
  reg [8-1:0] tj_right_mem_data_0;
  reg [8-1:0] tj_right_mem_data_1;
  reg [8-1:0] tj_out_mem_tag_0;
  reg [8-1:0] tj_out_mem_tag_1;
  reg [8-1:0] tj_out_mem_left_data_0;
  reg [8-1:0] tj_out_mem_left_data_1;
  reg [8-1:0] tj_out_mem_right_data_0;
  reg [8-1:0] tj_out_mem_right_data_1;
  reg [2-1:0] tj_out_head;
  reg [2-1:0] tj_out_tail;
  reg [2-1:0] tj_out_entries;
  wire [2-1:0] tj_left_count;
  wire [2-1:0] tj_right_count;
  assign tj_left_count = 2'd0 + tj_left_mem_valid_0 + tj_left_mem_valid_1;
  assign tj_right_count = 2'd0 + tj_right_mem_valid_0 + tj_right_mem_valid_1;
  assign tj_occupancy = tj_left_count + tj_right_count;
  wire tj_left_accept;
  wire tj_right_accept;
  assign tj_left_accept = (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_out_entries < 2 : 
                          (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? tj_out_entries < 2 : (tj_out_entries < 2) || tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)) && (tj_right_count < 2) : 
                          (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)) && (tj_left_count < 2) : tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)) && (tj_left_count < 2);
  assign tj_right_accept = (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_out_entries < 2 : 
                           (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? 0 : tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)) && (tj_right_count < 2) : 
                           (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? (tj_out_entries < 2) || tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)) && (tj_left_count < 2) : tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)) && (tj_right_count < 2);
  assign tj_left_ready = tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag) || tj_left_accept;
  assign tj_right_ready = tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag) || tj_right_accept;
  assign tj_left_error = tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag);
  assign tj_right_error = tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag);
  wire tj_cancel_left;
  wire tj_cancel_right;
  wire tj_cancel_out;
  assign tj_cancel_left = tj_cancel_valid && ((tj_cancel_side == 0) || (tj_cancel_side == 2));
  assign tj_cancel_right = tj_cancel_valid && ((tj_cancel_side == 1) || (tj_cancel_side == 2));
  assign tj_cancel_out = tj_cancel_valid && (tj_cancel_side == 2);
  assign tj_out_valid = tj_out_entries > 0;
  assign tj_out_count = tj_out_entries;
  assign tj_out_tag = (tj_out_head == 0)? tj_out_mem_tag_0 : tj_out_mem_tag_1;
  assign tj_out_left_data = (tj_out_head == 0)? tj_out_mem_left_data_0 : tj_out_mem_left_data_1;
  assign tj_out_right_data = (tj_out_head == 0)? tj_out_mem_right_data_0 : tj_out_mem_right_data_1;
  assign tj_out_data = { (tj_out_head == 0)? tj_out_mem_left_data_0 : tj_out_mem_left_data_1, (tj_out_head == 0)? tj_out_mem_right_data_0 : tj_out_mem_right_data_1 };

  always @(posedge CLK) begin
    if(RST) begin
      tj_left_mem_valid_0 <= 0;
      tj_right_mem_valid_0 <= 0;
      tj_left_mem_tag_0 <= 0;
      tj_left_mem_data_0 <= 0;
      tj_right_mem_tag_0 <= 0;
      tj_right_mem_data_0 <= 0;
      tj_left_mem_valid_1 <= 0;
      tj_right_mem_valid_1 <= 0;
      tj_left_mem_tag_1 <= 0;
      tj_left_mem_data_1 <= 0;
      tj_right_mem_tag_1 <= 0;
      tj_right_mem_data_1 <= 0;
      tj_out_mem_tag_0 <= 0;
      tj_out_mem_left_data_0 <= 0;
      tj_out_mem_right_data_0 <= 0;
      tj_out_mem_tag_1 <= 0;
      tj_out_mem_left_data_1 <= 0;
      tj_out_mem_right_data_1 <= 0;
      tj_out_tail <= 0;
      tj_out_head <= 0;
      tj_out_entries <= 0;
    end else begin
      if(tj_cancel_left && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_cancel_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_cancel_tag)) && (((tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_cancel_tag))? 2'd0 : 
      (tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_cancel_tag))? 2'd1 : 2'd1) == 0)) begin
        tj_left_mem_valid_0 <= 0;
      end 
      if(tj_cancel_right && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_cancel_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_cancel_tag)) && (((tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_cancel_tag))? 2'd0 : 
      (tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_cancel_tag))? 2'd1 : 2'd1) == 0)) begin
        tj_right_mem_valid_0 <= 0;
      end 
      if(!(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && !(tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))) && (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))) && tj_right_accept && (((tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag))? 2'd0 : 
      (tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))? 2'd1 : 2'd1) == 0)) begin
        tj_left_mem_valid_0 <= 0;
      end 
      if(!(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))) && tj_left_accept && (((tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag))? 2'd0 : 
      (tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))? 2'd1 : 2'd1) == 0)) begin
        tj_right_mem_valid_0 <= 0;
      end 
      if(tj_left_accept && !(tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))) && !(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && tj_left_accept && (((!tj_left_mem_valid_0)? 2'd0 : 
      (!tj_left_mem_valid_1)? 2'd1 : 2'd1) == 0)) begin
        tj_left_mem_valid_0 <= 1;
        tj_left_mem_tag_0 <= tj_left_tag;
        tj_left_mem_data_0 <= tj_left_data;
      end 
      if(tj_right_accept && !(tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))) && !(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && tj_right_accept && (((!tj_right_mem_valid_0)? 2'd0 : 
      (!tj_right_mem_valid_1)? 2'd1 : 2'd1) == 0)) begin
        tj_right_mem_valid_0 <= 1;
        tj_right_mem_tag_0 <= tj_right_tag;
        tj_right_mem_data_0 <= tj_right_data;
      end 
      if(tj_cancel_left && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_cancel_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_cancel_tag)) && (((tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_cancel_tag))? 2'd0 : 
      (tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_cancel_tag))? 2'd1 : 2'd1) == 1)) begin
        tj_left_mem_valid_1 <= 0;
      end 
      if(tj_cancel_right && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_cancel_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_cancel_tag)) && (((tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_cancel_tag))? 2'd0 : 
      (tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_cancel_tag))? 2'd1 : 2'd1) == 1)) begin
        tj_right_mem_valid_1 <= 0;
      end 
      if(!(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && !(tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))) && (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))) && tj_right_accept && (((tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag))? 2'd0 : 
      (tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))? 2'd1 : 2'd1) == 1)) begin
        tj_left_mem_valid_1 <= 0;
      end 
      if(!(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))) && tj_left_accept && (((tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag))? 2'd0 : 
      (tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))? 2'd1 : 2'd1) == 1)) begin
        tj_right_mem_valid_1 <= 0;
      end 
      if(tj_left_accept && !(tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))) && !(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && tj_left_accept && (((!tj_left_mem_valid_0)? 2'd0 : 
      (!tj_left_mem_valid_1)? 2'd1 : 2'd1) == 1)) begin
        tj_left_mem_valid_1 <= 1;
        tj_left_mem_tag_1 <= tj_left_tag;
        tj_left_mem_data_1 <= tj_left_data;
      end 
      if(tj_right_accept && !(tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))) && !(tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag))) && tj_right_accept && (((!tj_right_mem_valid_0)? 2'd0 : 
      (!tj_right_mem_valid_1)? 2'd1 : 2'd1) == 1)) begin
        tj_right_mem_valid_1 <= 1;
        tj_right_mem_tag_1 <= tj_right_tag;
        tj_right_mem_data_1 <= tj_right_data;
      end 
      if(((tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_accept : 
      (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_accept : 
      (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? tj_right_accept : 0) && (tj_out_tail == 0)) begin
        tj_out_mem_tag_0 <= (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_tag : 
                            (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_tag : tj_right_tag;
        tj_out_mem_left_data_0 <= (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_data : 
                                  (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_data : 
                                  (((tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag))? 2'd0 : 
                                  (tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))? 2'd1 : 2'd1) == 0)? tj_left_mem_data_0 : tj_left_mem_data_1;
        tj_out_mem_right_data_0 <= (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_right_data : 
                                   (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? (((tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag))? 2'd0 : 
                                   (tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))? 2'd1 : 2'd1) == 0)? tj_right_mem_data_0 : tj_right_mem_data_1 : tj_right_data;
      end 
      if(((tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_accept : 
      (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_accept : 
      (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? tj_right_accept : 0) && (tj_out_tail == 1)) begin
        tj_out_mem_tag_1 <= (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_tag : 
                            (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_tag : tj_right_tag;
        tj_out_mem_left_data_1 <= (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_data : 
                                  (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_data : 
                                  (((tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag))? 2'd0 : 
                                  (tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag))? 2'd1 : 2'd1) == 0)? tj_left_mem_data_0 : tj_left_mem_data_1;
        tj_out_mem_right_data_1 <= (tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_right_data : 
                                   (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? (((tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag))? 2'd0 : 
                                   (tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag))? 2'd1 : 2'd1) == 0)? tj_right_mem_data_0 : tj_right_mem_data_1 : tj_right_data;
      end 
      if((tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_accept : 
      (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_accept : 
      (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? tj_right_accept : 0) begin
        tj_out_tail <= (tj_out_tail + 1) % 2;
      end 
      if((tj_out_entries > 0) && tj_out_ready || tj_cancel_out && (tj_out_entries > 0) && (((tj_out_head == 0)? tj_out_mem_tag_0 : tj_out_mem_tag_1) == tj_cancel_tag)) begin
        tj_out_head <= (tj_out_head + 1) % 2;
      end 
      if(((tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_accept : 
      (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_accept : 
      (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? tj_right_accept : 0) && !((tj_out_entries > 0) && tj_out_ready || tj_cancel_out && (tj_out_entries > 0) && (((tj_out_head == 0)? tj_out_mem_tag_0 : tj_out_mem_tag_1) == tj_cancel_tag))) begin
        tj_out_entries <= tj_out_entries + 1;
      end 
      if(((tj_out_entries > 0) && tj_out_ready || tj_cancel_out && (tj_out_entries > 0) && (((tj_out_head == 0)? tj_out_mem_tag_0 : tj_out_mem_tag_1) == tj_cancel_tag)) && !((tj_left_valid && tj_right_valid && (tj_left_tag == tj_right_tag) && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)))? tj_left_accept : 
      (tj_left_valid && !(tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_left_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_left_tag)) && (tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_left_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_left_tag)))? tj_left_accept : 
      (tj_right_valid && !(tj_right_mem_valid_0 && (tj_right_mem_tag_0 == tj_right_tag) || tj_right_mem_valid_1 && (tj_right_mem_tag_1 == tj_right_tag)) && (tj_left_mem_valid_0 && (tj_left_mem_tag_0 == tj_right_tag) || tj_left_mem_valid_1 && (tj_left_mem_tag_1 == tj_right_tag)))? tj_right_accept : 0)) begin
        tj_out_entries <= tj_out_entries - 1;
      end 
    end
  end


endmodule

