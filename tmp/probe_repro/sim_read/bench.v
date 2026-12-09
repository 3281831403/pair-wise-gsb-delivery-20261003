module bench;
reg CLK=0, RST=1;
blinkled dut(CLK,RST);
integer k;
initial begin
  for(k=0;k<120;k=k+1) begin
    #5; CLK=1; #5; CLK=0; RST=0;
    $display("led = %0d", dut.LED);
  end
  $finish;
end
endmodule
