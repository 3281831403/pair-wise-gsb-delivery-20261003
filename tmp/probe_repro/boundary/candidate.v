

module candidate
(
  input signed [8-1:0] s,
  output signed [4-1:0] q,
  output [1-1:0] exact,
  output [1-1:0] rounded,
  output [1-1:0] sat
);

  wire signed [8-1:0] fixed_src_0;
  assign fixed_src_0 = $signed(s);
  wire [1-1:0] fixed_sign_1;
  assign fixed_sign_1 = fixed_src_0 < 'sd0;
  wire signed [8-1:0] fixed_mag_2;
  assign fixed_mag_2 = (fixed_sign_1)? ~fixed_src_0 + 'sd1 : fixed_src_0;
  wire signed [8-1:0] fixed_main_3;
  assign fixed_main_3 = fixed_mag_2 >>> 2;
  wire [2-1:0] fixed_frag_4;
  assign fixed_frag_4 = fixed_mag_2 & { 2{ 1'd1 } };
  wire [1-1:0] fixed_lost_5;
  assign fixed_lost_5 = fixed_frag_4 != 2'd0;
  wire [1-1:0] fixed_lsb_6;
  assign fixed_lsb_6 = fixed_main_3 & 1'd1;
  wire [1-1:0] fixed_up_7;
  assign fixed_up_7 = (fixed_frag_4 > 2'd2) || (fixed_frag_4 == 2'd2) && fixed_lsb_6;
  wire signed [8-1:0] fixed_rmag_8;
  assign fixed_rmag_8 = fixed_main_3 + ((fixed_up_7)? 1'd1 : 1'd0);
  wire signed [8-1:0] fixed_round_9;
  assign fixed_round_9 = (fixed_sign_1)? ~fixed_rmag_8 + 'sd1 : fixed_rmag_8;
  wire [1-1:0] fixed_sat_10;
  assign fixed_sat_10 = (fixed_round_9 < -'sd8) || (fixed_round_9 > 'sd7);
  wire signed [4-1:0] fixed_out_11;
  assign fixed_out_11 = (fixed_round_9 < -'sd8)? -4'sd8 : 
                        (fixed_round_9 > 'sd7)? 4'sd7 : fixed_round_9;
  wire [1-1:0] fixed_exact_12;
  assign fixed_exact_12 = !fixed_lost_5 && !fixed_sat_10;
  wire [1-1:0] fixed_roundflag_13;
  assign fixed_roundflag_13 = fixed_lost_5 && !fixed_sat_10;
  assign q = fixed_out_11;
  assign exact = fixed_exact_12;
  assign rounded = fixed_roundflag_13;
  assign sat = fixed_sat_10;

endmodule

