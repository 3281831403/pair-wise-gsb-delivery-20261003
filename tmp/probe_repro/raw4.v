

module t
(

);

  reg signed [16-1:0] a;
  wire signed [33-1:0] w_0;
  assign w_0 = a + 'sd256 >>> 8;

endmodule

