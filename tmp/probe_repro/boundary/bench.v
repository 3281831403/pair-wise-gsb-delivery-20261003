module bench;
reg signed [7:0] s;
wire signed [3:0] q;
wire exact,rounded,sat;
candidate d(s,q,exact,rounded,sat);
initial begin
s=27; #2; $display("SAMPLE %0d %b %b %b",q,exact,rounded,sat);
s=28; #2; $display("SAMPLE %0d %b %b %b",q,exact,rounded,sat);
s=31; #2; $display("SAMPLE %0d %b %b %b",q,exact,rounded,sat);
s=-28; #2; $display("SAMPLE %0d %b %b %b",q,exact,rounded,sat);
s=-32; #2; $display("SAMPLE %0d %b %b %b",q,exact,rounded,sat);
s=24; #2; $display("SAMPLE %0d %b %b %b",q,exact,rounded,sat);
s=0; #2; $display("SAMPLE %0d %b %b %b",q,exact,rounded,sat);
$finish;
end endmodule
