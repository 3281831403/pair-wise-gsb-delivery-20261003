module bench;
reg signed [10-1:0] sample_in=0;
wire signed [4-1:0] quantized;
wire o_exact, o_rounded, o_saturated;
candidate dut(sample_in,quantized,o_exact,o_rounded,o_saturated);
initial begin
sample_in=12; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=20; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-12; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-20; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-63; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=60; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=61; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=83; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-84; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-2; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-4; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=4; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=56; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=0; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=7; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-7; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=8; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-8; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=57; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=-57; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
$finish;
end endmodule
