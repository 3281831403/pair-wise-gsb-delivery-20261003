

module blinkled #
(
  parameter WIDTH = 8
)
(
  input CLK,
  input RST
);

  reg signed [16-1:0] a;
  reg signed [16-1:0] b;
  reg signed [32-1:0] c;
  reg signed [32-1:0] d;
  reg signed [32-1:0] e;
  wire signed [33-1:0] fixed_src_0;
  assign fixed_src_0 = $signed((b - 'sd256));
  wire [1-1:0] fixed_sign_1;
  assign fixed_sign_1 = fixed_src_0 < 'sd0;
  wire signed [33-1:0] fixed_mag_2;
  assign fixed_mag_2 = (fixed_sign_1)? ~fixed_src_0 + 'sd1 : fixed_src_0;
  wire signed [33-1:0] fixed_main_3;
  assign fixed_main_3 = fixed_mag_2 >>> 4;
  wire [4-1:0] fixed_frag_4;
  assign fixed_frag_4 = fixed_mag_2 & { 4{ 1'd1 } };
  wire [1-1:0] fixed_lost_5;
  assign fixed_lost_5 = fixed_frag_4 != 4'd0;
  wire [1-1:0] fixed_lsb_6;
  assign fixed_lsb_6 = fixed_main_3 & 1'd1;
  wire [1-1:0] fixed_up_7;
  assign fixed_up_7 = (fixed_frag_4 > 4'd8) || (fixed_frag_4 == 4'd8) && fixed_lsb_6;
  wire signed [33-1:0] fixed_rmag_8;
  assign fixed_rmag_8 = fixed_main_3 + ((fixed_up_7)? 1'd1 : 1'd0);
  wire signed [33-1:0] fixed_round_9;
  assign fixed_round_9 = (fixed_sign_1)? ~fixed_rmag_8 + 'sd1 : fixed_rmag_8;
  wire [1-1:0] fixed_sat_10;
  assign fixed_sat_10 = (fixed_round_9 < -'sd32768) || (fixed_round_9 > 'sd32767);
  wire signed [16-1:0] fixed_out_11;
  assign fixed_out_11 = (fixed_round_9 < -'sd32768)? -16'sd32768 : 
                        (fixed_round_9 > 'sd32767)? 16'sd32767 : fixed_round_9;
  wire [1-1:0] fixed_exact_12;
  assign fixed_exact_12 = !fixed_lost_5 && !fixed_sat_10;
  wire [1-1:0] fixed_roundflag_13;
  assign fixed_roundflag_13 = fixed_lost_5 && !fixed_sat_10;

  always @(posedge CLK) begin
    if(RST) begin
      a <= 64;
      b <= 'sd1;
      c <= -2048;
      d <= 'sd1;
      e <= 0;
    end else begin
      a <= fixed_out_11;
      b <= a - 'sd16 << 4;
      c <= b[15:0] + 1;
      d <= c + 'sd256;
      e <= e + 'sd65536;
    end
  end


endmodule

