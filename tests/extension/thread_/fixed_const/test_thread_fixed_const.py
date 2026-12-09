from __future__ import absolute_import
from __future__ import print_function
import veriloggen
import thread_fixed_const

expected_verilog = """

module test
(

);

  reg CLK;
  reg RST;

  blinkled
  uut
  (
    .CLK(CLK),
    .RST(RST)
  );


  initial begin
    CLK = 0;
    forever begin
      #5 CLK = !CLK;
    end
  end


  initial begin
    RST = 0;
    #100;
    RST = 1;
    #100;
    RST = 0;
    #10000;
    $finish;
  end


endmodule



module blinkled
(
  input CLK,
  input RST
);

  reg [8-1:0] LED;
  reg signed [8-1:0] count;
  wire signed [33-1:0] fixed_src_0;
  assign fixed_src_0 = $signed((count + 'sd8));
  wire signed [33-1:0] fixed_round_1;
  assign fixed_round_1 = fixed_src_0;
  wire [1-1:0] fixed_sat_2;
  assign fixed_sat_2 = (fixed_round_1 < -'sd128) || (fixed_round_1 > 'sd127);
  wire signed [8-1:0] fixed_out_3;
  assign fixed_out_3 = (fixed_round_1 < -'sd128)? -8'sd128 : 
                       (fixed_round_1 > 'sd127)? 8'sd127 : fixed_round_1;
  wire [1-1:0] fixed_exact_4;
  assign fixed_exact_4 = !1'd0 && !fixed_sat_2;
  wire [1-1:0] fixed_roundflag_5;
  assign fixed_roundflag_5 = 1'd0 && !fixed_sat_2;
  reg [32-1:0] th_blink;
  localparam th_blink_init = 0;
  reg signed [32-1:0] _th_blink_times_0;
  reg signed [32-1:0] _th_blink_next_val_1;
  reg signed [32-1:0] _th_blink_i_2;
  wire signed [33-1:0] fixed_src_6;
  assign fixed_src_6 = $signed((_th_blink_next_val_1 + 'sd128));
  wire signed [33-1:0] fixed_round_7;
  assign fixed_round_7 = fixed_src_6;
  wire [1-1:0] fixed_sat_8;
  assign fixed_sat_8 = (fixed_round_7 < -'sd2147483648) || (fixed_round_7 > 'sd2147483647);
  wire signed [32-1:0] fixed_out_9;
  assign fixed_out_9 = (fixed_round_7 < -'sd2147483648)? -32'sd2147483648 : 
                       (fixed_round_7 > 'sd2147483647)? 32'sd2147483647 : fixed_round_7;
  wire [1-1:0] fixed_exact_10;
  assign fixed_exact_10 = !1'd0 && !fixed_sat_8;
  wire [1-1:0] fixed_roundflag_11;
  assign fixed_roundflag_11 = 1'd0 && !fixed_sat_8;

  always @(posedge CLK) begin
    if(RST) begin
      count <= 0;
    end else begin
      count <= fixed_out_3;
    end
  end

  localparam th_blink_1 = 1;
  localparam th_blink_2 = 2;
  localparam th_blink_3 = 3;
  localparam th_blink_4 = 4;
  localparam th_blink_5 = 5;
  localparam th_blink_6 = 6;
  localparam th_blink_7 = 7;
  localparam th_blink_8 = 8;
  localparam th_blink_9 = 9;

  always @(posedge CLK) begin
    if(RST) begin
      th_blink <= th_blink_init;
      _th_blink_times_0 <= 0;
      LED <= 0;
      _th_blink_i_2 <= 0;
    end else begin
      case(th_blink)
        th_blink_init: begin
          _th_blink_times_0 <= 10;
          th_blink <= th_blink_1;
        end
        th_blink_1: begin
          LED <= 0;
          th_blink <= th_blink_2;
        end
        th_blink_2: begin
          _th_blink_next_val_1 <= 'sd0;
          th_blink <= th_blink_3;
        end
        th_blink_3: begin
          _th_blink_i_2 <= 0;
          th_blink <= th_blink_4;
        end
        th_blink_4: begin
          if(_th_blink_i_2 < _th_blink_times_0) begin
            th_blink <= th_blink_5;
          end else begin
            th_blink <= th_blink_9;
          end
        end
        th_blink_5: begin
          _th_blink_next_val_1 <= fixed_out_9;
          th_blink <= th_blink_6;
        end
        th_blink_6: begin
          LED <= _th_blink_next_val_1 >>> 8;
          th_blink <= th_blink_7;
        end
        th_blink_7: begin
          $display("led =  %d", LED);
          th_blink <= th_blink_8;
        end
        th_blink_8: begin
          _th_blink_i_2 <= _th_blink_i_2 + 1;
          th_blink <= th_blink_4;
        end
      endcase
    end
  end


endmodule

"""


def test():
    veriloggen.reset()
    test_module = thread_fixed_const.mkTest()
    code = test_module.to_verilog()

    from pyverilog.vparser.parser import VerilogParser
    from pyverilog.ast_code_generator.codegen import ASTCodeGenerator
    parser = VerilogParser()
    expected_ast = parser.parse(expected_verilog)
    codegen = ASTCodeGenerator()
    expected_code = codegen.visit(expected_ast)

    assert(expected_code == code)
