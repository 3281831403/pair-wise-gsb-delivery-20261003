module bench;
reg signed [15:0] x;
wire signed [7:0] y;
wire f_exact,f_round,f_sat,i_exact,i_round,i_sat;
candidate dut(x,y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
initial begin
x=5; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=-5; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=11; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=-11; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=20; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=-20; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=49; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=-49; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=300; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=-300; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=0; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=64; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
x=-64; #2; $display("SAMPLE %0d %b %b %b %b %b %b",y,f_exact,f_round,f_sat,i_exact,i_round,i_sat);
$finish;
end endmodule
