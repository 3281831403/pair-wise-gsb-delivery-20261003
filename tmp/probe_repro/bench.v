module bench;
reg signed [9:0] sample_in=0;
wire signed [3:0] quantized;
candidate dut(sample_in,quantized);
initial begin
sample_in=12; #2; $display("SAMPLE %0d",quantized);
sample_in=20; #2; $display("SAMPLE %0d",quantized);
sample_in=-12; #2; $display("SAMPLE %0d",quantized);
sample_in=-20; #2; $display("SAMPLE %0d",quantized);
sample_in=-63; #2; $display("SAMPLE %0d",quantized);
sample_in=60; #2; $display("SAMPLE %0d",quantized);
sample_in=61; #2; $display("SAMPLE %0d",quantized);
sample_in=83; #2; $display("SAMPLE %0d",quantized);
sample_in=-84; #2; $display("SAMPLE %0d",quantized);
sample_in=-2; #2; $display("SAMPLE %0d",quantized);
sample_in=-4; #2; $display("SAMPLE %0d",quantized);
sample_in=4; #2; $display("SAMPLE %0d",quantized);
sample_in=56; #2; $display("SAMPLE %0d",quantized);
$finish;
end endmodule
