

module t
(

);

  reg signed [16-1:0] b;
  wire [1-1:0] s_0;
  assign s_0 = (b - 'sd256 < 0) >>> 8;
  wire signed [33-1:0] mag_1;
  assign mag_1 = (b - 'sd256 < 0)? ~(b - 'sd256) + 1 : b - 'sd256;

endmodule

