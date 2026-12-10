module tb;
    logic clk = 0;
    logic rst = 1;
    always #5 clk = ~clk;

    logic s_cpuif_req;
    logic s_cpuif_req_is_wr;
    logic [2:0] s_cpuif_addr;
    logic [31:0] s_cpuif_wr_data;
    logic [31:0] s_cpuif_wr_biten;
    wire s_cpuif_req_stall_wr;
    wire s_cpuif_req_stall_rd;
    wire s_cpuif_rd_ack;
    wire s_cpuif_rd_err;
    wire [31:0] s_cpuif_rd_data;
    wire s_cpuif_wr_ack;
    wire s_cpuif_wr_err;

    regblock_pkg::top__in_t hwif_in;
    regblock_pkg::top__out_t hwif_out;

    regblock dut (
        .clk(clk), .rst(rst), .s_cpuif_req(s_cpuif_req),
        .s_cpuif_req_is_wr(s_cpuif_req_is_wr), .s_cpuif_addr(s_cpuif_addr),
        .s_cpuif_wr_data(s_cpuif_wr_data), .s_cpuif_wr_biten(s_cpuif_wr_biten),
        .s_cpuif_req_stall_wr(s_cpuif_req_stall_wr),
        .s_cpuif_req_stall_rd(s_cpuif_req_stall_rd),
        .s_cpuif_rd_ack(s_cpuif_rd_ack), .s_cpuif_rd_err(s_cpuif_rd_err),
        .s_cpuif_rd_data(s_cpuif_rd_data), .s_cpuif_wr_ack(s_cpuif_wr_ack),
        .s_cpuif_wr_err(s_cpuif_wr_err), .hwif_in(hwif_in), .hwif_out(hwif_out)
    );

    task write(input logic [2:0] addr, input logic [31:0] data, output logic err);
        @(negedge clk);
        s_cpuif_req = 1;
        s_cpuif_req_is_wr = 1;
        s_cpuif_addr = addr;
        s_cpuif_wr_data = data;
        s_cpuif_wr_biten = '1;
        @(posedge clk);
        while(!s_cpuif_wr_ack) @(posedge clk);
        err = s_cpuif_wr_err;
        @(negedge clk);
        s_cpuif_req = 0;
    endtask

    int accepted;
    int pulses;
    logic err;
    initial begin
        s_cpuif_req = 0;
        s_cpuif_req_is_wr = 0;
        s_cpuif_addr = 0;
        s_cpuif_wr_data = 0;
        s_cpuif_wr_biten = 0;
        hwif_in = '{default:'0};
        accepted = 0;
        pulses = 0;
        repeat(2) @(posedge clk);
        rst = 0;
        @(negedge clk);

        // Two identical commands while the consumer is not ready.
        write(3'h0, 32'h1, err);
        assert(!s_cpuif_wr_err);
        write(3'h0, 32'h1, err);
        assert(!s_cpuif_wr_err);
        assert(hwif_out.cmd_reg.cmd.count == 2);
        assert(hwif_out.cmd_reg.cmd.valid);
        assert(!hwif_out.cmd_reg.cmd.accepted);

        // A zero write must not add another command.
        write(3'h0, 32'h0, err);
        assert(hwif_out.cmd_reg.cmd.count == 2);

        // A third command cannot fit and must report that it was not accepted.
        write(3'h0, 32'h1, err);
        assert(s_cpuif_wr_err);
        assert(hwif_out.cmd_reg.cmd.count == 2);

        // Unrelated register accesses are not blocked by a full command queue.
        write(3'h4, 32'h5, err);
        assert(!s_cpuif_wr_err);
        assert(hwif_out.other_reg.scratch.value == 1'b1);

        // Let the consumer run. It must accept exactly one command per cycle.
        @(negedge clk);
        hwif_in.cmd_reg.cmd.ready = 1;
        accepted = 0;
        pulses = 0;
        while(hwif_out.cmd_reg.cmd.count != 0) begin
            @(posedge clk);
            if(hwif_out.cmd_reg.cmd.accepted) accepted++;
        end
        @(negedge clk);
        hwif_in.cmd_reg.cmd.ready = 0;
        assert(accepted == 2);

        // Explicit cancellation drops one unaccepted command.
        write(3'h0, 32'h1, err);
        assert(hwif_out.cmd_reg.cmd.count == 1);
        @(negedge clk);
        hwif_in.cmd_reg.cmd.cancel = 1;
        @(posedge clk);
        @(negedge clk);
        hwif_in.cmd_reg.cmd.cancel = 0;
        assert(hwif_out.cmd_reg.cmd.count == 0);
        hwif_in.cmd_reg.cmd.ready = 1;
        repeat(3) @(posedge clk);
        assert(hwif_out.cmd_reg.cmd.accepted == 0);
        assert(hwif_out.cmd_reg.cmd.valid == 0);

        $display("PASS");
        $finish;
    end

    initial begin
        #500;
        $fatal(1, "timeout");
    end
endmodule
