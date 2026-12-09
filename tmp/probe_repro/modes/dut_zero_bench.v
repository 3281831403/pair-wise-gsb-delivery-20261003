module bench;
reg signed [7:0] s;
wire signed [7:0] q;
dut_zero d(s,q);
initial begin
s=1; #2; $display("SAMPLE %0d",q);
s=2; #2; $display("SAMPLE %0d",q);
s=3; #2; $display("SAMPLE %0d",q);
s=4; #2; $display("SAMPLE %0d",q);
s=5; #2; $display("SAMPLE %0d",q);
s=-1; #2; $display("SAMPLE %0d",q);
s=-2; #2; $display("SAMPLE %0d",q);
s=-3; #2; $display("SAMPLE %0d",q);
s=-4; #2; $display("SAMPLE %0d",q);
s=-5; #2; $display("SAMPLE %0d",q);
$finish; end endmodule
