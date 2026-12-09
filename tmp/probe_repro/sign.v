

module t
(

);

  reg signed [16-1:0] a;
  wire [1-1:0] s_0;
  assign s_0 = a - 'sd256 < 0;

endmodule

