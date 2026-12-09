

module candidate
(
  input signed [4-1:0] sample_in,
  output signed [8-1:0] quantized,
  output [1-1:0] o_exact,
  output [1-1:0] o_rounded,
  output [1-1:0] o_saturated
);

  wire signed [4-1:0] fixed_src_0;
  assign fixed_src_0 = $signed(sample_in);
  wire signed [6-1:0] fixed_round_1;
  wire signed [6-1:0] fixed_ext_2;
  assign fixed_ext_2 = $signed(fixed_src_0);
  assign fixed_round_1 = fixed_ext_2 << 2;
  wire [1-1:0] fixed_sat_3;
  assign fixed_sat_3 = (fixed_round_1 < -'sd128) || (fixed_round_1 > 'sd127);
  wire signed [8-1:0] fixed_out_4;
  assign fixed_out_4 = (fixed_round_1 < -'sd128)? -8'sd128 : 
                       (fixed_round_1 > 'sd127)? 8'sd127 : fixed_round_1;
  wire [1-1:0] fixed_exact_5;
  assign fixed_exact_5 = !1'd0 && !fixed_sat_3;
  wire [1-1:0] fixed_roundflag_6;
  assign fixed_roundflag_6 = 1'd0 && !fixed_sat_3;
  assign quantized = fixed_out_4;
  assign o_exact = fixed_exact_5;
  assign o_rounded = fixed_roundflag_6;
  assign o_saturated = fixed_sat_3;

endmodule

