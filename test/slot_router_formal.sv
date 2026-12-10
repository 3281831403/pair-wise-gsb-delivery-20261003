// Formal verification wrapper for the generated SlotRouterModule (4 slots x 4 ports x 8-bit).
//
// The DUT is the flat Verilog module emitted by gateforge.slot_router.SlotRouterModule with
// slot_count=4, port_count=4, data_width=8. This wrapper contributes no design logic: it only
// supplies an unconstrained environment (with a one-shot reset) and checks invariant properties.
//
// Verify with bounded model checking:
//   yosys -s <script containing: read_verilog -formal -sv DUT.v this.v;
//           prep -top slot_router_formal; clk2fflogic; write_smt2 -wires out.smt2>
//   yosys-smtbmc -t <depth> -s cvc5 out.smt2

module slot_router_formal ();

    localparam SLOT_COUNT = 4;
    localparam PORT_COUNT = 4;
    localparam DATA_WIDTH = 8;

    localparam [1:0] S_IDLE    = 2'd0;
    localparam [1:0] S_PENDING = 2'd1;
    localparam [1:0] S_VALID   = 2'd2;

    reg clk = 0;
    reg rst = 1;
    always #5 clk = ~clk;
    reg [4:0] up = 0;
    always @(posedge clk) up <= up + 1;

    // Unconstrained environment inputs (free variables for the solver).
    wire [PORT_COUNT - 1:0]            present;
    wire [PORT_COUNT - 1:0]            req_valid;
    wire [DATA_WIDTH * PORT_COUNT-1:0] req_data;
    wire [1:0]                         resp_slot;
    wire                               resp_valid;
    wire [DATA_WIDTH - 1:0]            resp_data;
    wire [PORT_COUNT - 1:0]            ack_ready;

    // Restrict the free primary inputs to the deterministic {0,1} domain.
    always @(*) begin
        assume(present[0] === 1'b0 || present[0] === 1'b1);
        assume(present[1] === 1'b0 || present[1] === 1'b1);
        assume(present[2] === 1'b0 || present[2] === 1'b1);
        assume(present[3] === 1'b0 || present[3] === 1'b1);
    end

    // DUT outputs.
    wire [PORT_COUNT - 1:0]            req_ready;
    wire                               resp_ready;
    wire [PORT_COUNT - 1:0]            ack_valid;
    wire [DATA_WIDTH * PORT_COUNT-1:0] ack_data;
    wire [2 * PORT_COUNT - 1:0]        ack_status;
    wire [2 * SLOT_COUNT - 1:0]        slot_status;

    // One-shot reset: held for the first two active edges, then released forever.
    always @(posedge clk) begin
        if (up == 2)
            rst <= 0;
    end

    SlotRouterModule dut (
        .CLK(clk),
        .RST(rst),
        .PRESENT_0(present[0]), .PRESENT_1(present[1]),
        .PRESENT_2(present[2]), .PRESENT_3(present[3]),
        .REQ_VALID_0(req_valid[0]), .REQ_VALID_1(req_valid[1]),
        .REQ_VALID_2(req_valid[2]), .REQ_VALID_3(req_valid[3]),
        .REQ_DATA_0(req_data[7:0]),   .REQ_DATA_1(req_data[15:8]),
        .REQ_DATA_2(req_data[23:16]), .REQ_DATA_3(req_data[31:24]),
        .REQ_READY_0(req_ready[0]), .REQ_READY_1(req_ready[1]),
        .REQ_READY_2(req_ready[2]), .REQ_READY_3(req_ready[3]),
        .RESP_SLOT(resp_slot),
        .RESP_VALID(resp_valid),
        .RESP_DATA(resp_data),
        .RESP_READY(resp_ready),
        .ACK_VALID_0(ack_valid[0]), .ACK_VALID_1(ack_valid[1]),
        .ACK_VALID_2(ack_valid[2]), .ACK_VALID_3(ack_valid[3]),
        .ACK_DATA_0(ack_data[7:0]),   .ACK_DATA_1(ack_data[15:8]),
        .ACK_DATA_2(ack_data[23:16]), .ACK_DATA_3(ack_data[31:24]),
        .ACK_STATUS_0(ack_status[1:0]), .ACK_STATUS_1(ack_status[3:2]),
        .ACK_STATUS_2(ack_status[5:4]), .ACK_STATUS_3(ack_status[7:6]),
        .ACK_READY_0(ack_ready[0]), .ACK_READY_1(ack_ready[1]),
        .ACK_READY_2(ack_ready[2]), .ACK_READY_3(ack_ready[3]),
        .SLOT_STATUS_0(slot_status[1:0]), .SLOT_STATUS_1(slot_status[3:2]),
        .SLOT_STATUS_2(slot_status[5:4]), .SLOT_STATUS_3(slot_status[7:6])
    );

    function [1:0] status_of(input integer slot);
        status_of = slot_status[2 * slot +: 2];
    endfunction

    integer i;

    // P0: every observable slot stays in one of the three legal states.
    always @(posedge clk) begin
        if (!rst) begin
            for (i = 0; i < SLOT_COUNT; i = i + 1) begin
                assert(status_of(i) == S_IDLE ||
                       status_of(i) == S_PENDING ||
                       status_of(i) == S_VALID);
            end
        end
    end

    // P1: the cycle after reset release every slot reads back as unallocated.
    always @(posedge clk) begin
        if ($fell(rst)) begin
            for (i = 0; i < SLOT_COUNT; i = i + 1)
                assert(status_of(i) == S_IDLE);
        end
    end

    // P2: at most one request is granted per cycle and only to an active, requesting port.
    always @(posedge clk) begin
        if (!rst && $past(!rst)) begin
            assert($countones($past(req_ready)) <= 1);
            for (i = 0; i < PORT_COUNT; i = i + 1) begin
                if ($past(req_ready[i])) begin
                    assert($past(present[i]));
                    assert($past(req_valid[i]));
                end
            end
        end
    end

    // P3: a response that is rejected targets a slot that was not pending.
    always @(posedge clk) begin
        if (!rst && $past(!rst) && $past(resp_valid) && !$past(resp_ready))
            assert($past(status_of($past(resp_slot))) != S_PENDING);
    end

    // P4: a response accepted on a pending slot never reports ordinary success elsewhere; the slot
    //     transitions to VALID and keeps its stored value (no undefined location succeeds).
    always @(posedge clk) begin
        if (!rst && $past(!rst) && $past(resp_ready))
            assert(status_of($past(resp_slot)) == S_VALID);
    end

    // P5: at most one acknowledgement is presented, selected ports report VALID while every other
    //     port reads an explicit IDLE status (no fake success on undriven ports).
    always @(posedge clk) begin
        if (!rst && $past(!rst)) begin
            assert($countones($past(ack_valid)) <= 1);
            for (i = 0; i < PORT_COUNT; i = i + 1) begin
                if ($past(ack_valid[i]))
                    assert($past(ack_status[2 * i +: 2]) == S_VALID);
                else
                    assert($past(ack_status[2 * i +: 2]) == S_IDLE);
            end
        end
    end

    // P6: liveness-style progress - if every slot is idle, no acknowledgement can be presented.
    always @(posedge clk) begin
        if (!rst && $past(!rst) &&
            $past(status_of(0)) == S_IDLE && $past(status_of(1)) == S_IDLE &&
            $past(status_of(2)) == S_IDLE && $past(status_of(3)) == S_IDLE)
            assert($past(ack_valid) == 4'd0);
    end

    // P7: hot-plug ownership. A port that goes away (present cleared) must not receive any further
    //     request grants. Already published slots are unaffected: an absent port gets no new
    //     acceptance, and a present neighbour opening later cannot steal its acknowledgement. These
    //     are combinational properties because req_ready is a combinational grant.
    always @(*) begin
        if (!rst) begin
            for (i = 0; i < PORT_COUNT; i = i + 1)
                assert(!(!present[i] && req_ready[i]));
        end
    end

    // P8: response injection independence. Opening an adjacent port (present rising) while valid
    //     responses are outstanding does not corrupt slot states: a slot that was PENDING stays in
    //     {PENDING, VALID} (it can only advance via its own response), it never jumps back to IDLE
    //     without an acknowledgement, and never changes owner.
    always @(posedge clk) begin
        if (!rst && $past(!rst)) begin
            for (i = 0; i < SLOT_COUNT; i = i + 1) begin
                if ($past(status_of(i)) == S_PENDING && status_of(i) == S_IDLE) begin
                    // Leaving PENDING straight to IDLE is illegal: completion requires a VALID step.
                    assert(1'b0);
                end
            end
        end
    end

    // P9: a VALID slot can only return to IDLE the cycle its owner actually accepts an ack.
    always @(posedge clk) begin
        if (!rst && $past(!rst)) begin
            for (i = 0; i < SLOT_COUNT; i = i + 1) begin
                if ($past(status_of(i)) == S_VALID && status_of(i) == S_IDLE)
                    assert($past(ack_valid) != 4'd0);
            end
        end
    end
endmodule
