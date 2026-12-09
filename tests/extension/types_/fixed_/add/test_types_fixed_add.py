from __future__ import absolute_import
from __future__ import print_function
import veriloggen
import types_fixed_add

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

  reg signed [16-1:0] a;
  reg signed [16-1:0] b;
  reg signed [32-1:0] c;
  reg signed [32-1:0] d;
  reg signed [32-1:0] e;
  wire signed [33-1:0] fixed_src_0;
  assign fixed_src_0 = $signed((b - 'sd256));
  wire [1-1:0] fixed_sign_1;
  assign fixed_sign_1 = fixed_src_0 < 'sd0;
  wire signed [33-1:0] fixed_mag_2;
  assign fixed_mag_2 = (fixed_sign_1)? ~fixed_src_0 + 'sd1 : fixed_src_0;
  wire signed [33-1:0] fixed_main_3;
  assign fixed_main_3 = fixed_mag_2 >>> 4;
  wire [4-1:0] fixed_frag_4;
  assign fixed_frag_4 = fixed_mag_2 & { 4{ 1'd1 } };
  wire [1-1:0] fixed_lost_5;
  assign fixed_lost_5 = fixed_frag_4 != 4'd0;
  wire [1-1:0] fixed_lsb_6;
  assign fixed_lsb_6 = fixed_main_3 & 1'd1;
  wire [1-1:0] fixed_up_7;
  assign fixed_up_7 = (fixed_frag_4 > 4'd8) || (fixed_frag_4 == 4'd8) && fixed_lsb_6;
  wire signed [33-1:0] fixed_rmag_8;
  assign fixed_rmag_8 = fixed_main_3 + ((fixed_up_7)? 1'd1 : 1'd0);
  wire signed [33-1:0] fixed_round_9;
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
  wire signed [33-1:0] fixed_src_14;
  assign fixed_src_14 = $signed((a - 'sd16));
  wire signed [37-1:0] fixed_round_15;
  wire signed [37-1:0] fixed_ext_16;
  assign fixed_ext_16 = $signed(fixed_src_14);
  assign fixed_round_15 = fixed_ext_16 << 4;
  wire [1-1:0] fixed_sat_17;
  assign fixed_sat_17 = (fixed_round_15 < -'sd32768) || (fixed_round_15 > 'sd32767);
  wire signed [16-1:0] fixed_out_18;
  assign fixed_out_18 = (fixed_round_15 < -'sd32768)? -16'sd32768 : 
                        (fixed_round_15 > 'sd32767)? 16'sd32767 : fixed_round_15;
  wire [1-1:0] fixed_exact_19;
  assign fixed_exact_19 = !1'd0 && !fixed_sat_17;
  wire [1-1:0] fixed_roundflag_20;
  assign fixed_roundflag_20 = 1'd0 && !fixed_sat_17;
  wire signed [33-1:0] fixed_src_21;
  assign fixed_src_21 = $signed((e + 'sd65536));
  wire signed [33-1:0] fixed_round_22;
  assign fixed_round_22 = fixed_src_21;
  wire [1-1:0] fixed_sat_23;
  assign fixed_sat_23 = (fixed_round_22 < -'sd2147483648) || (fixed_round_22 > 'sd2147483647);
  wire signed [32-1:0] fixed_out_24;
  assign fixed_out_24 = (fixed_round_22 < -'sd2147483648)? -32'sd2147483648 : 
                        (fixed_round_22 > 'sd2147483647)? 32'sd2147483647 : fixed_round_22;
  wire [1-1:0] fixed_exact_25;
  assign fixed_exact_25 = !1'd0 && !fixed_sat_23;
  wire [1-1:0] fixed_roundflag_26;
  assign fixed_roundflag_26 = 1'd0 && !fixed_sat_23;

  always @(posedge CLK) begin
    if(RST) begin
      a <= 64;
      b <= 'sd1;
      c <= -2048;
      d <= 'sd1;
      e <= 0;
    end else begin
      a <= fixed_out_11;
      b <= fixed_out_18;
      c <= b[15:0] + 1;
      d <= c + 'sd256;
      e <= fixed_out_24;
    end
  end


endmodule

"""


def test():
    veriloggen.reset()
    test_module = types_fixed_add.mkTest()
    code = test_module.to_verilog()

    from pyverilog.vparser.parser import VerilogParser
    from pyverilog.ast_code_generator.codegen import ASTCodeGenerator
    parser = VerilogParser()
    expected_ast = parser.parse(expected_verilog)
    codegen = ASTCodeGenerator()
    expected_code = codegen.visit(expected_ast)

    assert(expected_code == code)
