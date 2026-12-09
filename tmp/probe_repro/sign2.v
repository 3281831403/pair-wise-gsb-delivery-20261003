

module t
(

);

  reg signed [16-1:0] a;
  reg signed [16-1:0] b;
  wire [1-1:0] fixed_sign_0;
  assign fixed_sign_0 = (b - 'sd256 < 0) >>> 8;
  wire signed [33-1:0] fixed_mag_1;
  assign fixed_mag_1 = (fixed_sign_0)? ~(b - 'sd256) + 1 : b - 'sd256;
  wire signed [33-1:0] fixed_main_2;
  assign fixed_main_2 = fixed_mag_1 >>> 4;
  wire [4-1:0] fixed_frag_3;
  assign fixed_frag_3 = fixed_mag_1 & { 4{ 1'd1 } };
  wire [1-1:0] fixed_lost_4;
  assign fixed_lost_4 = fixed_frag_3 != 0;
  wire [1-1:0] fixed_lsb_5;
  assign fixed_lsb_5 = fixed_main_2 & 1'd1;
  wire [1-1:0] fixed_up_6;
  assign fixed_up_6 = (fixed_frag_3 > 8) || (fixed_frag_3 == 8) && fixed_lsb_5;
  wire signed [33-1:0] fixed_rmag_7;
  assign fixed_rmag_7 = fixed_main_2 + ((fixed_up_6)? 1'd1 : 1'd0);
  wire signed [33-1:0] fixed_round_8;
  assign fixed_round_8 = (fixed_sign_0)? ~fixed_rmag_7 + 1 : fixed_rmag_7;
  wire [1-1:0] fixed_sat_9;
  assign fixed_sat_9 = (fixed_round_8 < -32768) || (fixed_round_8 > 32767);
  wire signed [16-1:0] fixed_out_10;
  assign fixed_out_10 = (fixed_round_8 < -32768)? -16'sd32768 : 
                        (fixed_round_8 > 32767)? 16'sd32767 : fixed_round_8;
  wire [1-1:0] fixed_exact_11;
  assign fixed_exact_11 = !fixed_lost_4 && !fixed_sat_9;
  wire [1-1:0] fixed_roundflag_12;
  assign fixed_roundflag_12 = fixed_lost_4 && !fixed_sat_9;
  reg signed [16-1:0] o;
  assign o = (fixed_out_10 << 4) << 4;

endmodule

