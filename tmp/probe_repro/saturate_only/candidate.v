

module candidate
(
  input signed [8-1:0] sample_in,
  output signed [4-1:0] quantized,
  output [1-1:0] o_exact,
  output [1-1:0] o_rounded,
  output [1-1:0] o_saturated
);

  wire signed [8-1:0] fixed_src_0;
  assign fixed_src_0 = $signed(sample_in);
  wire signed [8-1:0] fixed_round_1;
  assign fixed_round_1 = fixed_src_0;
  wire [1-1:0] fixed_sat_2;
  assign fixed_sat_2 = (fixed_round_1 < -'sd8) || (fixed_round_1 > 'sd7);
  wire signed [4-1:0] fixed_out_3;
  assign fixed_out_3 = (fixed_round_1 < -'sd8)? -4'sd8 : 
                       (fixed_round_1 > 'sd7)? 4'sd7 : fixed_round_1;
  wire [1-1:0] fixed_exact_4;
  assign fixed_exact_4 = !1'd0 && !fixed_sat_2;
  wire [1-1:0] fixed_roundflag_5;
  assign fixed_roundflag_5 = 1'd0 && !fixed_sat_2;
  assign quantized = fixed_out_3;
  assign o_exact = fixed_exact_4;
  assign o_rounded = fixed_roundflag_5;
  assign o_saturated = fixed_sat_2;

endmodule

