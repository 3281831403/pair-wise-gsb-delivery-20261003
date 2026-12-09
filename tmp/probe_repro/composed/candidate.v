

module candidate
(
  input signed [16-1:0] x,
  output signed [8-1:0] y,
  output [1-1:0] f_exact,
  output [1-1:0] f_round,
  output [1-1:0] f_sat,
  output [1-1:0] i_exact,
  output [1-1:0] i_round,
  output [1-1:0] i_sat
);

  wire signed [16-1:0] fixed_src_0;
  assign fixed_src_0 = $signed(x);
  wire [1-1:0] fixed_sign_1;
  assign fixed_sign_1 = fixed_src_0 < 'sd0;
  wire signed [16-1:0] fixed_mag_2;
  assign fixed_mag_2 = (fixed_sign_1)? ~fixed_src_0 + 'sd1 : fixed_src_0;
  wire signed [16-1:0] fixed_main_3;
  assign fixed_main_3 = fixed_mag_2 >>> 2;
  wire [2-1:0] fixed_frag_4;
  assign fixed_frag_4 = fixed_mag_2 & { 2{ 1'd1 } };
  wire [1-1:0] fixed_lost_5;
  assign fixed_lost_5 = fixed_frag_4 != 2'd0;
  wire [1-1:0] fixed_lsb_6;
  assign fixed_lsb_6 = fixed_main_3 & 1'd1;
  wire [1-1:0] fixed_up_7;
  assign fixed_up_7 = (fixed_frag_4 > 2'd2) || (fixed_frag_4 == 2'd2) && fixed_lsb_6;
  wire signed [16-1:0] fixed_rmag_8;
  assign fixed_rmag_8 = fixed_main_3 + ((fixed_up_7)? 1'd1 : 1'd0);
  wire signed [16-1:0] fixed_round_9;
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
  wire signed [16-1:0] mid_14;
  assign mid_14 = fixed_out_11;
  wire signed [16-1:0] _tmp_fixed_0;
  assign _tmp_fixed_0 = mid_14;
  wire signed [16-1:0] fixed_src_15;
  assign fixed_src_15 = $signed(_tmp_fixed_0);
  wire [1-1:0] fixed_sign_16;
  assign fixed_sign_16 = fixed_src_15 < 'sd0;
  wire signed [16-1:0] fixed_mag_17;
  assign fixed_mag_17 = (fixed_sign_16)? ~fixed_src_15 + 'sd1 : fixed_src_15;
  wire signed [16-1:0] fixed_main_18;
  assign fixed_main_18 = fixed_mag_17 >>> 2;
  wire [2-1:0] fixed_frag_19;
  assign fixed_frag_19 = fixed_mag_17 & { 2{ 1'd1 } };
  wire [1-1:0] fixed_lost_20;
  assign fixed_lost_20 = fixed_frag_19 != 2'd0;
  wire [1-1:0] fixed_lsb_21;
  assign fixed_lsb_21 = fixed_main_18 & 1'd1;
  wire [1-1:0] fixed_up_22;
  assign fixed_up_22 = (fixed_frag_19 > 2'd2) || (fixed_frag_19 == 2'd2) && fixed_lsb_21;
  wire signed [16-1:0] fixed_rmag_23;
  assign fixed_rmag_23 = fixed_main_18 + ((fixed_up_22)? 1'd1 : 1'd0);
  wire signed [16-1:0] fixed_round_24;
  assign fixed_round_24 = (fixed_sign_16)? ~fixed_rmag_23 + 'sd1 : fixed_rmag_23;
  wire [1-1:0] fixed_sat_25;
  assign fixed_sat_25 = (fixed_round_24 < -'sd128) || (fixed_round_24 > 'sd127);
  wire signed [8-1:0] fixed_out_26;
  assign fixed_out_26 = (fixed_round_24 < -'sd128)? -8'sd128 : 
                        (fixed_round_24 > 'sd127)? 8'sd127 : fixed_round_24;
  wire [1-1:0] fixed_exact_27;
  assign fixed_exact_27 = !fixed_lost_20 && !fixed_sat_25;
  wire [1-1:0] fixed_roundflag_28;
  assign fixed_roundflag_28 = fixed_lost_20 && !fixed_sat_25;
  assign y = fixed_out_26;
  assign f_exact = fixed_exact_27;
  assign f_round = fixed_roundflag_28;
  assign f_sat = fixed_sat_25;
  assign i_exact = fixed_exact_12;
  assign i_round = fixed_roundflag_13;
  assign i_sat = fixed_sat_10;

endmodule

