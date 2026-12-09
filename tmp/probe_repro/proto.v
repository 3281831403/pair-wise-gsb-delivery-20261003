

module candidate
(
  input signed [10-1:0] sample_in,
  output signed [4-1:0] quantized
);

  wire signed [10-1:0] proto_mag_0;
  assign proto_mag_0 = (sample_in[9])? ~sample_in + 1 : sample_in;
  wire signed [10-1:0] proto_main_1;
  assign proto_main_1 = proto_mag_0 >>> 3;
  wire [3-1:0] proto_frag_2;
  assign proto_frag_2 = proto_mag_0 & { 3{ 1'd1 } };
  wire [1-1:0] proto_lsb_3;
  assign proto_lsb_3 = proto_main_1 & 1'd1;
  wire signed [10-1:0] proto_rmag_4;
  assign proto_rmag_4 = proto_main_1 + (((proto_frag_2 > 4) || (proto_frag_2 == 4) && proto_lsb_3)? 1 : 0);
  wire signed [10-1:0] proto_round_5;
  assign proto_round_5 = (sample_in[9])? ~proto_rmag_4 + 1 : proto_rmag_4;
  assign quantized = (proto_round_5 > 7)? 7 : 
                     (proto_round_5 < -8)? -8 : proto_round_5;

endmodule

