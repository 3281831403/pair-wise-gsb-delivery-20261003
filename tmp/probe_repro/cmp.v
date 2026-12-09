

module t
(

);

  reg signed [16-1:0] b;
  wire [1-1:0] plain_0;
  assign plain_0 = b - 'sd256 < 'sd0;
  wire [1-1:0] fixedlt_1;
  assign fixedlt_1 = (b - 'sd256 < 0) >>> 8;

endmodule

