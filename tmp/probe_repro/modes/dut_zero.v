

module dut_zero
(
  input signed [8-1:0] s,
  output signed [8-1:0] q
);

  wire signed [8-1:0] fixed_src_0;
  assign fixed_src_0 = $signed(s);
  wire [1-1:0] fixed_sign_1;
  assign fixed_sign_1 = fixed_src_0 < 'sd0;
  wire signed [8-1:0] fixed_mag_2;
  assign fixed_mag_2 = (fixed_sign_1)? ~fixed_src_0 + 'sd1 : fixed_src_0;
  wire signed [8-1:0] fixed_main_3;
  assign fixed_main_3 = fixed_mag_2 >>> 1;
  wire [1-1:0] fixed_frag_4;
  assign fixed_frag_4 = fixed_mag_2 & { 1{ 1'd1 } };
  wire [1-1:0] fixed_lost_5;
  assign fixed_lost_5 = fixed_frag_4 != 1'd0;
  wire signed [8-1:0] fixed_rmag_6;
  assign fixed_rmag_6 = fixed_main_3 + ((1'd0)? 1'd1 : 1'd0);
  wire signed [8-1:0] fixed_round_7;
  assign fixed_round_7 = (fixed_sign_1)? ~fixed_rmag_6 + 'sd1 : fixed_rmag_6;
  wire [1-1:0] fixed_sat_8;
  assign fixed_sat_8 = (fixed_round_7 < -'sd128) || (fixed_round_7 > 'sd127);
  wire signed [8-1:0] fixed_out_9;
  assign fixed_out_9 = (fixed_round_7 < -'sd128)? -8'sd128 : 
                       (fixed_round_7 > 'sd127)? 8'sd127 : fixed_round_7;
  wire [1-1:0] fixed_exact_10;
  assign fixed_exact_10 = !fixed_lost_5 && !fixed_sat_8;
  wire [1-1:0] fixed_roundflag_11;
  assign fixed_roundflag_11 = fixed_lost_5 && !fixed_sat_8;
  assign q = fixed_out_9;

endmodule

