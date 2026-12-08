`timescale 1ns/1ps
module tb_full_exchange_d1;

reg clk;
reg rst;
reg [7:0] w_data;
reg w_en;
reg r_en;

wire [7:0] r_data;
wire w_rdy;
wire r_rdy;
wire [0:0] level;
wire [0:0] w_level;
wire [0:0] r_level;
wire full;
wire empty;
wire w_accept;
wire r_accept;

FullExchangeSyncFIFO_d1 dut (
    .clk(clk),
    .rst(rst),
    .w_data(w_data),
    .w_en(w_en),
    .w_rdy(w_rdy),
    .w_level(w_level),
    .r_data(r_data),
    .r_en(r_en),
    .r_rdy(r_rdy),
    .r_level(r_level),
    .level(level),
    .full(full),
    .empty(empty),
    .w_accept(w_accept),
    .r_accept(r_accept)
);

initial clk = 1'b0;
always #5 clk = ~clk;

initial begin
    $dumpfile("wave_verilog_d1.vcd");
    $dumpvars(0, tb_full_exchange_d1);
end

initial begin
    #100000;
    $display("VERILOG_TIMEOUT depth=1");
    $finish;
end

localparam integer CYCLES = 28;
reg [7:0] c_w_data [0:CYCLES-1];
reg c_rst [0:CYCLES-1];
reg c_w_en [0:CYCLES-1];
reg c_r_en [0:CYCLES-1];
reg [0:0] c_exp_level [0:CYCLES-1];
reg c_exp_full [0:CYCLES-1];
reg c_exp_empty [0:CYCLES-1];
reg c_exp_w_rdy [0:CYCLES-1];
reg c_exp_r_rdy [0:CYCLES-1];
reg c_exp_w_accept [0:CYCLES-1];
reg c_exp_r_accept [0:CYCLES-1];
reg [7:0] c_exp_r_data [0:CYCLES-1];
reg c_check [0:CYCLES-1];

integer i;
integer errors;
integer trace_fd;

initial begin
    errors = 0;
    trace_fd = $fopen("trace_verilog_d1.csv", "w");
    $fwrite(trace_fd, "cycle,rst,w_en,r_en,w_data,level,full,empty,w_rdy,r_rdy,w_accept,r_accept,r_data\n");
    c_w_data[0] = 8'h00;
    c_rst[0] = 1'b1;
    c_w_en[0] = 1'b0;
    c_r_en[0] = 1'b0;
    c_exp_level[0] = 1'd0;
    c_exp_full[0] = 1'b0;
    c_exp_empty[0] = 1'b0;
    c_exp_w_rdy[0] = 1'b0;
    c_exp_r_rdy[0] = 1'b0;
    c_exp_w_accept[0] = 1'b0;
    c_exp_r_accept[0] = 1'b0;
    c_exp_r_data[0] = 8'h00;
    c_check[0] = 1'b0;
    c_w_data[1] = 8'h00;
    c_rst[1] = 1'b1;
    c_w_en[1] = 1'b0;
    c_r_en[1] = 1'b0;
    c_exp_level[1] = 1'd0;
    c_exp_full[1] = 1'b0;
    c_exp_empty[1] = 1'b0;
    c_exp_w_rdy[1] = 1'b0;
    c_exp_r_rdy[1] = 1'b0;
    c_exp_w_accept[1] = 1'b0;
    c_exp_r_accept[1] = 1'b0;
    c_exp_r_data[1] = 8'h00;
    c_check[1] = 1'b0;
    c_w_data[2] = 8'h00;
    c_rst[2] = 1'b0;
    c_w_en[2] = 1'b0;
    c_r_en[2] = 1'b0;
    c_exp_level[2] = 1'd0;
    c_exp_full[2] = 1'b0;
    c_exp_empty[2] = 1'b1;
    c_exp_w_rdy[2] = 1'b1;
    c_exp_r_rdy[2] = 1'b0;
    c_exp_w_accept[2] = 1'b0;
    c_exp_r_accept[2] = 1'b0;
    c_exp_r_data[2] = 8'h00;
    c_check[2] = 1'b1;
    c_w_data[3] = 8'h10;
    c_rst[3] = 1'b0;
    c_w_en[3] = 1'b1;
    c_r_en[3] = 1'b0;
    c_exp_level[3] = 1'd0;
    c_exp_full[3] = 1'b0;
    c_exp_empty[3] = 1'b1;
    c_exp_w_rdy[3] = 1'b1;
    c_exp_r_rdy[3] = 1'b0;
    c_exp_w_accept[3] = 1'b1;
    c_exp_r_accept[3] = 1'b0;
    c_exp_r_data[3] = 8'h00;
    c_check[3] = 1'b1;
    c_w_data[4] = 8'h40;
    c_rst[4] = 1'b0;
    c_w_en[4] = 1'b1;
    c_r_en[4] = 1'b1;
    c_exp_level[4] = 1'd1;
    c_exp_full[4] = 1'b1;
    c_exp_empty[4] = 1'b0;
    c_exp_w_rdy[4] = 1'b1;
    c_exp_r_rdy[4] = 1'b1;
    c_exp_w_accept[4] = 1'b1;
    c_exp_r_accept[4] = 1'b1;
    c_exp_r_data[4] = 8'h10;
    c_check[4] = 1'b1;
    c_w_data[5] = 8'h41;
    c_rst[5] = 1'b0;
    c_w_en[5] = 1'b1;
    c_r_en[5] = 1'b1;
    c_exp_level[5] = 1'd1;
    c_exp_full[5] = 1'b1;
    c_exp_empty[5] = 1'b0;
    c_exp_w_rdy[5] = 1'b1;
    c_exp_r_rdy[5] = 1'b1;
    c_exp_w_accept[5] = 1'b1;
    c_exp_r_accept[5] = 1'b1;
    c_exp_r_data[5] = 8'h40;
    c_check[5] = 1'b1;
    c_w_data[6] = 8'h42;
    c_rst[6] = 1'b0;
    c_w_en[6] = 1'b1;
    c_r_en[6] = 1'b1;
    c_exp_level[6] = 1'd1;
    c_exp_full[6] = 1'b1;
    c_exp_empty[6] = 1'b0;
    c_exp_w_rdy[6] = 1'b1;
    c_exp_r_rdy[6] = 1'b1;
    c_exp_w_accept[6] = 1'b1;
    c_exp_r_accept[6] = 1'b1;
    c_exp_r_data[6] = 8'h41;
    c_check[6] = 1'b1;
    c_w_data[7] = 8'h43;
    c_rst[7] = 1'b0;
    c_w_en[7] = 1'b1;
    c_r_en[7] = 1'b1;
    c_exp_level[7] = 1'd1;
    c_exp_full[7] = 1'b1;
    c_exp_empty[7] = 1'b0;
    c_exp_w_rdy[7] = 1'b1;
    c_exp_r_rdy[7] = 1'b1;
    c_exp_w_accept[7] = 1'b1;
    c_exp_r_accept[7] = 1'b1;
    c_exp_r_data[7] = 8'h42;
    c_check[7] = 1'b1;
    c_w_data[8] = 8'h44;
    c_rst[8] = 1'b0;
    c_w_en[8] = 1'b1;
    c_r_en[8] = 1'b1;
    c_exp_level[8] = 1'd1;
    c_exp_full[8] = 1'b1;
    c_exp_empty[8] = 1'b0;
    c_exp_w_rdy[8] = 1'b1;
    c_exp_r_rdy[8] = 1'b1;
    c_exp_w_accept[8] = 1'b1;
    c_exp_r_accept[8] = 1'b1;
    c_exp_r_data[8] = 8'h43;
    c_check[8] = 1'b1;
    c_w_data[9] = 8'h45;
    c_rst[9] = 1'b0;
    c_w_en[9] = 1'b1;
    c_r_en[9] = 1'b1;
    c_exp_level[9] = 1'd1;
    c_exp_full[9] = 1'b1;
    c_exp_empty[9] = 1'b0;
    c_exp_w_rdy[9] = 1'b1;
    c_exp_r_rdy[9] = 1'b1;
    c_exp_w_accept[9] = 1'b1;
    c_exp_r_accept[9] = 1'b1;
    c_exp_r_data[9] = 8'h44;
    c_check[9] = 1'b1;
    c_w_data[10] = 8'hef;
    c_rst[10] = 1'b0;
    c_w_en[10] = 1'b1;
    c_r_en[10] = 1'b0;
    c_exp_level[10] = 1'd1;
    c_exp_full[10] = 1'b1;
    c_exp_empty[10] = 1'b0;
    c_exp_w_rdy[10] = 1'b0;
    c_exp_r_rdy[10] = 1'b1;
    c_exp_w_accept[10] = 1'b0;
    c_exp_r_accept[10] = 1'b0;
    c_exp_r_data[10] = 8'h45;
    c_check[10] = 1'b1;
    c_w_data[11] = 8'h00;
    c_rst[11] = 1'b0;
    c_w_en[11] = 1'b0;
    c_r_en[11] = 1'b0;
    c_exp_level[11] = 1'd1;
    c_exp_full[11] = 1'b1;
    c_exp_empty[11] = 1'b0;
    c_exp_w_rdy[11] = 1'b0;
    c_exp_r_rdy[11] = 1'b1;
    c_exp_w_accept[11] = 1'b0;
    c_exp_r_accept[11] = 1'b0;
    c_exp_r_data[11] = 8'h45;
    c_check[11] = 1'b1;
    c_w_data[12] = 8'h00;
    c_rst[12] = 1'b0;
    c_w_en[12] = 1'b0;
    c_r_en[12] = 1'b0;
    c_exp_level[12] = 1'd1;
    c_exp_full[12] = 1'b1;
    c_exp_empty[12] = 1'b0;
    c_exp_w_rdy[12] = 1'b0;
    c_exp_r_rdy[12] = 1'b1;
    c_exp_w_accept[12] = 1'b0;
    c_exp_r_accept[12] = 1'b0;
    c_exp_r_data[12] = 8'h45;
    c_check[12] = 1'b1;
    c_w_data[13] = 8'h00;
    c_rst[13] = 1'b0;
    c_w_en[13] = 1'b0;
    c_r_en[13] = 1'b0;
    c_exp_level[13] = 1'd1;
    c_exp_full[13] = 1'b1;
    c_exp_empty[13] = 1'b0;
    c_exp_w_rdy[13] = 1'b0;
    c_exp_r_rdy[13] = 1'b1;
    c_exp_w_accept[13] = 1'b0;
    c_exp_r_accept[13] = 1'b0;
    c_exp_r_data[13] = 8'h45;
    c_check[13] = 1'b1;
    c_w_data[14] = 8'h00;
    c_rst[14] = 1'b0;
    c_w_en[14] = 1'b0;
    c_r_en[14] = 1'b1;
    c_exp_level[14] = 1'd1;
    c_exp_full[14] = 1'b1;
    c_exp_empty[14] = 1'b0;
    c_exp_w_rdy[14] = 1'b1;
    c_exp_r_rdy[14] = 1'b1;
    c_exp_w_accept[14] = 1'b0;
    c_exp_r_accept[14] = 1'b1;
    c_exp_r_data[14] = 8'h45;
    c_check[14] = 1'b1;
    c_w_data[15] = 8'h00;
    c_rst[15] = 1'b0;
    c_w_en[15] = 1'b0;
    c_r_en[15] = 1'b1;
    c_exp_level[15] = 1'd0;
    c_exp_full[15] = 1'b0;
    c_exp_empty[15] = 1'b1;
    c_exp_w_rdy[15] = 1'b1;
    c_exp_r_rdy[15] = 1'b0;
    c_exp_w_accept[15] = 1'b0;
    c_exp_r_accept[15] = 1'b0;
    c_exp_r_data[15] = 8'h00;
    c_check[15] = 1'b1;
    c_w_data[16] = 8'h00;
    c_rst[16] = 1'b0;
    c_w_en[16] = 1'b0;
    c_r_en[16] = 1'b1;
    c_exp_level[16] = 1'd0;
    c_exp_full[16] = 1'b0;
    c_exp_empty[16] = 1'b1;
    c_exp_w_rdy[16] = 1'b1;
    c_exp_r_rdy[16] = 1'b0;
    c_exp_w_accept[16] = 1'b0;
    c_exp_r_accept[16] = 1'b0;
    c_exp_r_data[16] = 8'h00;
    c_check[16] = 1'b1;
    c_w_data[17] = 8'h5a;
    c_rst[17] = 1'b0;
    c_w_en[17] = 1'b1;
    c_r_en[17] = 1'b0;
    c_exp_level[17] = 1'd0;
    c_exp_full[17] = 1'b0;
    c_exp_empty[17] = 1'b1;
    c_exp_w_rdy[17] = 1'b1;
    c_exp_r_rdy[17] = 1'b0;
    c_exp_w_accept[17] = 1'b1;
    c_exp_r_accept[17] = 1'b0;
    c_exp_r_data[17] = 8'h00;
    c_check[17] = 1'b1;
    c_w_data[18] = 8'h00;
    c_rst[18] = 1'b0;
    c_w_en[18] = 1'b0;
    c_r_en[18] = 1'b1;
    c_exp_level[18] = 1'd1;
    c_exp_full[18] = 1'b1;
    c_exp_empty[18] = 1'b0;
    c_exp_w_rdy[18] = 1'b1;
    c_exp_r_rdy[18] = 1'b1;
    c_exp_w_accept[18] = 1'b0;
    c_exp_r_accept[18] = 1'b1;
    c_exp_r_data[18] = 8'h5a;
    c_check[18] = 1'b1;
    c_w_data[19] = 8'h00;
    c_rst[19] = 1'b0;
    c_w_en[19] = 1'b0;
    c_r_en[19] = 1'b1;
    c_exp_level[19] = 1'd0;
    c_exp_full[19] = 1'b0;
    c_exp_empty[19] = 1'b1;
    c_exp_w_rdy[19] = 1'b1;
    c_exp_r_rdy[19] = 1'b0;
    c_exp_w_accept[19] = 1'b0;
    c_exp_r_accept[19] = 1'b0;
    c_exp_r_data[19] = 8'h00;
    c_check[19] = 1'b1;
    c_w_data[20] = 8'h20;
    c_rst[20] = 1'b0;
    c_w_en[20] = 1'b1;
    c_r_en[20] = 1'b0;
    c_exp_level[20] = 1'd0;
    c_exp_full[20] = 1'b0;
    c_exp_empty[20] = 1'b1;
    c_exp_w_rdy[20] = 1'b1;
    c_exp_r_rdy[20] = 1'b0;
    c_exp_w_accept[20] = 1'b1;
    c_exp_r_accept[20] = 1'b0;
    c_exp_r_data[20] = 8'h00;
    c_check[20] = 1'b1;
    c_w_data[21] = 8'h00;
    c_rst[21] = 1'b1;
    c_w_en[21] = 1'b0;
    c_r_en[21] = 1'b0;
    c_exp_level[21] = 1'd0;
    c_exp_full[21] = 1'b0;
    c_exp_empty[21] = 1'b0;
    c_exp_w_rdy[21] = 1'b0;
    c_exp_r_rdy[21] = 1'b0;
    c_exp_w_accept[21] = 1'b0;
    c_exp_r_accept[21] = 1'b0;
    c_exp_r_data[21] = 8'h00;
    c_check[21] = 1'b0;
    c_w_data[22] = 8'h00;
    c_rst[22] = 1'b1;
    c_w_en[22] = 1'b0;
    c_r_en[22] = 1'b0;
    c_exp_level[22] = 1'd0;
    c_exp_full[22] = 1'b0;
    c_exp_empty[22] = 1'b0;
    c_exp_w_rdy[22] = 1'b0;
    c_exp_r_rdy[22] = 1'b0;
    c_exp_w_accept[22] = 1'b0;
    c_exp_r_accept[22] = 1'b0;
    c_exp_r_data[22] = 8'h00;
    c_check[22] = 1'b0;
    c_w_data[23] = 8'h00;
    c_rst[23] = 1'b0;
    c_w_en[23] = 1'b0;
    c_r_en[23] = 1'b1;
    c_exp_level[23] = 1'd0;
    c_exp_full[23] = 1'b0;
    c_exp_empty[23] = 1'b1;
    c_exp_w_rdy[23] = 1'b1;
    c_exp_r_rdy[23] = 1'b0;
    c_exp_w_accept[23] = 1'b0;
    c_exp_r_accept[23] = 1'b0;
    c_exp_r_data[23] = 8'h00;
    c_check[23] = 1'b1;
    c_w_data[24] = 8'h00;
    c_rst[24] = 1'b0;
    c_w_en[24] = 1'b0;
    c_r_en[24] = 1'b1;
    c_exp_level[24] = 1'd0;
    c_exp_full[24] = 1'b0;
    c_exp_empty[24] = 1'b1;
    c_exp_w_rdy[24] = 1'b1;
    c_exp_r_rdy[24] = 1'b0;
    c_exp_w_accept[24] = 1'b0;
    c_exp_r_accept[24] = 1'b0;
    c_exp_r_data[24] = 8'h00;
    c_check[24] = 1'b1;
    c_w_data[25] = 8'h80;
    c_rst[25] = 1'b0;
    c_w_en[25] = 1'b1;
    c_r_en[25] = 1'b0;
    c_exp_level[25] = 1'd0;
    c_exp_full[25] = 1'b0;
    c_exp_empty[25] = 1'b1;
    c_exp_w_rdy[25] = 1'b1;
    c_exp_r_rdy[25] = 1'b0;
    c_exp_w_accept[25] = 1'b1;
    c_exp_r_accept[25] = 1'b0;
    c_exp_r_data[25] = 8'h00;
    c_check[25] = 1'b1;
    c_w_data[26] = 8'h00;
    c_rst[26] = 1'b0;
    c_w_en[26] = 1'b0;
    c_r_en[26] = 1'b1;
    c_exp_level[26] = 1'd1;
    c_exp_full[26] = 1'b1;
    c_exp_empty[26] = 1'b0;
    c_exp_w_rdy[26] = 1'b1;
    c_exp_r_rdy[26] = 1'b1;
    c_exp_w_accept[26] = 1'b0;
    c_exp_r_accept[26] = 1'b1;
    c_exp_r_data[26] = 8'h80;
    c_check[26] = 1'b1;
    c_w_data[27] = 8'h00;
    c_rst[27] = 1'b0;
    c_w_en[27] = 1'b0;
    c_r_en[27] = 1'b1;
    c_exp_level[27] = 1'd0;
    c_exp_full[27] = 1'b0;
    c_exp_empty[27] = 1'b1;
    c_exp_w_rdy[27] = 1'b1;
    c_exp_r_rdy[27] = 1'b0;
    c_exp_w_accept[27] = 1'b0;
    c_exp_r_accept[27] = 1'b0;
    c_exp_r_data[27] = 8'h00;
    c_check[27] = 1'b1;

    for (i = 0; i < CYCLES; i = i + 1) begin
        if (i != 0) @(negedge clk);
        rst = c_rst[i];
        w_en = c_w_en[i];
        r_en = c_r_en[i];
        w_data = c_w_data[i];
        #1;

        if (c_check[i]) begin
            if (level !== c_exp_level[i]) begin
                $display("ERROR cycle %0d level expected %0d got %0d", i, c_exp_level[i], level);
                errors = errors + 1;
            end
            if (full !== c_exp_full[i]) begin
                $display("ERROR cycle %0d full expected %0d got %0d", i, c_exp_full[i], full);
                errors = errors + 1;
            end
            if (empty !== c_exp_empty[i]) begin
                $display("ERROR cycle %0d empty expected %0d got %0d", i, c_exp_empty[i], empty);
                errors = errors + 1;
            end
            if (w_rdy !== c_exp_w_rdy[i]) begin
                $display("ERROR cycle %0d w_rdy expected %0d got %0d", i, c_exp_w_rdy[i], w_rdy);
                errors = errors + 1;
            end
            if (r_rdy !== c_exp_r_rdy[i]) begin
                $display("ERROR cycle %0d r_rdy expected %0d got %0d", i, c_exp_r_rdy[i], r_rdy);
                errors = errors + 1;
            end
            if (w_accept !== c_exp_w_accept[i]) begin
                $display("ERROR cycle %0d w_accept expected %0d got %0d", i, c_exp_w_accept[i], w_accept);
                errors = errors + 1;
            end
            if (r_accept !== c_exp_r_accept[i]) begin
                $display("ERROR cycle %0d r_accept expected %0d got %0d", i, c_exp_r_accept[i], r_accept);
                errors = errors + 1;
            end
            if (r_rdy && r_accept && (r_data !== c_exp_r_data[i])) begin
                $display("ERROR cycle %0d r_data expected %02h got %02h", i, c_exp_r_data[i], r_data);
                errors = errors + 1;
            end
        end

        $fwrite(trace_fd, "%0d,%0d,%0d,%0d,%02h,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%02h\n",
            i, rst, w_en, r_en, w_data, level, full, empty,
            w_rdy, r_rdy, w_accept, r_accept, r_data);
        @(posedge clk);
    end

    #2;
    $fclose(trace_fd);
    if (errors == 0)
        $display("VERILOG_PASS depth=1 cycles=%0d", CYCLES);
    else
        $display("VERILOG_FAIL depth=1 errors=%0d", errors);
    $finish;
end

endmodule
