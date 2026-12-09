module bench;
reg  [8-1:0] sample_in=0;
wire  [4-1:0] quantized;
wire o_exact, o_rounded, o_saturated;
candidate dut(sample_in,quantized,o_exact,o_rounded,o_saturated);
initial begin
sample_in=0; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=1; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=4; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=7; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=8; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=100; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=120; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=127; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=128; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=255; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
sample_in=56; #2; $display("SAMPLE %0d %b %b %b",quantized,o_exact,o_rounded,o_saturated);
$finish;
end endmodule
