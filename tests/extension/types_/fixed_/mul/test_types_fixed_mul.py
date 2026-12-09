from __future__ import absolute_import
from __future__ import print_function
import veriloggen
import types_fixed_mul

expected_verilog = """

module test
(

);

  reg uut_CLK;
  reg uut_RST;

  blinkled
  uut
  (
    .CLK(uut_CLK),
    .RST(uut_RST)
  );


  initial begin
    uut_CLK = 0;
    forever begin
      #5 uut_CLK = !uut_CLK;
    end
  end


  initial begin
    uut_RST = 0;
    #100;
    uut_RST = 1;
    #100;
    uut_RST = 0;
    #100000;
    $finish;
  end


endmodule



module blinkled #
(
  parameter WIDTH = 8
)
(
  input CLK,
  input RST
);

  reg [32-1:0] a;
  reg [32-1:0] b;
  reg [32-1:0] c;
  reg [32-1:0] d;
  reg signed [32-1:0] sa;
  reg signed [32-1:0] sb;
  reg signed [32-1:0] sc;
  reg signed [32-1:0] sd;
  wire [64-1:0] fixed_src_0;
  assign fixed_src_0 = b * a >> 8;
  wire [64-1:0] fixed_round_1;
  assign fixed_round_1 = fixed_src_0;
  wire [1-1:0] fixed_sat_2;
  assign fixed_sat_2 = 1'd0 || (fixed_round_1 > 32'd4294967295);
  wire [32-1:0] fixed_out_3;
  assign fixed_out_3 = (fixed_round_1 > 32'd4294967295)? 32'd4294967295 : fixed_round_1;
  wire [1-1:0] fixed_exact_4;
  assign fixed_exact_4 = !1'd0 && !fixed_sat_2;
  wire [1-1:0] fixed_roundflag_5;
  assign fixed_roundflag_5 = 1'd0 && !fixed_sat_2;
  wire [64-1:0] fixed_src_6;
  assign fixed_src_6 = a * b >> 8;
  wire [64-1:0] fixed_round_7;
  assign fixed_round_7 = fixed_src_6;
  wire [1-1:0] fixed_sat_8;
  assign fixed_sat_8 = 1'd0 || (fixed_round_7 > 32'd4294967295);
  wire [32-1:0] fixed_out_9;
  assign fixed_out_9 = (fixed_round_7 > 32'd4294967295)? 32'd4294967295 : fixed_round_7;
  wire [1-1:0] fixed_exact_10;
  assign fixed_exact_10 = !1'd0 && !fixed_sat_8;
  wire [1-1:0] fixed_roundflag_11;
  assign fixed_roundflag_11 = 1'd0 && !fixed_sat_8;
  wire signed [64-1:0] fixed_src_12;
  assign fixed_src_12 = $signed((sb * sa >>> 8));
  wire signed [64-1:0] fixed_round_13;
  assign fixed_round_13 = fixed_src_12;
  wire [1-1:0] fixed_sat_14;
  assign fixed_sat_14 = (fixed_round_13 < -'sd2147483648) || (fixed_round_13 > 'sd2147483647);
  wire signed [32-1:0] fixed_out_15;
  assign fixed_out_15 = (fixed_round_13 < -'sd2147483648)? -32'sd2147483648 : 
                        (fixed_round_13 > 'sd2147483647)? 32'sd2147483647 : fixed_round_13;
  wire [1-1:0] fixed_exact_16;
  assign fixed_exact_16 = !1'd0 && !fixed_sat_14;
  wire [1-1:0] fixed_roundflag_17;
  assign fixed_roundflag_17 = 1'd0 && !fixed_sat_14;
  wire signed [64-1:0] fixed_src_18;
  assign fixed_src_18 = $signed(($signed(a) * sb >>> 8));
  wire signed [64-1:0] fixed_round_19;
  assign fixed_round_19 = fixed_src_18;
  wire [1-1:0] fixed_sat_20;
  assign fixed_sat_20 = (fixed_round_19 < -'sd2147483648) || (fixed_round_19 > 'sd2147483647);
  wire signed [32-1:0] fixed_out_21;
  assign fixed_out_21 = (fixed_round_19 < -'sd2147483648)? -32'sd2147483648 : 
                        (fixed_round_19 > 'sd2147483647)? 32'sd2147483647 : fixed_round_19;
  wire [1-1:0] fixed_exact_22;
  assign fixed_exact_22 = !1'd0 && !fixed_sat_20;
  wire [1-1:0] fixed_roundflag_23;
  assign fixed_roundflag_23 = 1'd0 && !fixed_sat_20;

  always @(posedge CLK) begin
    if(RST) begin
      a <= 131072;
      b <= 4096;
      c <= 65536;
      d <= 65536;
      sa <= 131072;
      sb <= -4096;
      sc <= -65536;
      sd <= -65536;
    end else begin
      a <= a;
      b <= b;
      c <= fixed_out_3;
      d <= fixed_out_9;
      sa <= sa;
      sb <= sb;
      sc <= fixed_out_15;
      sd <= fixed_out_21;
    end
  end


endmodule

"""


def test():
    veriloggen.reset()
    test_module = types_fixed_mul.mkTest()
    code = test_module.to_verilog()

    from pyverilog.vparser.parser import VerilogParser
    from pyverilog.ast_code_generator.codegen import ASTCodeGenerator
    parser = VerilogParser()
    expected_ast = parser.parse(expected_verilog)
    codegen = ASTCodeGenerator()
    expected_code = codegen.visit(expected_ast)

    assert(expected_code == code)
