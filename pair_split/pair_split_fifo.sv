/* verilator lint_off WIDTH */

`timescale 1 ns / 100 ps


package fp;
  let MAX(A, B) = ((A > B) ? A : B);
  let MIN(A, B) = ((A > B) ? B : A);
  let ABS(A) = (($signed(A) >= 0) ? A : -$signed(A));
  let FABS(A) = ((A >= 0.0) ? A : -A);

  let EXP_OFFSET(NX) = (2**(NX - 1) - 1);
endpackage

// This in theory should be a typedef within the FPU interface, but then
// many HDL tools do not support hierarchical type dereferencing.
`define IEEE754(NX, NM) \
struct packed { \
  logic  sign; \
  logic [NX - 1: 0] exp; \
  logic [NM - 1: 0] mant; \
  }


// PyXHDL support functions.

package pyxhdl;

  function automatic bit float_equal(real value, real ref_value, real eps);
    real toll = fp::MAX(fp::FABS(value), fp::FABS(ref_value)) * eps;

    begin
      float_equal = (fp::FABS(value - ref_value) < toll) ? 1'b1 : 1'b0;
    end
  endfunction
endpackage



// Entity "PairSplitTest" is "PairSplitTest" with:
// 	args={}
// 	kwargs={clock_frequency=1.000e+08, width=8, depth=8, num_pairs=16}
module PairSplitTest();
  logic CLK;
  logic RST_N;
  logic PairSplit_FLUSH;
  logic PairSplit_WUP;
  logic PairSplit_LUP;
  logic PairSplit_RUP;
  logic [15: 0] PairSplit_WDATA;
  logic [7: 0] PairSplit_LDOUT;
  logic [7: 0] PairSplit_RDOUT;
  logic PairSplit_LVALID;
  logic PairSplit_RVALID;
  logic PairSplit_WFULL;
  logic [3: 0] PairSplit_WSPACE;
  logic PairSplit_TRUNC;
  Clock Clock_1(
    .CLK(CLK)
  );
  PairSplitFifo PairSplitFifo_1(
    .IFC_CLK(CLK),
    .IFC_RST_N(RST_N),
    .IFC_FLUSH(PairSplit_FLUSH),
    .IFC_WUP(PairSplit_WUP),
    .IFC_WDATA(PairSplit_WDATA),
    .IFC_LUP(PairSplit_LUP),
    .IFC_RUP(PairSplit_RUP),
    .IFC_LDOUT(PairSplit_LDOUT),
    .IFC_RDOUT(PairSplit_RDOUT),
    .IFC_LVALID(PairSplit_LVALID),
    .IFC_RVALID(PairSplit_RVALID),
    .IFC_WFULL(PairSplit_WFULL),
    .IFC_WSPACE(PairSplit_WSPACE),
    .IFC_TRUNC(PairSplit_TRUNC)
  );
  initial
  test_run : begin
    RST_N = 1'(0);
    PairSplit_FLUSH = 1'(0);
    PairSplit_WUP = 1'(0);
    PairSplit_LUP = 1'(0);
    PairSplit_RUP = 1'(0);
    PairSplit_WDATA = 16'(0);
    @(posedge CLK);
    @(negedge CLK);
    @(posedge CLK);
    @(negedge CLK);
    RST_N = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(33025);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(33282);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(33539);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(33796);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(34053);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(34310);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(34567);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(34824);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(35081);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(35338);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(35595);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(35852);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(36109);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(36366);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(36623);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(36880);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(0);
    PairSplit_LUP = 1'(0);
    if (PairSplit_LVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LVALID = ", $sformatf("%b", PairSplit_LVALID), " (should be 1)");
    end
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(129)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10000001)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(130)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10000010)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(131)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10000011)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(132)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10000100)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(133)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10000101)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(134)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10000110)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(135)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10000111)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(136)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001000)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(137)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001001)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(138)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001010)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(139)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001011)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(140)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001100)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(141)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001101)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(142)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001110)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(143)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10001111)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_RDOUT != 8'(144)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 10010000)");
    end
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_RUP = 1'(0);
    if (PairSplit_LVALID != 1'(0)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LVALID = ", $sformatf("%b", PairSplit_LVALID), " (should be 0)");
    end
    if (PairSplit_RVALID != 1'(0)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 0)");
    end
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(16657);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(16914);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(17171);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(17428);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_LDOUT != 8'(17)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LDOUT = ", $sformatf("%b", PairSplit_LDOUT), " (should be 00010001)");
    end
    if (PairSplit_RDOUT != 8'(65)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 01000001)");
    end
    if (PairSplit_LVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LVALID = ", $sformatf("%b", PairSplit_LVALID), " (should be 1)");
    end
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_LDOUT != 8'(17)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LDOUT = ", $sformatf("%b", PairSplit_LDOUT), " (should be 00010001)");
    end
    if (PairSplit_RDOUT != 8'(65)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 01000001)");
    end
    if (PairSplit_LVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LVALID = ", $sformatf("%b", PairSplit_LVALID), " (should be 1)");
    end
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_LDOUT != 8'(17)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LDOUT = ", $sformatf("%b", PairSplit_LDOUT), " (should be 00010001)");
    end
    if (PairSplit_RDOUT != 8'(65)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 01000001)");
    end
    if (PairSplit_LVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LVALID = ", $sformatf("%b", PairSplit_LVALID), " (should be 1)");
    end
    if (PairSplit_RVALID != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 1)");
    end
    if (PairSplit_LDOUT != 8'(17)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LDOUT = ", $sformatf("%b", PairSplit_LDOUT), " (should be 00010001)");
    end
    if (PairSplit_RDOUT != 8'(65)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 01000001)");
    end
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_LDOUT != 8'(18)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LDOUT = ", $sformatf("%b", PairSplit_LDOUT), " (should be 00010010)");
    end
    if (PairSplit_RDOUT != 8'(66)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 01000010)");
    end
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_LDOUT != 8'(19)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LDOUT = ", $sformatf("%b", PairSplit_LDOUT), " (should be 00010011)");
    end
    if (PairSplit_RDOUT != 8'(67)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 01000011)");
    end
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_LDOUT != 8'(20)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LDOUT = ", $sformatf("%b", PairSplit_LDOUT), " (should be 00010100)");
    end
    if (PairSplit_RDOUT != 8'(68)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RDOUT = ", $sformatf("%b", PairSplit_RDOUT), " (should be 01000100)");
    end
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_LUP = 1'(0);
    PairSplit_RUP = 1'(0);
    if (PairSplit_LVALID != 1'(0)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LVALID = ", $sformatf("%b", PairSplit_LVALID), " (should be 0)");
    end
    if (PairSplit_RVALID != 1'(0)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 0)");
    end
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(1797);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(2311);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(2825);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(3339);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(3853);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(4367);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(4881);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(5395);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(5909);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(6423);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(6937);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(7451);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(7965);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(8479);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(8993);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(9507);
    PairSplit_LUP = 1'(1);
    PairSplit_RUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(0);
    PairSplit_LUP = 1'(0);
    PairSplit_RUP = 1'(0);
    if (PairSplit_WFULL != 1'(0)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_WFULL = ", $sformatf("%b", PairSplit_WFULL), " (should be 0)");
    end
    PairSplit_WUP = 1'(1);
    PairSplit_WDATA = 16'(42330);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_WUP = 1'(0);
    PairSplit_LUP = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_LUP = 1'(0);
    PairSplit_FLUSH = 1'(1);
    @(posedge CLK);
    @(negedge CLK);
    PairSplit_FLUSH = 1'(0);
    @(posedge CLK);
    @(negedge CLK);
    if (PairSplit_TRUNC != 1'(1)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_TRUNC = ", $sformatf("%b", PairSplit_TRUNC), " (should be 1)");
    end
    if (PairSplit_LVALID != 1'(0)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_LVALID = ", $sformatf("%b", PairSplit_LVALID), " (should be 0)");
    end
    if (PairSplit_RVALID != 1'(0)) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_RVALID = ", $sformatf("%b", PairSplit_RVALID), " (should be 0)");
    end
    if (PairSplit_WSPACE != 4'd8) begin
      $display("ERR: ", $sformatf("%0t", $time), " Output mismatch: PairSplit_WSPACE = ", $sformatf("%d", PairSplit_WSPACE), " (should be 8)");
    end
    $finish;
  end
endmodule
// Entity "Clock" is "Clock" with:
// 	args={'CLK': 'bits(1)'}
// 	kwargs={}
module Clock(CLK);
  output logic CLK;
  always
  run : begin
    CLK = 1'(0);
    #5.0ns;
    CLK = 1'(1);
    #5.0ns;
  end
endmodule
// Entity "PairSplitFifo" is "PairSplitFifo" with:
// 	args={'IFC': 'InterfaceView(addr_size:3, depth:8, width:8, CLK:bits(1), RST_N:bits(1), FLUSH:bits(1), WUP:bits(1), WDATA:bits(16), LUP:bits(1), RUP:bits(1), LDOUT:bits(8), RDOUT:bits(8), LVALID:bits(1), RVALID:bits(1), WFULL:bits(1), WSPACE:uint(4), TRUNC:bits(1))'}
// 	kwargs={}
module PairSplitFifo(IFC_CLK, IFC_RST_N, IFC_FLUSH, IFC_WUP, IFC_WDATA, IFC_LUP, IFC_RUP, IFC_LDOUT, IFC_RDOUT, IFC_LVALID, IFC_RVALID, IFC_WFULL, IFC_WSPACE, IFC_TRUNC);
  input logic IFC_CLK;
  input logic IFC_RST_N;
  input logic IFC_FLUSH;
  input logic IFC_WUP;
  input logic [15: 0] IFC_WDATA;
  input logic IFC_LUP;
  input logic IFC_RUP;
  output logic [7: 0] IFC_LDOUT;
  output logic [7: 0] IFC_RDOUT;
  output logic IFC_LVALID;
  output logic IFC_RVALID;
  output logic IFC_WFULL;
  output logic [3: 0] IFC_WSPACE;
  output logic IFC_TRUNC;
  logic [15: 0] mem[8];
  logic [3: 0] wcnt;
  logic [3: 0] lcnt;
  logic [3: 0] rcnt;
  logic lpop;
  logic rpop;
  logic push;
  logic [3: 0] l_lag;
  logic [3: 0] r_lag;
  logic [3: 0] max_lag;
  assign lpop = IFC_LUP & IFC_LVALID;
  assign rpop = IFC_RUP & IFC_RVALID;
  assign l_lag = wcnt - lcnt;
  assign r_lag = wcnt - rcnt;
  assign max_lag = (l_lag >= r_lag) ? l_lag : r_lag;
  assign IFC_WSPACE = 8 - max_lag;
  assign IFC_WFULL = 1'((max_lag == 4'd8) ? 1 : 0);
  assign push = IFC_WUP & (~IFC_WFULL);
  assign IFC_LVALID = 1'((lcnt != wcnt) ? 1 : 0);
  assign IFC_RVALID = 1'((rcnt != wcnt) ? 1 : 0);
  assign IFC_LDOUT = mem[longint'(lcnt[2: 0])][7: 0];
  assign IFC_RDOUT = mem[longint'(rcnt[2: 0])][15: 8];
  always_ff @(posedge IFC_CLK)
  write : begin
    if (push == 1'(1)) begin
      mem[longint'(wcnt[2: 0])] <= IFC_WDATA;
    end
  end
  always_ff @(posedge IFC_CLK)
  seq : begin
    if (IFC_RST_N != 1'(1)) begin
      wcnt <= 4'd0;
      lcnt <= 4'd0;
      rcnt <= 4'd0;
      IFC_TRUNC <= 1'(0);
    end else if (IFC_FLUSH == 1'(1)) begin
      IFC_TRUNC <= 1'((lcnt != rcnt) ? 1 : 0);
      wcnt <= 4'd0;
      lcnt <= 4'd0;
      rcnt <= 4'd0;
    end else begin
      IFC_TRUNC <= 1'(0);
      if (push == 1'(1)) begin
        wcnt <= wcnt + 1;
      end
      if (lpop == 1'(1)) begin
        lcnt <= lcnt + 1;
      end
      if (rpop == 1'(1)) begin
        rcnt <= rcnt + 1;
      end
    end
  end
endmodule
